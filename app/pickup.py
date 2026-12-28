"""Physical handoff and closure. Notices are append-only case events, never report deliveries."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.main import T, app, auth, audit, DB, EASTERN, form, get_case, person_name, redirect, render, utc
from app.models import (Acquisition, Agency, Audit, Case, CustodyTransaction, Evidence,
                        EvidenceIntake, EvidenceSubmission, Examination, ForensicReport,
                        Publication, Edition, now)
from app import custody, transfer_attestation as signing
from app.workflow import current_status

def pickup_time(value):
    return datetime.fromisoformat(value).astimezone(EASTERN).strftime('%m/%d/%Y %H:%M:%S %Z')


T.filters['pickup_time']=pickup_time
OPEN = ('Active', 'Awaiting Pickup', 'On Hold')
FINAL = ('Completed', 'unable to process', 'cancelled')
EVENTS = ('pickup_ready', 'pickup_notice', 'pickup_return', 'case_closed', 'case_reopened')


def require(condition, message, code=400):
    if not condition:
        raise HTTPException(code, message)


def field(f, key, label, maximum=200, mandatory=True):
    value = f.get(key, '').strip()
    require(value or not mandatory, 'Enter '+label+'.')
    require(len(value) <= maximum and '\x00' not in value, f'Check {label} (limit {maximum} characters).')
    return value


def due_date(value):
    return datetime.fromisoformat(value).astimezone(EASTERN).date() + timedelta(days=30)


def inventory(db, c, clock):
    events = db.scalars(select(Audit).where(Audit.object_type=='case', Audit.object_id==c.id,
                        Audit.action.in_(EVENTS)).order_by(Audit.at.desc(), Audit.id.desc())).all()
    history = custody.history_for(db, c)
    previous = {}
    last_out = {}
    last_in={}
    for tx, item in history:
        if item.evidence_id not in previous or item.sequence > previous[item.evidence_id][1].sequence:
            previous[item.evidence_id] = (tx, item)
        if tx.details.get('boundary_direction') == 'IN':
            last_in[item.evidence_id]=max(last_in.get(item.evidence_id,0),item.sequence)
        if tx.details.get('boundary_direction') == 'OUT':
            last_out[item.evidence_id] = max(last_out.get(item.evidence_id, 0), item.sequence)
    notices, ready = {}, {}
    for event in events:
        if event.action in ('pickup_notice','pickup_ready'):
            for link in event.detail['items']:
                if link['sequence'] > last_out.get(link['id'], 0) or not last_out.get(link['id']):
                    target=notices if event.action=='pickup_notice' else ready
                    target[link['id']] = event
    rows = []
    for e, intake in db.execute(select(Evidence, EvidenceIntake).outerjoin(EvidenceIntake,
            EvidenceIntake.evidence_id==Evidence.id).where(Evidence.case_id==c.id).order_by(Evidence.item_number)):
        tx, last = previous.get(e.id, (None, None))
        outside = bool(last and last.after.get('outside'))
        physical = bool(intake and intake.physical)
        notice = notices.get(e.id) if physical and not outside else None
        staged=physical and not outside and not notice and e.id in ready
        due = due_date(notice.detail['actual']) if notice else None
        # A reason label is descriptive. Only the dedicated return flow records disposition.
        returned = (physical and outside and last.after.get('outside') is True
                    and tx.details.get('boundary_direction')=='OUT'
                    and tx.details.get('final_return') is True)
        overdue = bool(due and clock.astimezone(EASTERN).date() > due)
        label = ('Missing intake' if not intake else 'Digital only' if not physical else
                 'Returned' if returned else 'Off-site transfer' if outside else
                 'Overdue' if overdue else 'Awaiting pickup' if due else 'Ready for notice' if staged else 'In lab' if last else 'Location unconfirmed')
        rows.append(dict(e=e, intake=intake, physical=physical, outside=outside, returned=returned,
                         label=label, staged=staged, last_in=next((it.actual_at for tx,it in history if it.evidence_id==e.id and it.sequence==last_in.get(e.id)),None),due=due, overdue=overdue, notice=notice, last=last,
                         token=f'{e.id}:{last.sequence if last else 0}'))
    return rows, events


def verified_returns(db, c):
    # Validate the full case, including past handoffs followed by a new IN.
    # Keep a malformed receipt in one case from blocking other cases.
    from app.custody_validate import check_pickups
    txs, grouped = {}, {}
    for tx, item in custody.history_for(db, c):
        txs[tx.id] = tx
        grouped.setdefault(tx.id, []).append(item)
    try:
        check_pickups(db, txs, grouped, case_id=c.id)
        return custody.formal_history(db, c)
    except (RuntimeError, KeyError, IndexError, TypeError, AttributeError, ValueError):
        raise HTTPException(409,'Return receipt mismatch. Contact the lab manager.') from None


def review(db, c):
    rows, events = inventory(db, c, now())
    if any(row['returned'] for row in rows) or any(event.action=='pickup_return' for event in events):
        verified_returns(db, c)
    issues = []
    if not rows:
        issues.append('No registered items.')
    if db.scalar(select(EvidenceSubmission.id).where(EvidenceSubmission.case_id==c.id,
                                                      EvidenceSubmission.state=='Draft')):
        issues.append('Resolve pending evidence submissions.')
    reports = db.scalars(select(Publication).where(Publication.case_id==c.id)).all()
    covered = set()
    report_blocked = False
    for r in reports:
        # Retirement is only for never-frozen drafts. Fail closed on inconsistent records.
        if r.status == 'Retired' and not db.scalar(select(Edition.id).where(Edition.report_id==r.id).limit(1)):
            continue
        if r.status != 'Released':
            report_blocked = True
            issues.append(f'{r.kind} {r.id[:8]} · {r.status}. Complete report delivery.')
        else:
            covered.update(r.scope)
    if db.scalar(select(ForensicReport.id).where(ForensicReport.case_id==c.id,
                                                 ForensicReport.status=='Awaiting QA')):
        issues.append('Resolve pending legacy report QA.')
        report_blocked = True
    uncovered = []
    workflow_blocked = disposition_blocked = work_blocked = False
    for row in rows:
        e = row['e']
        if e.id not in covered:
            uncovered.append(e.item_number)
        if not row['intake'] or row['physical'] and not row['returned']:
            disposition_blocked = True
            issues.append(f'#{e.item_number} · {row["label"]}. Verify final disposition.')
        if current_status(e.status) not in FINAL:
            workflow_blocked = True
            issues.append(f'#{e.item_number} · {e.status}. Complete the workflow on the whiteboard.')
        if any(db.scalar(select(m.id).where(m.evidence_id==e.id, m.completed.is_(None)))
               for m in (Acquisition, Examination)):
            work_blocked = True
            issues.append(f'#{e.item_number} has work in progress.')
    state = [c.status, c.agency_id, c.incident_number, [v.id for v in events],
             [(x['token'], x['e'].status, x['e'].description) for x in rows],
             sorted((r.id, r.revision, r.status) for r in reports), issues]
    return dict(rows=rows, events=events, issues=issues, uncovered=uncovered,
                workflow_blocked=workflow_blocked, report_blocked=report_blocked,
                disposition_blocked=disposition_blocked, work_blocked=work_blocked,
                stamp=sha256(json.dumps(state).encode()).hexdigest())


def page(db, u, s, c, data, f=None, error=None):
    response = render('pickup.html', u=u, s=s, c=c, active='Reports & Release',
                      agency=db.get(Agency, c.agency_id), opened=c.status in OPEN,
                      signing_enabled=signing.enabled(),saved=f or {}, error=error.detail if error else '', **data)
    response.headers['Cache-Control']='no-store'
    if error:
        response.status_code=error.status_code
    return response


@app.get('/pickups')
def queue(request: Request, view: str='waiting'):
    with DB() as db:
        u,s=auth(db,request)
        require(view in ('ready','waiting','overdue','all'), 'Unknown queue.')
        pending=[]
        clock=now()
        for c in db.scalars(select(Case).where(Case.status.in_(OPEN))):
            for row in inventory(db,c,clock)[0]:
                if row['physical'] and not row['outside']:
                    pending.append(dict(row,c=c))
        pending.sort(key=lambda x:(x['due'] is None,x['due'],x['c'].incident_number))
        return render('pickup.html',u=u,s=s,active='Reports & Release',queue=pending,view=view)


@app.get('/cases/{cid}/pickup')
def detail(request: Request, cid: str):
    with DB() as db:
        u,s=auth(db,request)
        c=get_case(db,cid)
        return page(db,u,s,c,review(db,c))


def record(db,c,u,f,data,s=None):
    action=f.get('action')
    witnessed=action=='pickup_witnessed'
    if witnessed:
        require(signing.enabled() and s is not None,'Signature exercise is disabled',403)
        action='pickup_return'
    elif any(k.startswith(('signing','review','releasing_','receiving_','witness')) for k in f):
        raise HTTPException(400,'Invalid signing request')
    require(action in EVENTS,'Choose a valid action.')
    require(f.get('stamp')==data['stamp'],'Records changed. Reload and check the current items before retrying.',409)
    require(c.status=='Closed' if action=='case_reopened' else c.status in OPEN,'Case status changed.',409)
    info=dict(actor=person_name(u),previous_status=c.status)
    if action=='case_reopened':
        info['reason']=field(f,'reason','a reopening reason',1000)
        c.status='Active'
    elif action=='case_closed':
        require(not data['issues'],'Resolve the closure checklist first.',409)
        require(f.get('confirmed')=='yes','Confirm all applicable work, reports and returns.')
        if data['uncovered']:
            info.update(no_report_items=data['uncovered'],reason=field(f,'reason','why no report is required',1000))
        info['items']=[row['token'] for row in data['rows']]
        c.status='Closed'
    else:
        require(len(f.getlist('action'))==1,'Choose only one action.')
        require(f.get('items'),'Select at least one physical evidence item.')
        items=custody.selected_items(db,c,f.getlist('items'))
        require(all(not p or not p.after.get('outside') for e,i,p in items),'An item is already outside the lab.',409)
        if action=='pickup_ready':
            require(f.get('ready_ok')=='yes','Confirm the selected items are ready for pickup.')
            marked={x['e'].id for x in data['rows'] if x['notice'] or x['staged']}
            require(not any(e.id in marked for e,i,p in items),'An item is already ready or awaiting pickup.')
            info['items']=[dict(id=e.id,number=e.item_number,sequence=p.sequence if p else 0) for e,i,p in items]
            audit(db,u,action,'case',c.id,info)
            return
        require(f.get('notice_ok' if action=='pickup_notice' else 'return_ok')=='yes','Confirm the recorded action actually occurred.')
        info.update(recipient=field(f,'recipient','a recipient'),notes=field(f,'notes','notes',1000,False),
                    items=[dict(id=e.id,number=e.item_number,sequence=p.sequence if p else 0) for e,i,p in items])
        if action=='pickup_notice':
            notified={x['e'].id for x in data['rows'] if x['notice']}
            require(not any(e.id in notified for e,i,p in items),'A notice already exists. The original deadline is unchanged.')
            when=now() if not f.get('actual') else custody.parse_actual(f['actual'])
            for e,i,p in items:
                require(when>=utc(e.received),'Notice predates receipt.')
                inbound=next(x['last_in'] for x in data['rows'] if x['e'].id==e.id)
                if inbound:require(when>=utc(inbound),'Notice predates return to the lab.')
            info.update(actual=when.isoformat(),method=field(f,'method','the notification method'))
        else:
            agency=db.get(Agency,c.agency_id)
            info.update(agency=field(f,'agency','the receiving agency'),reference=field(f,'reference','a recipient ID or receipt reference'),
                        acknowledgment=field(f,'acknowledgment','the tracking reference',500,False),incident=c.incident_number,
                        requesting=agency.name,case_name=c.name,internal=agency.internal)
            require(agency.internal or witnessed,'External return requires both signatures.',409)
            reason='Returned to Evidence' if agency.internal else 'Returned to PD'
            require(reason in custody.transfer_reasons(db,'OUT'),'Enable the applicable OUT reason in custody configuration.')
            groups={}
            for e,i,p in items:
                groups.setdefault('transfer' if p else 'baseline',[]).append((e,i,p))
            info['transactions']=[]
            when=now()
            destination=dict(location_id=None,location='Outside laboratory',location_detail=None,
                             rack_slot=None,outside=True)
            states={}
            for e,i,p in items:
                require(when>=utc(p.actual_at if p else e.received),'Check custody timestamps.')
                state=dict(p.after if p else custody.receipt_state(db,e,i))
                state.update(**destination,holder_id=None,holder_name=info['recipient'],
                             holder_agency=info['agency'],ack_pending=False,item_number=e.item_number,
                             description=e.description)
                states[e.id]=state
            extra=dict(final_return=True,recipient_agency=info['agency'],reference=info['reference'],
                       acknowledgment=info['acknowledgment'])
            signed=None
            if witnessed:
                require(not agency.internal,'Use the internal evidence return procedure for this agency.')
                record_data=signing.review(c,u,items,'OUT',info['actor'],info['recipient'],reason,
                                           destination,custody.recorded_actor(u),info['notes'],states)
                record_data.update(pickup=extra,disposition_stamp=data['stamp'],
                                   requesting=agency.name,case_name=c.name)
                allowed={'items','recipient','notes','agency','reference','acknowledgment',
                         'action','stamp','return_ok'}
                signed,response=custody.review_screen(f,s,record_data,when,allowed,f.get('signing','review'))
                if response is not None:return response
            for kind,group in groups.items():
                tx=custody.create_tx(db,c,u,kind,info['notes'],boundary_direction='OUT',
                    transferred_from=info['actor'],transferred_to=info['recipient'],reason=reason,**extra,
                    **(dict(attestation=signed,signed_at=when) if signed else {}))
                if signed:
                    info['attestation_digest']=tx.details['attestation_digest']
                    audit(db,u,'transfer_attested','case',c.id,dict(transaction_id=tx.id,digest=info['attestation_digest']))
                info['transactions'].append(tx.id)
                for e,i,p in group:
                    after=states[e.id]
                    custody.append(db,tx,e,i,p,when,after)
                    audit(db,u,'custody_boundary_out','evidence',e.id,{'case_id':c.id,'transaction_id':tx.id,
                        'direction':'OUT','from':info['actor'],'to':info['recipient'],'reason':reason})
                    next(x for x in info['items'] if x['id']==e.id)['description']=e.description
            info['actual']=when.isoformat()
    info['status']=c.status
    audit(db,u,action,'case',c.id,info)


@app.post('/cases/{cid}/pickup')
async def submit(request: Request,cid: str):
    with DB() as db:
        u,s=auth(db,request)
        f=await form(request,s)
        c=get_case(db,cid,True)
        request.state.signer_view='review_digest' in f
        data=review(db,c)
        try:
            response=record(db,c,u,f,data,s)
            if response is not None:return response
            db.commit()
        except (HTTPException,IntegrityError) as exc:
            db.rollback()
            error=exc if isinstance(exc,HTTPException) else HTTPException(409,'Concurrent change. Reload before retrying.')
            return page(db,u,s,c,review(db,c),f,error)
        return redirect('/cases/'+cid+'/pickup')


@app.get('/cases/{cid}/pickup/{event_id}/receipt')
def receipt(request:Request,cid:str,event_id:str):
    with DB() as db:
        u,s=auth(db,request)
        event=db.get(Audit,event_id)
        require(event and event.object_type=='case' and event.object_id==cid and event.action=='pickup_return',
                'Receipt unavailable.',404)
        detail=event.detail
        signed=None
        linked=[r for r in verified_returns(db,get_case(db,cid)) if r['signed']
                and r['signed']['transaction'] in detail['transactions']]
        if linked or 'attestation_digest' in detail:
            require(len(linked)==1 and len(detail['transactions'])==1 and
                    linked[0]['fingerprint']==detail.get('attestation_digest'),'Receipt verification failed.',409)
            signed=linked[0]['signed']
            require(signing.matches_pickup(signed,detail) and event.actor_id==signed['record']['actor'],
                    'Return details changed.',409)
        response=render('return_receipt.html',signed=signed,u=u,s=s,active='Reports & Release',event=event,d=event.detail)
        response.headers['Cache-Control']='no-store'
        return response
