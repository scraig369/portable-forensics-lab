"""Submission-first intake; draft items are not accepted evidence or custody events."""
from datetime import date
from uuid import UUID,uuid5
from app import transfer_attestation as signing
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from fastapi import Request, HTTPException
from app.models import EvidenceSubmission, SubmissionItem, Evidence, EvidenceIntake, IntakeAttachment, User, Agency, now
from app.main import app, DB, auth, audit, render, redirect, get_case, required, optional, local_time, person_name
from app.intake import LEGAL, GENERAL, TECH_FIELDS, allowed_case, person, choice, parse_time, values, page, intake_form, snapshot, technical_keys
from app.models import Lookup, ScopeReview
from app.case_profile import PROFILE_FIELDS,current_profile,parse_profile,save_profile

COMMON_TEXT={'investigator':'Case investigator (reported on submission)','submitting_person':'Person submitting evidence','phone':'Investigator phone','email':'Investigator email','agency_address':'Agency address','municipality':'Incident municipality','submitted_date':'Date submitted (reported)','incident_date':'Incident date','incident_address':'Incident address','involved_parties':'Involved parties / device owners','source_party':'Evidence obtained from (suspect / victim / witness / other)','legal_reference':'Legal process reference / location','general_instructions':'General processing instructions','supporting_documents':'Supporting documentation references','incident_report_status':'Incident report received','legal_document_status':'Legal process received'}
SHARED=('received','receiver_id','examiner_id','legal_process','legal_reference')
COMMON_LIMITS={'submitting_person':200,'investigator':200,'phone':100,'email':254,'agency_address':1000,'municipality':200,'submitted_date':10,'incident_date':10,'incident_address':1000,'involved_parties':5000,'source_party':500,'legal_reference':2000,'general_instructions':5000,'supporting_documents':5000,'incident_report_status':30,'legal_document_status':30}

def get_submission(db,cid,sid,lock=False):
    sub=db.get(EvidenceSubmission,sid,with_for_update=lock)
    if not sub or sub.case_id!=cid:raise HTTPException(404,'Submission not found')
    return sub

def items(db,sub):return db.scalars(select(SubmissionItem).where(SubmissionItem.submission_id==sub.id).order_by(SubmissionItem.item_number)).all()
def path(c,sub):return f'/cases/{c.id}/submissions/{sub.id}'
def draft(sub,f=None):
    if sub.state!='Draft':raise HTTPException(409,'Submission is no longer a draft')
    if f is not None and str(sub.revision)!=f.get('submission_revision'):raise HTTPException(409,'Submission changed. Reload the current draft before saving.')

def common_values(db,f):
    v={k:optional(f,k,n) or '' for k,n in COMMON_LIMITS.items()}
    v['investigator']=required(f,'investigator',200)
    for k in ('incident_report_status','legal_document_status'):
        if v[k] not in ('','Yes','No','Not Applicable'):raise HTTPException(400,'Invalid documentation status')
    for k in ('incident_date','submitted_date'):
        if v[k]:
            try:date.fromisoformat(v[k])
            except ValueError:raise HTTPException(400,'Invalid '+k.replace('_',' '))
    v['received']=required(f,'received',16);parse_time(v)
    for k in ('receiver_id','examiner_id'):v[k]=person(db,required(f,k,36)).id
    v['legal_process']=choice(f,'legal_process',LEGAL,True)
    if v['legal_process']=='Other Authority' and not v['legal_reference']:raise HTTPException(400,'Describe the other legal authority')
    return v

