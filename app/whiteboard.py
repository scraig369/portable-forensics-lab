from app.site_config import SITE
"""Operational whiteboard; internal location is independent of formal IN/OUT and assignment."""
from collections import defaultdict
import json
import re
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from app.main import app,DB,auth,form,render,redirect,required,optional,audit,utc,person_name,digest,PRIORITIES,EASTERN
from app.workflow import STATUSES, current_status
from app.models import Acquisition,Evidence,EvidenceIntake,Case,User,Agency,Lookup,Audit,now
from app.custody import current_state,latest,internal_locations,destination,record_location,IN_REASONS,OUT_REASONS

FINAL={'Completed','cancelled'}
VIEWS={'active':'All Active Evidence','mine':'My Assignments','high':'Critical / High Priority','preservation':'Devices in Preservation','unlock':'Brute Force','acquisition':'Acquisition','awaiting_exam':'Awaiting Examination','exam':'Examinations in Progress','qa':'Awaiting QA','pickup':'Awaiting Pickup','overdue':'Overdue Evidence Pickup','hold':'On Hold','unable':'Unable to Process','history':'Completed / Historical','all':'All Evidence'}
FILTERS={'preservation':'Preservation','unlock':'Brute Force','acquisition':'Acquisition in Progress','awaiting_exam':'Awaiting Examination','exam':'Examination in Progress','qa':'Awaiting QA','unable':'Unable to Process'}

FILTERS = {key: current_status(value) for key, value in FILTERS.items()}


def pickup_lookup(db, clock):
    """Use the pickup queue's notice, return and local deadline rules once per relevant case."""
    from app import pickup
    candidates=set(db.scalars(select(Audit.object_id).join(Case,Case.id==Audit.object_id)
        .where(Audit.action=='pickup_notice',Audit.object_type=='case',Case.status.in_(pickup.OPEN))
        .distinct()))
    by_case={}

    def lookup(e,i,c):
        if c.status not in pickup.OPEN or not i or not i.physical:
            return None
        marked=c.status=='Awaiting Pickup' or e.status.casefold()=='awaiting pickup'
        if not marked and c.id not in candidates:
            return None
        if c.id not in by_case:
            pending={}
            for row in pickup.inventory(db,c,clock)[0]:
                if not row['physical'] or row['outside']:
                    continue
                item=row['e']
                if row['notice']:
                    pending[item.id]=dict(label=row['label'],due=row['due'],overdue=row['overdue'])
                elif c.status=='Awaiting Pickup' or item.status.casefold()=='awaiting pickup':
                    # An old item label or a case-wide status cannot establish a notice.
                    pending[item.id]=dict(label='Pickup status only',due=None,overdue=False)
            by_case[c.id]=pending
        return by_case[c.id].get(e.id)

    return lookup

def last_notes(db,eid):
    return db.scalar(select(Audit).where(Audit.object_type=='evidence',Audit.object_id==eid,Audit.action=='whiteboard_note').order_by(Audit.at.desc(),Audit.id.desc()).limit(1))

def revision(db,e,i):
    prior=latest(db,e.id);note=last_notes(db,e.id)
    case=db.get(Case,e.case_id)
    # Historic evidence can lack an intake revision. Count the update history
    # as well as recording the latest event so a return to the same examiner
    # cannot revive an earlier selection, even if the event timestamps tie.
    if i:
        generation=i.revision
    else:
        previous=db.execute(select(Audit.id,func.count().over()).where(
            Audit.object_type=='evidence',Audit.object_id==e.id,
            Audit.action.in_(('whiteboard_reassigned','whiteboard_updated','evidence_updated'))
        ).order_by(Audit.at.desc(),Audit.id.desc()).limit(1)).first()
        generation=list(previous) if previous else []
    fields=[e.id,e.case_id,case.incident_number,case.status,e.item_number,e.description,
            e.examiner_id,e.status,e.rack_slot,generation,prior.id if prior else None,
            note.id if note else None]
    return digest(json.dumps(fields,separators=(',',':')))

