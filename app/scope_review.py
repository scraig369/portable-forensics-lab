"""Document the supplied process's examination limits, never certify its legal validity.
Append-only review history; an item override or changed process cannot silently inherit stale scope.
"""
from datetime import date, datetime, timedelta, time as clock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from sqlalchemy import select, func
from fastapi import Request, HTTPException
from app.models import ScopeTemplate, ScopeReview, IntakeAttachment, SubmissionItem, EvidenceIntake, User
from app.main import app, DB, auth, audit, render, redirect, get_case, optional, required, person_name, digest, LAB
from app.submissions import get_submission, get_draft_item, effective, path
from app.intake import allowed_case, intake_form
import json

STAGES=['Acquisition','Examination','Reporting']
STATES=['Reviewed','Clarification Required']
TEMPORAL=['Specified','No specified temporal restriction','Clarification required']
LEGAL_DOCS=['Search Warrant','Consent','Other Legal Authority']

def latest(db,sub,item=None):
    return db.scalar(select(ScopeReview).where(ScopeReview.submission_id==sub.id,ScopeReview.target_key== (item.id if item else 'shared')).order_by(ScopeReview.version.desc()).limit(1))

def source_snapshot(db,sub,item=None):
    if not item: f=sub.common
    elif item.evidence_id:
        i=db.get(EvidenceIntake,item.evidence_id)
        f={'legal_process':i.legal_process,'legal_reference':i.legal_reference} if i else {}
    else:f=effective(sub,item.fields)
    return {'legal_process':f.get('legal_process') or '', 'legal_reference':f.get('legal_reference') or ''}

def may_inherit(db,sub,item):
    # A specific legal process or reference override requires a separate review,
    # even when the entered text is identical to the shared process.
    return not any(item.fields.get('override_'+k)=='yes' for k in ('legal_process','legal_reference')) and source_snapshot(db,sub,item)==source_snapshot(db,sub)

def scope_context(db,sub,item=None):
    r=latest(db,sub,item)
    inherited=False
    if not r and item and may_inherit(db,sub,item):r=latest(db,sub);inherited=bool(r)
    if not r:return dict(review=None,state='Scope review pending',inherited=False,reviewer=None)
    if r.data.get('source')!=source_snapshot(db,sub,item):
        return dict(review=r,state='Scope review stale — legal process reference changed',inherited=inherited,reviewer=person_name(db.get(User,r.reviewer_id)))
    # Newly registered evidence preserves the current shared review and item-specific overrides.
    return dict(review=r,state='Examination scope reviewed' if r.state=='Reviewed' else 'Clarification required',inherited=inherited,reviewer=person_name(db.get(User,r.reviewer_id)))

def routes(c,sub,item=None):return path(c,sub)+('/items/'+item.id if item else '')+'/scope'

def templates(db):return db.scalars(select(ScopeTemplate).where(ScopeTemplate.active==True).order_by(ScopeTemplate.name,ScopeTemplate.version.desc())).all()