def reported_inventory(db,c):
    from app.models import OnlineResponse
    from app.forms_excel import paper_inventory,check_original
    row=db.scalar(select(OnlineResponse).where(OnlineResponse.case_id==c.id))
    if not row:return None
    data=row.original
    try:
        check_original(data,row.source,row.response_id)
    except ValueError:
        raise HTTPException(409,'Reported inventory unavailable. Verify the original record and its identifiers.') from None
    used=set(db.scalars(select(Evidence.item_number).where(Evidence.case_id==c.id)))
    used.update(db.scalars(select(SubmissionItem.item_number).join(EvidenceSubmission,SubmissionItem.submission_id==EvidenceSubmission.id).where(EvidenceSubmission.case_id==c.id,EvidenceSubmission.state=='Draft')))
    records=[]
    paper=paper_inventory(data.get('Inventory'))
    if not paper:
        for n in range(1,21):
            fields={k:data.get(f'Item {n} {k}','') for k in ('Number','Description','Type','Owner','Service','Condition')}
            if fields['Number'].strip() and fields['Number'].strip() not in used:
                records.append(dict(fields,index=n))
    return dict(id=row.id,officer=data.get('Submitting officer',''),paper=paper,records=records)

def common_page(db,u,s,c,sub=None,f=None,message=None,code=200):
    v={k:'' for k in COMMON_TEXT};v.update(received=local_time(now()),receiver_id=u.id,examiner_id=c.primary_examiner_id,legal_process='Pending / Not Yet Verified')
    reported=reported_inventory(db,c) if not sub else None
    if sub:v.update(sub.common)
    else:
        last=db.scalar(select(EvidenceSubmission).where(EvidenceSubmission.case_id==c.id,EvidenceSubmission.state=='Completed').order_by(EvidenceSubmission.created.desc()).limit(1))
        if last:
            for k in ('investigator','phone','email','agency_address','municipality','incident_date','incident_address','involved_parties'):
                v[k]=last.common.get(k,'')
        profile=current_profile(db,c.id)
        v.update(profile)
    if f is not None:v.update({k:str(f.get(k,'')) for k in v})
    v['sync_case_profile']=str(f.get('sync_case_profile','')) if f is not None else ''
    r=render('submission_form.html',reported=reported,u=u,s=s,active='Cases',c=c,sub=sub,v=v,fields=COMMON_TEXT,limits=COMMON_LIMITS,people=db.scalars(select(User).where(User.active==True).order_by(User.last_name,User.first_name)).all(),legal=LEGAL,agency=db.get(Agency,c.agency_id),message=message,profile=current_profile(db,c.id));r.status_code=code;return r

async def submission_form(request,s,allowed):
    return await intake_form(request,s,allowed_fields=set(allowed)|{'submission_revision'})

@app.get('/cases/{cid}/submissions/new')
def new(cid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid);allowed_case(db,c);return common_page(db,u,s,c)

@app.post('/cases/{cid}/submissions/new')
async def create(cid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);f=await submission_form(request,s,set(COMMON_TEXT)|set(SHARED)|{'sync_case_profile'});c=get_case(db,cid,True)
        try:allowed_case(db,c);v=common_values(db,f)
        except HTTPException as exc:return common_page(db,u,s,c,f=f,message=exc.detail,code=exc.status_code)
        sub=EvidenceSubmission(case_id=cid,created_by=u.id,common=v);db.add(sub);db.flush();audit(db,u,'submission_created','submission',sub.id,{'case_id':cid,'state':'Draft','shared_information':v})
        if f.get('sync_case_profile')=='yes':save_profile(db,c,u,parse_profile(v,prefix='',old=current_profile(db,cid)))
        db.commit();return redirect(path(c,sub))

@app.get('/cases/{cid}/submissions/{sid}')
def detail(cid:str,sid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid);sub=get_submission(db,cid,sid)
        return detail_page(db,u,s,c,sub)

def detail_page(db,u,s,c,sub,message=None,code=200):
    from app.scope_review import scope_context
    scope=scope_context(db,sub);item_scopes={x.id:scope_context(db,sub,x) for x in items(db,sub)}
    r=render('submission_detail.html',signing_enabled=signing.enabled() and not db.get(Agency,c.agency_id).internal,reported=reported_inventory(db,c) if sub.state=='Draft' else None,u=u,s=s,active='Cases',c=c,sub=sub,items=items(db,sub),fields=COMMON_TEXT,receiver=person_name(db.get(User,sub.common['receiver_id'])),examiner=person_name(db.get(User,sub.common['examiner_id'])),message=message,scope=scope,item_scopes=item_scopes,photo_counts={x.id:db.scalar(select(func.count()).select_from(IntakeAttachment).where(IntakeAttachment.item_id==x.id)) for x in items(db,sub)},documents=db.scalars(select(IntakeAttachment).where(IntakeAttachment.submission_id==sub.id,IntakeAttachment.kind=='document')).all());r.status_code=code;return r