def row_for(db,e,i,c):
    agency=db.get(Agency,c.agency_id)
    prefix=(agency.abbreviation+'-') if agency.abbreviation else ''
    incident=c.incident_number if not prefix or c.incident_number.casefold().startswith(prefix.casefold()) else prefix+c.incident_number
    note=last_notes(db,e.id)
    activity=db.scalar(select(Audit).where(Audit.object_type=='evidence',Audit.object_id==e.id).order_by(Audit.at.desc(),Audit.id.desc()).limit(1))
    state=current_state(db,e,i)
    return dict(e=e,i=i,c=c,agency=agency.name,incident=incident,case_type=db.get(Lookup,c.case_type_id).label,examiner=person_name(db.get(User,e.examiner_id)),location=state,days=max(0,(now().astimezone(EASTERN).date()-utc(e.received).astimezone(EASTERN).date()).days),note=note.detail.get('new','') if note else '',activity=activity.at if activity else e.received,revision=revision(db,e,i))

def options(db):
    return dict(people=db.scalars(select(User).where(User.active==True).order_by(User.last_name,User.first_name)).all(),locations=internal_locations(db),statuses=STATUSES,priorities=PRIORITIES,occupied={n:(case,num) for n,case,num in db.execute(select(Evidence.rack_slot,Case.incident_number,Evidence.item_number).join(Case,Case.id==Evidence.case_id).where(Evidence.rack_slot.is_not(None)))})