def form_page(db,u,s,c,sub,item=None,template=None,raw=None,message=None,status=200):
    history=db.scalars(select(ScopeReview).where(ScopeReview.submission_id==sub.id,ScopeReview.target_key==(item.id if item else 'shared')).order_by(ScopeReview.version.desc())).all()
    previous=history[0] if history else None
    inherited=scope_context(db,sub,item)
    reference=previous or inherited.get('review')
    choices=templates(db)
    if not template:
        from app.scope_defaults import DEFAULT_NAME
        template=db.get(ScopeTemplate,reference.template_id) if reference else next((x for x in choices if x.name==DEFAULT_NAME),choices[0] if choices else None)
    if not template:raise HTTPException(409,'No legal scope template configured')
    if all(x.id!=template.id for x in choices):choices.append(template)
    source=source_snapshot(db,sub,item)
    data=reference.data if reference and reference.template_id==template.id and reference.data.get('source')==source else {}
    v=dict(data) if raw is None else raw
    cats=template.definition['categories'];acq=template.definition['acquisition'];limits=template.definition['restrictions']
    documents=db.scalars(select(IntakeAttachment).where(IntakeAttachment.submission_id==sub.id,IntakeAttachment.kind=='document',IntakeAttachment.description.in_(LEGAL_DOCS)).order_by(IntakeAttachment.created.desc())).all()
    writable=c.status in ('Active','On Hold') and sub.state in ('Draft','Completed')
    r=render('scope_form.html',u=u,s=s,active='Cases',c=c,sub=sub,item=item,template=template,templates=choices,v=v,category_names=cats,acquisition_names=acq,restriction_names=limits,stages=STAGES,states=STATES,temporal=TEMPORAL,history=history,reviewers={x.reviewer_id:person_name(db.get(User,x.reviewer_id)) for x in history},source=source,source_token=digest(json.dumps(source,sort_keys=True)),previous=previous,documents=documents,route=routes(c,sub,item),writable=writable,message=message,reference=reference,scope_status=inherited['state'])
    r.status_code=status;return r

def checked(f,key):
    if key in f and f[key]!='yes':raise HTTPException(400,'Invalid checkbox value')
    return key in f

def read_date(raw,key):
    if not raw:return ''
    try:
        d=date.fromisoformat(raw)
        if d.isoformat()!=raw:raise ValueError()
        return d.isoformat()
    except ValueError:raise HTTPException(400,'Invalid '+key)

def read_time(raw,key):
    if not raw:return ''
    if raw.isascii() and raw.isdigit() and len(raw) in (2,4,6):
        raw=':'.join(raw[i:i+2] for i in range(0,len(raw),2))
        if len(raw)==2:raw+=':00'
    try:
        t=clock.fromisoformat(raw)
        if t.tzinfo or len(raw) not in (5,8) or t.isoformat(timespec='minutes' if len(raw)==5 else 'seconds')!=raw:raise ValueError()
        return t.isoformat(timespec='seconds')
    except ValueError:raise HTTPException(400,'Invalid '+key)

def raw_values(f,definition):
    v={k:str(f.get(k,'')) for k in ('state','temporal','start_date','end_date','start_time','end_time','start_boundary','end_boundary','timezone','relative_days','relative_anchor','relative_rule','original_wording','notes','reference_text','document_id','reason','other_categories')}
    v['categories']=[n for n in range(len(definition['categories'])) if f.get('cat_'+str(n))=='yes']
    v['acquisition']=[n for n in range(len(definition['acquisition'])) if f.get('acq_'+str(n))=='yes']
    v['restrictions']=[n for n in range(len(definition['restrictions'])) if f.get('limit_'+str(n))=='yes']
    v['stages']=[x for n,x in enumerate(STAGES) if f.get('stage_'+str(n))=='yes']
    v['exceptions']={str(n):{k:str(f.get(f'exception_{n}_{k}','')) for k in ('start','end','note')} for n in range(len(definition['categories'])) if any(f.get(f'exception_{n}_{k}') for k in ('start','end','note'))}
    return v