@app.get('/cases/{cid}/submissions/{sid}/edit')
def edit(cid:str,sid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid);sub=get_submission(db,cid,sid);allowed_case(db,c);draft(sub);return common_page(db,u,s,c,sub)

@app.post('/cases/{cid}/submissions/{sid}/edit')
async def update(cid:str,sid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);f=await submission_form(request,s,set(COMMON_TEXT)|set(SHARED)|{'sync_case_profile'});c=get_case(db,cid,True);sub=get_submission(db,cid,sid,True);draft(sub,f);allowed_case(db,c)
        try:v=common_values(db,f)
        except HTTPException as exc:return common_page(db,u,s,c,sub,f,exc.detail,exc.status_code)
        old=sub.common;changes={k:{'previous':old.get(k),'new':v[k]} for k in v if old.get(k)!=v[k]}
        if changes:sub.common=v;sub.revision+=1;audit(db,u,'submission_updated','submission',sid,{'case_id':cid,'changes':changes})
        if f.get('sync_case_profile')=='yes':save_profile(db,c,u,parse_profile(v,prefix='',old=current_profile(db,cid)))
        db.commit();return redirect(path(c,sub))

def effective(sub,fields):
    f=dict(fields)
    # An item with different authority must not inherit the original warrant reference.
    if f.get('override_legal_process')=='yes' and f.get('override_legal_reference')!='yes':
        f['override_legal_reference']='yes';f['legal_reference']=''
    for k in SHARED:
        if f.get('override_'+k)!='yes':f[k]=sub.common[k]
    return f

def item_form(db,u,s,c,sub,item=None,f=None,message=None,code=200):
    defaults={k:'' for k in GENERAL};defaults.update({'tech_'+k:'' for k in TECH_FIELDS});defaults['physical']='Physical'
    if item:defaults.update(item.fields)
    if f is not None:defaults.update(f)
    defaults=effective(sub,defaults)
    # Page uses the same validated device-specific field definitions as 0.3.0.
    return page(db,u,s,c,f=defaults,message=message,code=code,submission=sub,draft_item=item)

@app.get('/cases/{cid}/submissions/{sid}/items/new')
def new_item(cid:str,sid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid);sub=get_submission(db,cid,sid);allowed_case(db,c);draft(sub)
        index=request.query_params.get('reported')
        if index is None:return item_form(db,u,s,c,sub)
        source=reported_inventory(db,c)
        record=next((x for x in source['records'] if str(x['index'])==index),None) if source else None
        if not record:raise HTTPException(409,'Reported item unavailable. Refresh the draft.')
        def match(domain,label):
            choices=db.scalars(select(Lookup).where(Lookup.domain==domain,Lookup.active==True))
            matches=[x.id for x in choices if x.label.casefold()==label.strip().casefold()]
            return matches[0] if len(matches)==1 else ''
        fields=dict(item_number=record['Number'].strip(),description=record['Description'],
                    type_id=match('Evidence types',record['Type']),service_id=match('Requested services',record['Service']))
        warning=''
        if record['Type'] and not fields['type_id']:
            warning=f"Evidence type “{record['Type']}” has no unique active match. Select the correct type. "
        return item_form(db,u,s,c,sub,f=fields,message=warning+'Verify the item label, type, service and physical condition before saving. Reported owner / source: '+(record['Owner'] or 'Not provided'))

@app.get('/cases/{cid}/submissions/{sid}/items/{iid}/edit')
def edit_item(cid:str,sid:str,iid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid);sub=get_submission(db,cid,sid);allowed_case(db,c);draft(sub);return item_form(db,u,s,c,sub,get_draft_item(db,sub,iid))