@app.get('/whiteboard')
def whiteboard(request:Request,view:str='active',q:str='',examiner:str='',priority:str='',status:str='',page:int=1,saved:str=''):
    with DB() as db:
        u,s=auth(db,request)
        if view not in VIEWS or len(q)>200 or page<1 or priority and priority not in PRIORITIES or status and status not in STATUSES:raise HTTPException(400,'Invalid whiteboard filter')
        running=set(db.scalars(select(Acquisition.evidence_id).where(Acquisition.result=="In progress").distinct()))
        pickup_view=view in ('pickup','overdue')
        lookup=pickup_lookup(db,now())
        needle=q.strip().casefold()
        rows=[]
        for e,i,c in db.execute(select(Evidence,EvidenceIntake,Case).outerjoin(EvidenceIntake,EvidenceIntake.evidence_id==Evidence.id).join(Case,Case.id==Evidence.case_id).order_by(Case.received,Evidence.item_number)):
            historical=current_status(e.status) in FINAL or c.status in ('Closed','Cancelled')
            if view=='history' and not historical or view not in ('history','all') and historical and not pickup_view:continue
            if view=='mine' and e.examiner_id!=u.id or view=='high' and c.priority not in ('Critical','High'):continue
            if view=='hold' and c.status!='On Hold' and e.status.casefold()!='on hold':continue
            if view in FILTERS and current_status(e.status)!=FILTERS[view]:
                if view!='acquisition' or e.id not in running:continue
            if examiner and e.examiner_id!=examiner or priority and c.priority!=priority or status and current_status(e.status)!=status:continue
            if pickup_view:
                pending=lookup(e,i,c)
                if not pending or view=='overdue' and not pending['overdue']:continue
            # Defer individual history and revision reads until after paging when
            # no free-text search needs the examiner, agency or quick note.
            r=row_for(db,e,i,c) if needle else dict(e=e,i=i,c=c)
            if needle and needle not in ' '.join(str(x or '') for x in (c.name,r['incident'],c.incident_number,c.aoj,c.fpr,r['agency'],e.item_number,e.description,r['case_type'],r['examiner'],r['note'])).casefold():continue
            rows.append(r)
        order={'Critical':0,'High':1,'Normal':2,'Low':3};rows.sort(key=lambda r:(order.get(r['c'].priority,9),utc(r['e'].received),r['e'].id))
        total=len(rows);pages=max(1,(total+49)//50);page=min(page,pages)
        visible=[]
        for r in rows[(page-1)*50:page*50]:
            e,i,c=r['e'],r['i'],r['c']
            if not needle:
                r=row_for(db,e,i,c)
            r.update(held=c.status=='On Hold',pickup=lookup(e,i,c))
            visible.append(r)
        return render('whiteboard.html',running=running,u=u,s=s,active='My Assignments' if view=='mine' else 'Digital Whiteboard',rows=visible,views=VIEWS,view=view,q=q,examiner=examiner,priority=priority,status=status,page=page,pages=pages,total=total,saved=saved,query=request.url.replace(scheme='',netloc=''),**options(db))

@app.get('/whiteboard/{eid}/edit')
def edit_page(eid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);e=db.get(Evidence,eid)
        if not e:raise HTTPException(404,'Evidence not found')
        i=db.get(EvidenceIntake,eid);c=db.get(Case,e.case_id)
        return render('whiteboard_edit.html',from_pickup=request.query_params.get('from_pickup')=='1',u=u,s=s,active='Digital Whiteboard',r=row_for(db,e,i,c),**options(db))

@app.post('/whiteboard/{eid}/edit')
async def edit_save(eid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);f=await form(request,s)
        first=db.get(Evidence,eid)
        if not first:raise HTTPException(404,'Evidence not found')
        c=db.get(Case,first.case_id,with_for_update=True);e=db.get(Evidence,eid,with_for_update=True,populate_existing=True);i=db.get(EvidenceIntake,eid,with_for_update=True)
        if c.status not in ('Active','On Hold','Awaiting Pickup'):raise HTTPException(409,'Case is not open')
        if f.get('revision')!=revision(db,e,i):raise HTTPException(409,'Record changed; reload before editing')
        status=required(f,'status',40);examiner=required(f,'examiner_id',36)
        if status not in STATUSES and status!=e.status:raise HTTPException(400,'Invalid workflow status')
        person=db.get(User,examiner)
        if not person or not person.active and examiner!=e.examiner_id:raise HTTPException(400,'Select active examiner')
        reason=optional(f,'reason',1000);handoff=optional(f,'handoff',2000);note=optional(f,'note',2000) or ''
        if status!=e.status and status=='cancelled' and not reason:raise HTTPException(400,'Cancellation requires a reason')
        if examiner!=e.examiner_id and not reason:raise HTTPException(400,'Reassignment requires a reason')
        if handoff and examiner==e.examiner_id:raise HTTPException(400,'Handoff notes require reassignment')
        try:
            if f.get('location_id'):
                if not i or not i.physical:raise HTTPException(400,'Physical location requires a physical item')
                prior=latest(db,e.id);where=destination(db,f,[(e,i,prior)]);record_location(db,c,u,e,i,prior,where)
            changes={}
            for k,v in [('status',status),('examiner_id',examiner)]:
                old=getattr(e,k)
                if v!=old:changes[k]={'previous':old,'new':v};setattr(e,k,v)
            if changes:
                if i:i.revision+=1;i.updated=now()
                if 'examiner_id' in changes:
                    from app.notices import assignment
                    assignment(db,u,c.id,changes['examiner_id']['previous'],examiner,reason,e.id,handoff)
                audit(db,u,'whiteboard_updated','evidence',e.id,{'case_id':c.id,'changes':changes,'reason':reason,'handoff':handoff})
            prior_note=last_notes(db,e.id);old=prior_note.detail.get('new','') if prior_note else ''
            if old!=note:audit(db,u,'whiteboard_note','evidence',e.id,{'case_id':c.id,'previous':old,'new':note})
            db.commit()
        except IntegrityError:
            db.rollback();raise HTTPException(409,'Concurrent update or occupied rack position; no changes saved')
        if f.get('from_pickup')=='1': return redirect(f'/cases/{c.id}/pickup')
        return redirect('/whiteboard?saved=yes')

@app.post('/whiteboard/reassign')
async def bulk_reassign(request:Request):
    with DB() as db:
        u,s=auth(db,request);f=await form(request,s);tokens=f.getlist('items');ids={}
        if not 1<=len(tokens)<=20:raise HTTPException(400,'Select 1–20 items')
        if any(len(f.getlist(k))>1 for k in ('csrf','examiner_id','reason','handoff')):
            raise HTTPException(400,'Duplicate reassignment field')
        for token in tokens:
            eid,sep,rev=str(token).partition(':')
            if not sep or len(eid)!=36 or not re.fullmatch('[0-9a-f]{64}',rev) or eid in ids:
                raise HTTPException(400,'Invalid evidence selection')
            ids[eid]=rev
        recipient=required(f,'examiner_id',36)
        reason=required(f,'reason',1000)
        handoff=optional(f,'handoff',2000)
        if any('\x00' in value for value in (*ids,recipient,reason,handoff or '')):
            raise HTTPException(400,'Invalid reassignment field')

        # Serialize case operations before locking their items in stable order.
        # Keep the original parent IDs independent of ORM identity-map refreshes.
        parents=dict(db.execute(select(Evidence.id,Evidence.case_id).where(Evidence.id.in_(ids))).all())
        if parents.keys()!=ids.keys():raise HTTPException(404,'Evidence not found')
        cases={cid:db.get(Case,cid,with_for_update=True) for cid in sorted(set(parents.values()))}
        stale='Selected record changed or case closed. No assignments saved.'
        if any(not c or c.status not in ('Active','On Hold','Awaiting Pickup') for c in cases.values()):
            raise HTTPException(409,stale)
        # Refresh even when the receiver is the signed-in user. A concurrent
        # deactivation must finish first or wait for the assignment transaction.
        receiver=db.get(User,recipient,with_for_update={'read':True},populate_existing=True)
        if not receiver or not receiver.active:raise HTTPException(400,'Select active examiner')
        changes=[]
        for eid in sorted(ids):
            e=db.get(Evidence,eid,with_for_update=True,populate_existing=True)
            i=db.get(EvidenceIntake,eid,with_for_update=True)
            if not e or e.case_id!=parents[eid] or revision(db,e,i)!=ids[eid]:
                raise HTTPException(409,stale)
            if e.examiner_id!=receiver.id:
                changes.append((e,i))
        if not changes:
            raise HTTPException(409,'Every selected item is already assigned to this examiner. No assignments or handoff notes were saved.')
        from app.notices import assignment
        try:
            for e,i in changes:
                old=e.examiner_id
                e.examiner_id=receiver.id
                if i:
                    i.revision+=1
                    i.updated=now()
                assignment(db,u,e.case_id,old,receiver.id,reason,e.id,handoff)
                audit(db,u,'whiteboard_reassigned','evidence',e.id,
                      dict(case_id=e.case_id,changes={'examiner_id':{'previous':old,'new':receiver.id}},
                           reason=reason,handoff=handoff))
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            raise HTTPException(503,'Reassignment status uncertain. Check the current assignments and inbox before retrying.') from None
        if request.headers.get('accept')=='application/json':
            return JSONResponse(dict(changed=len(changes),unchanged=len(ids)-len(changes)))
        return redirect('/whiteboard?saved=yes')

def initialize_defaults():
    # Only adds missing settings; existing choices/IDs and inactive selections are unchanged.
    additions={'Storage locations':list(SITE['stations']),'Custody IN reasons':list(IN_REASONS),'Custody OUT reasons':list(OUT_REASONS)}
    with DB.begin() as db:
        for domain,labels in additions.items():
            for label in labels:
                if not db.scalar(select(Lookup).where(Lookup.domain==domain,Lookup.label==label)):
                    obj=Lookup(domain=domain,label=label);db.add(obj);db.flush();audit(db,None,'lookup_created','lookup',obj.id,{'domain':domain,'label':label,'source':'v0.4.1 installation defaults'})
        print('Whiteboard and custody defaults initialized (existing settings unchanged).')