def validate(db,sub,item,template,f,prev):
    d=template.definition;v=raw_values(f,d)
    for k in f:
        if k.startswith(('cat_','acq_','limit_','stage_')):checked(f,k)
    if v['state'] not in STATES or v['temporal'] not in TEMPORAL:raise HTTPException(400,'Select a scope review and timeframe status')
    if not checked(f,'confirm_review'):raise HTTPException(400,'Confirm the scope documentation (not legal validity)')
    if v['state']=='Reviewed' and v['temporal']=='Clarification required':raise HTTPException(400,'Use Clarification Required while restrictions are unclear')
    for k,n in (('reference_text',2000),('original_wording',5000),('notes',5000),('reason',1000),('other_categories',2000)):
        v[k]=optional(f,k,n) or ''
    
    if v['state']=='Clarification Required' and not v['notes']:raise HTTPException(400,'Describe the scope clarification required')
    v['source']=source_snapshot(db,sub,item)
    v['source_document']=None
    if v['document_id']:
        a=db.get(IntakeAttachment,v['document_id'])
        if not a or a.submission_id!=sub.id or a.kind!='document' or a.description not in LEGAL_DOCS:raise HTTPException(400,'Select legal process attached to this submission')
        v['source_document']={'id':a.id,'name':a.original_name,'sha256':a.sha256}
    if not v['reference_text'] and not v['source_document'] and not v['source']['legal_reference']:raise HTTPException(400,'Record the actual legal process source or reference')
    if v['temporal']=='Specified':
        v['start_date']=read_date(v['start_date'],'start date');v['end_date']=read_date(v['end_date'],'end date')
        v['start_time']=read_time(v['start_time'],'start time');v['end_time']=read_time(v['end_time'],'end time')
        if not v['start_date'] and not v['end_date']:raise HTTPException(400,'Enter at least one applicable date boundary')
        for edge,default in [('start','00:00:01'),('end','23:59:59')]:
            if v[edge+'_date']:
                v[edge+'_time']=v[edge+'_time'] or default
                v[edge+'_boundary']=v[edge+'_boundary'] or 'Inclusive'
        if not v['stages']:raise HTTPException(400,'Identify which stages the timeframe restricts')
        try: zone=ZoneInfo(v['timezone'])
        except (ZoneInfoNotFoundError,ValueError):raise HTTPException(400,'Select a valid time zone')
        for end in ('start','end'):
            dk,tk,bk=end+'_date',end+'_time',end+'_boundary'
            if v[dk] and v[bk] not in ('Inclusive','Exclusive','As worded / see notes'):raise HTTPException(400,'Specify date/time boundary interpretation')
            if v[dk] and v[bk]=='As worded / see notes' and not (v['original_wording'] or v['notes']):raise HTTPException(400,'Document the boundary wording')
            if v[tk]:
                if not v[dk]:raise HTTPException(400,'A time requires a date')
                dt=datetime.fromisoformat(v[dk]+'T'+v[tk]);a,b=dt.replace(tzinfo=zone,fold=0),dt.replace(tzinfo=zone,fold=1)
                if a.utcoffset()!=b.utcoffset():raise HTTPException(400,'Ambiguous or nonexistent local time; use an unambiguous zone such as UTC and retain the original wording')
        if v['start_date'] and v['end_date']:
            if v['start_date']>v['end_date'] or (v['start_date']==v['end_date'] and v['start_time'] and v['end_time'] and v['start_time']>v['end_time']):raise HTTPException(400,'Start must not follow end')
        if v['relative_days'] or v['relative_anchor'] or v['relative_rule']:
            try:
                days=int(v['relative_days']);anchor=date.fromisoformat(v['relative_anchor'])
                if not 1<=days<=36500 or v['relative_rule'] not in ('Preceding calendar days','Ending calendar days'):raise ValueError()
                end=anchor-timedelta(days=1) if v['relative_rule']=='Preceding calendar days' else anchor
                start=end-timedelta(days=days-1)
                if (v['start_date'],v['end_date'])!=(start.isoformat(),end.isoformat()) or v['start_time']!='00:00:01' or v['end_time']!='23:59:59' or v['start_boundary']!='Inclusive' or v['end_boundary']!='Inclusive' or not v['original_wording'] or not checked(f,'confirm_relative'):raise ValueError()
            except (ValueError,OverflowError):raise HTTPException(400,'Calculate and confirm the fixed relative calendar-day range, inclusive dates and original wording')
    else:
        for k in ('start_date','end_date','start_time','end_time','start_boundary','end_boundary','relative_days','relative_anchor','relative_rule','timezone'):
            v[k]=''
    for n,ex in v['exceptions'].items():
        if int(n) not in v['categories']:raise HTTPException(400,'Category exceptions must relate to an expressly selected category')
        for k in ('start','end'):ex[k]=read_date(ex[k],'category '+k)
        if ex['start'] and ex['end'] and ex['start']>ex['end']:raise HTTPException(400,'Invalid category-specific date range')
        if not ex['note'].strip() or len(ex['note'])>2000:raise HTTPException(400,'Document the actual exception wording and date interpretation for each category')
    v['template']={'id':template.id,'name':template.name,'version':template.version,'definition':d}
    return v