def get_draft_item(db,sub,iid):
    item=db.get(SubmissionItem,iid)
    if not item or item.submission_id!=sub.id:raise HTTPException(404,'Draft item not found')
    return item

async def save_item(cid,sid,request,iid=None):
    with DB() as db:
        u,s=auth(db,request);f=await intake_form(request,s,submission=True);c=get_case(db,cid,True);sub=get_submission(db,cid,sid,True);draft(sub,f);allowed_case(db,c);item=get_draft_item(db,sub,iid) if iid else None
        try:
            if any(v!='yes' for k,v in f.items() if k.startswith('override_')):raise HTTPException(400,'Invalid override selection')
            ev,meta=values(db,effective(sub,f));number=ev['item_number']
            if item and (not meta['physical'] or item.fields.get('type_id')!=ev['type_id']) and db.scalar(select(func.count()).select_from(IntakeAttachment).where(IntakeAttachment.item_id==item.id)):raise HTTPException(409,'Cannot change evidence classification while photographs are associated')
            if db.scalar(select(Evidence.id).where(Evidence.case_id==cid,Evidence.item_number==number)):raise HTTPException(409,'Evidence number already registered in this case')
            if any(x.item_number==number and x.id!=iid for x in items(db,sub)):raise HTTPException(409,'Evidence number already in this draft')
            stored={k:str(v) for k,v in f.items() if k in GENERAL or k.startswith('tech_') or k.startswith('override_')}
            if stored.get('override_legal_process')=='yes' and stored.get('override_legal_reference')!='yes':
                stored['override_legal_reference']='yes';stored['legal_reference']=''
            for k in SHARED:
                if stored.get('override_'+k)!='yes':stored.pop(k,None)
            # Keep only applicable technical fields; preserve raw text values for future validation.
            stored={k:v for k,v in stored.items() if not k.startswith('tech_') or k[5:] in meta['technical']}
            previous=dict(item.fields) if item else None
            if item:
                for k,v in item.fields.items():
                    if k.startswith('tech_') and k not in f and k[5:] in technical_keys(db.get(Lookup,ev['type_id']).label,meta['physical']):stored[k]=v
            if ev.get('rack_slot'):stored['rack_slot']=str(ev['rack_slot'])
            else:stored.pop('rack_slot',None)
            if ev.get('rack_slot') and any(x.id!=iid and x.fields.get('rack_slot')==str(ev['rack_slot']) for x in items(db,sub)):raise HTTPException(409,'Power rack slot already listed in this draft')
            if item:item.item_number=number;item.fields=stored
            else:item=SubmissionItem(submission_id=sid,item_number=number,fields=stored);db.add(item)
            db.flush();sub.revision+=1;audit(db,u,'submission_item_updated' if iid else 'submission_item_added','submission',sid,{'case_id':cid,'item_number':number,'previous_draft':previous,'new_draft':stored});db.commit()
        except HTTPException as exc:
            db.rollback();return item_form(db,u,s,c,sub,item,f,exc.detail,exc.status_code)
        except IntegrityError:
            db.rollback();return item_form(db,u,s,c,sub,item,f,'Duplicate evidence number, occupied rack slot or invalid evidence item',409)
        return redirect(path(c,sub)+('/items/new' if f.get('next')=='another' else '/items/'+item.id+'/photos' if f.get('next')=='photos' and meta['physical'] else ''))

@app.post('/cases/{cid}/submissions/{sid}/items/new')
async def add_item(cid:str,sid:str,request:Request):return await save_item(cid,sid,request)
@app.post('/cases/{cid}/submissions/{sid}/items/{iid}/edit')
async def change_item(cid:str,sid:str,iid:str,request:Request):return await save_item(cid,sid,request,iid)