async def save_review(cid,sid,request,iid=None):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid,True);sub=get_submission(db,cid,sid,True);item=get_draft_item(db,sub,iid) if iid else None;allowed_case(db,c)
        if sub.state not in ('Draft','Completed'):raise HTTPException(409,'Cancelled submissions cannot be reviewed')
        # Explicit, bounded text form; no duplicate field names, no files.
        from urllib.parse import parse_qsl
        import hmac
        if request.headers.get('content-type','').split(';')[0]!='application/x-www-form-urlencoded':raise HTTPException(415,'Text form required')
        raw=bytearray()
        async for chunk in request.stream():
            if len(raw)+len(chunk)>250000:raise HTTPException(413,'Scope form too large')
            raw.extend(chunk)
        try:pairs=parse_qsl(raw.decode('utf8'),keep_blank_values=True,max_num_fields=500,errors='strict')
        except (UnicodeError,ValueError):raise HTTPException(400,'Invalid scope form')
        f=dict(pairs)
        if len(f)!=len(pairs) or not hmac.compare_digest(f.get('csrf',''),s.csrf):raise HTTPException(403,'Invalid scope request')
        template=db.get(ScopeTemplate,f.get('template_id',''));prev=latest(db,sub,item)
        if not template or not (template.active or prev and prev.template_id==template.id):raise HTTPException(400,'Select an active scope template')
        if f.get('previous_id','')!=(prev.id if prev else '') or f.get('source_token')!=digest(json.dumps(source_snapshot(db,sub,item),sort_keys=True)):raise HTTPException(409,'Scope or legal process changed; reload before reviewing')
        try:
            allowed={'csrf','template_id','previous_id','source_token','confirm_review','confirm_relative','state','temporal','start_date','end_date','start_time','end_time','start_boundary','end_boundary','timezone','relative_days','relative_anchor','relative_rule','original_wording','notes','reference_text','document_id','reason','other_categories'}
            for group,values in [('cat',template.definition['categories']),('acq',template.definition['acquisition']),('limit',template.definition['restrictions']),('stage',STAGES)]:allowed.update(group+'_'+str(n) for n in range(len(values)))
            allowed.update(f'exception_{n}_{k}' for n in range(len(template.definition['categories'])) for k in ('start','end','note'))
            if set(f)-allowed:raise HTTPException(400,'Unrecognized scope field')
            data=validate(db,sub,item,template,f,prev)
        except HTTPException as e:return form_page(db,u,s,c,sub,item,template,raw_values(f,template.definition),e.detail,e.status_code)
        if prev and {k:v for k,v in data.items() if k!='reason'}=={k:v for k,v in prev.data.items() if k!='reason'}:
            return redirect(path(c,sub))
        if prev and not data['reason']:
            return form_page(db,u,s,c,sub,item,template,raw_values(f,template.definition),'Select or enter a reason for changing the scope.',400)
        r=ScopeReview(submission_id=sid,item_id=iid,target_key=iid or 'shared',version=(prev.version+1 if prev else 1),template_id=template.id,state=data['state'],data=data,reviewer_id=u.id);db.add(r);db.flush();sub.revision+=1
        audit(db,u,'examination_scope_reviewed','submission',sid,{'case_id':cid,'item_number':item.item_number if item else None,'scope_review_id':r.id,'version':r.version,'state':r.state,'temporal':data['temporal'],'start_date':data['start_date'],'end_date':data['end_date'],'reason':data['reason']})
        db.commit();return redirect(path(c,sub))

@app.get('/cases/{cid}/submissions/{sid}/scope')
def shared_scope(cid:str,sid:str,request:Request,template_id:str=''):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid);sub=get_submission(db,cid,sid)
        t=db.get(ScopeTemplate,template_id) if template_id else None
        if template_id and (not t or not t.active):raise HTTPException(400,'Invalid active scope template')
        return form_page(db,u,s,c,sub,template=t)
@app.post('/cases/{cid}/submissions/{sid}/scope')
async def save_shared(cid:str,sid:str,request:Request):return await save_review(cid,sid,request)
@app.get('/cases/{cid}/submissions/{sid}/items/{iid}/scope')
def item_scope(cid:str,sid:str,iid:str,request:Request,template_id:str=''):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid);sub=get_submission(db,cid,sid);item=get_draft_item(db,sub,iid)
        t=db.get(ScopeTemplate,template_id) if template_id else None
        if template_id and (not t or not t.active):raise HTTPException(400,'Invalid active scope template')
        return form_page(db,u,s,c,sub,item,t)
@app.post('/cases/{cid}/submissions/{sid}/items/{iid}/scope')
async def save_item_scope(cid:str,sid:str,iid:str,request:Request):return await save_review(cid,sid,request,iid)

@app.get('/admin/scope-templates')
def manage_templates(request:Request,copy_from:str=''):
    with DB() as db:
        u,s=auth(db,request,manager=True)
        rows=db.scalars(select(ScopeTemplate).order_by(ScopeTemplate.name,ScopeTemplate.version.desc())).all()
        # The selected version supplies defaults only. Creation still goes through
        # the existing manager-only POST, which assigns the version at save time.
        source=None
        if copy_from:
            source=next((row for row in rows if row.id==copy_from),None)
            if source is None:
                raise HTTPException(404,'Template version not found. Return to Legal scope templates.')
        return render('scope_templates.html',u=u,s=s,active='Administration',rows=rows,source=source)
@app.post('/admin/scope-templates')
async def create_template(request:Request):
    from app.main import form
    with DB() as db:
        u,s=auth(db,request,manager=True);f=await form(request,s)
        name=required(f,'name',120);definition={}
        for group,limit in [('categories',40),('acquisition',15),('restrictions',15)]:
            entries=[x.strip() for x in str(f.get(group,'')).splitlines() if x.strip()]
            if len(entries)>limit or any(len(x)>200 for x in entries) or len(set(x.casefold() for x in entries))!=len(entries):raise HTTPException(400,'Invalid or duplicate '+group+' entries')
            definition[group]=entries
        if not definition['categories']:raise HTTPException(400,'At least one category is required')
        version=(db.scalar(select(func.max(ScopeTemplate.version)).where(ScopeTemplate.name==name)) or 0)+1
        t=ScopeTemplate(name=name,version=version,definition=definition);db.add(t);db.flush();audit(db,u,'scope_template_created','scope_template',t.id,{'name':name,'version':version});db.commit();return redirect('/admin/scope-templates')
@app.post('/admin/scope-templates/{tid}/toggle')
async def toggle_template(tid:str,request:Request):
    from app.main import form
    with DB() as db:
        u,s=auth(db,request,manager=True);await form(request,s);t=db.get(ScopeTemplate,tid,with_for_update=True)
        if not t:raise HTTPException(404,'Template not found')
        if t.active and db.scalar(select(func.count()).select_from(ScopeTemplate).where(ScopeTemplate.active==True))<=1:raise HTTPException(409,'Keep at least one active template')
        t.active=not t.active;audit(db,u,'scope_template_toggled','scope_template',tid,{'name':t.name,'version':t.version,'active':t.active});db.commit();return redirect('/admin/scope-templates')