@app.post('/cases/{cid}/submissions/{sid}/items/{iid}/remove')
async def remove_item(cid:str,sid:str,iid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);f=await submission_form(request,s,set());c=get_case(db,cid,True);sub=get_submission(db,cid,sid,True);draft(sub,f);allowed_case(db,c);item=get_draft_item(db,sub,iid)
        if db.scalar(select(func.count()).select_from(IntakeAttachment).where(IntakeAttachment.item_id==iid)) or db.scalar(select(func.count()).select_from(ScopeReview).where(ScopeReview.item_id==iid)):raise HTTPException(409,'Draft item has retained photographs or scope review; cancel the draft rather than deleting it')
        audit(db,u,'submission_item_removed','submission',sid,{'case_id':cid,'item_number':item.item_number,'previous_draft':item.fields});db.delete(item);sub.revision+=1;db.commit();return redirect(path(c,sub))

@app.post('/cases/{cid}/submissions/{sid}/complete')
async def complete(cid:str,sid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);f=await submission_form(request,s,{'confirm_received','signing','review_digest',
            'reviewed_at','review_cancel','releasing_signature','receiving_signature','releasing_intent',
            'receiving_intent','witness'});request.state.signer_view='review_digest' in f;c=get_case(db,cid,True);sub=get_submission(db,cid,sid,True);draft(sub,f)
        try:
            allowed_case(db,c);rows=items(db,sub)
            if not rows:raise HTTPException(400,'Add at least one evidence item')
            if f.get('confirm_received')!='yes':raise HTTPException(400,'Confirm receipt of all listed items; leave undelivered items out of this submission')
            signing_requested=bool(set(f)-{'csrf','submission_revision','confirm_received'})
            if signing_requested and not signing.enabled():
                raise HTTPException(403,'Signature exercise is disabled')
            planned=[]
            for item in rows:
                ev,meta=values(db,effective(sub,item.fields))
                e=Evidence(case_id=cid,status='Receipt (lab intake)',**ev)
                if signing_requested:
                    # Stable only for this unregistered draft. A new draft has a different namespace.
                    e.id=str(uuid5(UUID(sub.id),'witnessed-receipt/'+item.id))
                i=EvidenceIntake(evidence_id=e.id,revision=1,**meta)
                planned.append((item,e,i))
            signed=None
            actual=now()
            if signing_requested:
                from app.custody import intake_review
                signed,response=intake_review(db,c,u,sub,planned,f,s,actual)
                if response is not None:return response
            physical_rows=[]
            for item,e,i in planned:
                db.add(e);db.flush()
                i.evidence_id=e.id
                db.add(i);db.flush()
                item.evidence_id=e.id
                audit(db,u,'evidence_registered','evidence',e.id,{'case_id':cid,'submission_id':sid,**snapshot(e,i)})
                from app.notices import registered
                registered(db,u,c,e)
                if i.physical:physical_rows.append((e,i))
            from app.custody import record_receipts
            record_receipts(db,c,u,sub,physical_rows,signed,actual)
            from app.storage import case_folder
            case_folder(db,c,u)
            sub.state='Completed';sub.completed=now();sub.revision+=1;audit(db,u,'submission_completed','submission',sid,{'case_id':cid,'item_count':len(rows)});db.commit()
        except HTTPException as exc:
            db.rollback();return detail_page(db,u,s,c,sub,exc.detail,exc.status_code)
        except IntegrityError:
            db.rollback();return detail_page(db,u,s,c,sub,'Duplicate evidence number, occupied rack slot or invalid reference; no items registered',409)
        return redirect(path(c,sub))

@app.post('/cases/{cid}/submissions/{sid}/cancel')
async def cancel(cid:str,sid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);f=await submission_form(request,s,{'reason'});c=get_case(db,cid,True);sub=get_submission(db,cid,sid,True);draft(sub,f);reason=required(f,'reason',1000);sub.state='Cancelled';sub.revision+=1;audit(db,u,'submission_cancelled','submission',sid,{'case_id':cid,'reason':reason});db.commit();return redirect(path(c,sub))

@app.get('/cases/{cid}/add-evidence')
def choose_submission(cid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid);allowed_case(db,c)
        drafts=db.scalars(select(EvidenceSubmission).where(EvidenceSubmission.case_id==cid,EvidenceSubmission.state=='Draft').order_by(EvidenceSubmission.created.desc())).all()
        return render('choose_submission.html',u=u,s=s,active='Cases',c=c,drafts=drafts)
