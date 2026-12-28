"""Phase 2C.1: unsigned physical custody records, append-only history and rack projection."""
from datetime import datetime,timezone
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from fastapi import HTTPException,Request
from app.models import Audit,CustodyTransaction,CustodyItem,Evidence,EvidenceIntake,Lookup,User,Agency,Case,now
from app.main import app,DB,auth,audit,render,redirect,get_case,form,optional,required,utc,EASTERN,person_name
from app import transfer_attestation as signing
from app.intake import CHOICES, rack_snapshot

RACK='Power / Preservation Rack'
KINDS={'baseline':'Confirm current location (existing evidence)','move':'Internal storage move','exam':'Temporary removal for examination','return':'Return to secured storage','transfer':'Internal personnel transfer','ack':'Acknowledge receipt (unsigned)','correction':'Correct current custody record'}

def latest(db,eid):
    return db.scalar(select(CustodyItem).where(CustodyItem.evidence_id==eid).order_by(CustodyItem.sequence.desc()).limit(1))

def identity(user):
    return {'holder_id':user.id,'holder_name':person_name(user),'holder_agency':user.department}

def recorded_actor(u):return {'id':u.id,'name':person_name(u),'agency':u.department}

def receipt_state(db,e,i):
    loc=db.get(Lookup,i.storage_id) if i and i.storage_id else None
    return {'location_id':loc.id if loc else None,'location':loc.label if loc else 'Not recorded','rack_slot':e.rack_slot,'condition':i.condition if i else None,**(identity(db.get(User,i.receiver_id)) if i else {}),'ack_pending':False}

def current_state(db,e,i):
    if not i or not i.physical:return {'state':'Receipt metadata missing' if not i else 'Not applicable','location':'—','rack_slot':None,'holder_name':'—','sequence':0,'ack_pending':False}
    row=latest(db,e.id)
    if row:return {**row.after,'sequence':row.sequence,'state':'Outside laboratory' if row.after.get('outside') else 'Recorded location','ack_pending':False}
    old=receipt_state(db,e,i)
    return {**old,'holder_id':None,'holder_name':'Not confirmed','holder_agency':None,'condition':'Not confirmed','sequence':0,'state':'Current location not confirmed'}

def receipt_slot(db,e,submission_item=None):
    first=db.scalar(select(CustodyItem).where(CustodyItem.evidence_id==e.id,CustodyItem.sequence==1))
    if first:
        tx=db.get(CustodyTransaction,first.transaction_id)
        if tx.kind=='receipt':return first.after.get('rack_slot')
    if submission_item:return submission_item.fields.get('rack_slot') or None
    return first.before.get('reported_receipt_slot') if first else e.rack_slot

def create_tx(db,c,u,kind,notes=None,**details):
    tx=CustodyTransaction(case_id=c.id,actor_id=u.id,kind=kind,details={'actor':recorded_actor(u),'notes':notes or '',**details})
    attestation=tx.details.get('attestation')
    if attestation:
        from app.models import uid
        tx.id=uid()
        tx.recorded_at=tx.details.pop('signed_at')
        payload=signing.seal(attestation,tx.id,tx.recorded_at)
        tx.details.update(attestation=payload,attestation_digest=signing.digest(payload))
    db.add(tx);db.flush();return tx

def append(db,tx,e,i,prior,actual,after):
    # The evidence row is locked by the calling workflow; sequence and rack slot also have DB uniqueness constraints.
    n=(prior.sequence if prior else 0)+1
    before=dict(prior.after) if prior else ({"reported_receipt_slot":e.rack_slot,"note":"Earlier receipt metadata only; not verified historical custody"} if tx.kind=="baseline" else {})
    row=CustodyItem(transaction_id=tx.id,evidence_id=e.id,sequence=n,previous_id=prior.id if prior else None,actual_at=actual,before=before,after={**after,'item_number':e.item_number,'description':e.description})
    db.add(row)
    e.rack_slot=after.get('rack_slot')
    if tx.kind!='receipt':i.revision+=1;i.updated=now()
    db.flush()
    return row

def initial_state(db,e,i):
    state=receipt_state(db,e,i)
    service=db.get(Lookup,i.service_id).label
    state['receipt_reason']={'Acquisition Only':'Received for Acquisition Only',
        'Preservation Only':'Received for Preservation','Full Forensic Examination':'Received for Examination'}.get(service,'Received into laboratory')
    state.update(item_number=e.item_number,description=e.description)
    return state


def intake_review(db,c,u,sub,planned,f,s,actual):
    agency=db.get(Agency,c.agency_id)
    sender=sub.common.get('submitting_person','').strip()
    if agency.internal or not sender:
        raise HTTPException(400,'Select an external submission with a named submitting person.')
    if not 1<=len(planned)<=20 or any(not i.physical for _,e,i in planned):
        raise HTTPException(400,'A witnessed intake requires 1–20 physical items only.')
    states={e.id:initial_state(db,e,i) for _,e,i in planned}
    groups={(i.receiver_id,e.received,states[e.id]['receipt_reason']) for _,e,i in planned}
    if len(groups)!=1:
        raise HTTPException(400,'Review one receiver, receipt time and custody reason at a time.')
    receiver,received,reason=groups.pop()
    if utc(received)>actual:raise HTTPException(400,'Physical receipt time cannot be in the future')
    items=sorted([(e,i,None) for _,e,i in planned],key=lambda x:x[0].id)
    record=signing.review(c,u,items,'IN',sender,person_name(db.get(User,receiver)),reason,
                          {},recorded_actor(u),'',states)
    record['intake']=dict(submission_id=sub.id,revision=sub.revision,agency=agency.name,
                          received=signing.timestamp(received),receiver=receiver,
                          items={e.id:item.id for item,e,i in planned})
    for entry in record['entries']:
        entry['before']={}
    return review_screen(f,s,record,actual,{'confirm_received','submission_revision'},f.get('signing'))


def record_receipts(db,c,u,sub,physical_rows,signed=None,signed_at=None):
    """Called only inside confirmed submission completion, never on schema upgrade."""
    if not physical_rows:return
    agency=db.get(Agency,c.agency_id)
    if not agency.internal and not signed:
        raise HTTPException(409,'External physical intake requires Review and sign. Separate digital and physical submissions.')
    extra={}
    if signed:
        rec=signed['record']
        extra=dict(attestation=signed,signed_at=signed_at,
                   transferred_from=rec['releasing'],transferred_to=rec['receiving'],reason=rec['reason'])
    tx=create_tx(db,c,u,'receipt','' if signed else 'Receipt as reported in completed intake; no signatures collected.',
                 submission_id=sub.id,reported_from_name=sub.common.get('submitting_person') or 'Not recorded',
                 requesting_agency=agency.name if agency else 'Not recorded',**extra)
    if signed:
        audit(db,u,'transfer_attested','case',c.id,dict(transaction_id=tx.id,digest=tx.details['attestation_digest']))
    linked=[]
    for e,i in physical_rows:
        if utc(e.received)>now():raise HTTPException(400,'Physical receipt time cannot be in the future')
        state=initial_state(db,e,i)
        row=append(db,tx,e,i,None,utc(e.received),state)
        linked.append(row)
        audit(db,u,'custody_receipt_recorded','evidence',e.id,{'case_id':c.id,'transaction_id':tx.id,'sequence':row.sequence,'actual_at':row.actual_at.isoformat(),'location':state['location'],'rack_slot':state['rack_slot'],'reported_receiver':state['holder_name'],'unsigned':not signed})
    if signed:
        try:signing.verify(tx,linked)
        except RuntimeError:raise HTTPException(409,'Receipt changed before completion.') from None

def parse_actual(raw):
    try:
        d=datetime.fromisoformat(raw)
        if d.tzinfo or raw not in (d.strftime('%Y-%m-%dT%H:%M'),d.strftime('%Y-%m-%dT%H:%M:%S')):raise ValueError()
        x=d.replace(tzinfo=EASTERN,fold=0);y=d.replace(tzinfo=EASTERN,fold=1)
        if x.utcoffset()!=y.utcoffset():raise ValueError()
        t=x.astimezone(timezone.utc)
        if t>now():raise ValueError()
        return t
    except (ValueError,TypeError,OverflowError):raise HTTPException(400,'Enter a valid, unambiguous transfer time that is not in the future')

def rows_for(db,c):
    rows=[]
    for e,i in db.execute(select(Evidence,EvidenceIntake).join(EvidenceIntake,EvidenceIntake.evidence_id==Evidence.id).where(Evidence.case_id==c.id,EvidenceIntake.physical==True).order_by(Evidence.item_number)):
        rows.append({'e':e,'state':current_state(db,e,i)})
    return rows

def history_for(db,c):
    return db.execute(select(CustodyTransaction,CustodyItem).join(CustodyItem,CustodyItem.transaction_id==CustodyTransaction.id).where(CustodyTransaction.case_id==c.id).order_by(CustodyTransaction.recorded_at.desc(),CustodyTransaction.id,CustodyItem.sequence.desc())).all()

def view(db,u,s,c,selected='',message=None,code=200,submitted=None):
    locations=db.scalars(select(Lookup).where(Lookup.domain=='Storage locations',Lookup.active==True,Lookup.label!='Returned to Requesting Agency').order_by(Lookup.label)).all()
    people=db.scalars(select(User).where(User.active==True).order_by(User.last_name,User.first_name)).all()
    occupied={n:(case,number) for n,case,number in db.execute(select(Evidence.rack_slot,Case.incident_number,Evidence.item_number).join(Case,Case.id==Evidence.case_id).where(Evidence.rack_slot.is_not(None)))}
    r=render('custody.html',u=u,s=s,c=c,active='Cases',rows=rows_for(db,c),history=history_for(db,c),locations=locations,people=people,occupied=occupied,kinds=KINDS,conditions=CHOICES['condition']+['Unknown'],selected=selected,message=message,submitted=submitted or {},actual=now().astimezone(EASTERN).strftime('%Y-%m-%dT%H:%M:%S'))
    r.status_code=code;return r

# Current-state history remains append-only. Formal reporting includes only receipt
# events and explicitly marked boundary events, never internal movements.
IN_REASONS=('Received for Examination','Received for Acquisition Only','Received for Preservation','Returned for Additional Examination','Returned from Outside Laboratory','Other')
OUT_REASONS=('Returned to PD','Returned to Evidence','Transferred to Outside Laboratory','Released to Authorized Recipient','Other')

FINAL_OUT_REASONS = frozenset((
    'returned to pd', 'returned to evidence', 'released to authorized recipient',
))


def final_reason(label):
    return ' '.join(label.split()).casefold() in FINAL_OUT_REASONS


def formal_history(db,c):
    groups={}
    history=history_for(db,c)
    attested={}
    for tx,r in history:
        if 'attestation' in tx.details or 'attestation_digest' in tx.details:
            attested.setdefault(tx.id,(tx,[]))[1].append(r)
    receipts={}
    for event in db.scalars(select(Audit).filter_by(action='transfer_attested',object_id=c.id)):
        receipts.setdefault(event.detail.get('transaction_id'),[]).append((event.actor_id,event.detail.get('digest')))
    if set(receipts)!=set(attested) or any(
            receipts[key]!=[(tx.actor_id,tx.details.get('attestation_digest'))]
            for key,(tx,_) in attested.items()):
        raise HTTPException(409,'Signature audit mismatch. Contact the lab manager.')
    for tx,linked in attested.values():
        try:signing.verify(tx,linked)
        except RuntimeError:raise HTTPException(409,'Signature receipt mismatch. Contact the lab manager.') from None
    for tx,r in history:
        direction='IN' if tx.kind=='receipt' else tx.details.get('boundary_direction')
        if direction not in ('IN','OUT'):continue
        if tx.kind=='receipt':
            frm=tx.details.get('reported_from_name','Not recorded')+' · '+tx.details.get('requesting_agency','Not recorded')
            to=(r.after.get('holder_name') or 'Not recorded')+' · '+(r.after.get('holder_agency') or 'Not recorded')
            reason=r.after.get('receipt_reason','Received into laboratory')
        else:
            frm=tx.details['transferred_from'];to=tx.details['transferred_to'];reason=tx.details['reason']
        key=(tx.id,r.actual_at,direction,frm,to,reason)
        if key not in groups:groups[key]={'at':r.actual_at,'direction':direction,'frm':frm,'to':to,'reason':reason,'items':[],'signed':tx.details.get('attestation'),'fingerprint':tx.details.get('attestation_digest'),'witness':tx.details.get('actor')}
        groups[key]['items'].append(r.after['item_number'])
    return sorted(groups.values(),key=lambda x:utc(x['at']))

def transfer_reasons(db,direction):
    rows=db.scalars(select(Lookup).where(Lookup.domain=='Custody '+direction+' reasons').order_by(Lookup.label)).all()
    return [r.label for r in rows if r.active] if rows else (IN_REASONS if direction=='IN' else OUT_REASONS)

def internal_locations(db):
    return db.scalars(select(Lookup).where(Lookup.domain=='Storage locations',Lookup.active==True,Lookup.label.not_in(('Returned to Requesting Agency','Agency Evidence Storage'))).order_by(Lookup.label)).all()

def destination(db,f,items):
    loc=db.get(Lookup,required(f,'location_id',36),with_for_update=True)
    if not loc or not loc.active or loc.domain!='Storage locations' or loc.label in ('Returned to Requesting Agency','Agency Evidence Storage'):raise HTTPException(400,'Select an active internal location')
    raw=str(f.get('rack_slot',''));slot=None
    if loc.label==RACK:
        if len(items)!=1 or not raw.isdigit() or not 1<=int(raw)<=25:raise HTTPException(400,'Select one item and a rack position from 1–25')
        slot=int(raw);other=db.scalar(select(Evidence.id).where(Evidence.rack_slot==slot,Evidence.id!=items[0][0].id))
        if other:raise HTTPException(409,'Power rack slot already occupied')
    elif raw:raise HTTPException(400,'Rack position applies only to the rack')
    detail=optional(f,'location_detail',500)
    if loc.label=='Other' and not detail:raise HTTPException(400,'Specify the internal location')
    return {'location_id':loc.id,'location':loc.label,'location_detail':detail,'rack_slot':slot,'outside':False}

def selected_items(db,c,tokens):
    if not 1<=len(tokens)<=20 or len(set(tokens))!=len(tokens):raise HTTPException(400,'Select 1–20 distinct evidence items')
    ids={}
    for token in tokens:
        eid,sep,ver=str(token).partition(':')
        if not sep or len(eid)!=36 or not ver.isdigit() or len(ver)>8 or eid in ids:raise HTTPException(400,'Invalid evidence selection')
        ids[eid]=int(ver)
    result=[]
    for eid in sorted(ids):
        e=db.get(Evidence,eid,with_for_update=True);i=db.get(EvidenceIntake,eid,with_for_update=True)
        if not e or e.case_id!=c.id or not i or not i.physical:raise HTTPException(400,'Select registered physical evidence from this case')
        prior=latest(db,eid)
        if ids[eid]!=(prior.sequence if prior else 0):raise HTTPException(409,'Location changed; reload before saving')
        result.append((e,i,prior))
    return result

def record_location(db,c,u,e,i,prior,where):
    if prior and prior.after.get('outside'):raise HTTPException(409,'Evidence is outside the lab; record IN before changing internal location')
    before=prior.after if prior else receipt_state(db,e,i)
    if prior and all(before.get(k)==where.get(k) for k in ('location_id','rack_slot','location_detail')):return
    after={**before,**where,**identity(u),'ack_pending':False}
    tx=create_tx(db,c,u,'move' if prior else 'baseline',internal_location_only=True)
    row=append(db,tx,e,i,prior,now(),after)
    audit(db,u,'custody_internal_location','evidence',e.id,{'case_id':c.id,'transaction_id':tx.id,'previous_location':before.get('location'),'new_location':after['location'],'rack_slot':after['rack_slot']})

def custody_form(db, u, s, c, selected='', saved='', fields=None, message=None):
    rows = rows_for(db,c)
    for row in rows:
        if not row['state'].get('outside'):
            continue
        prior = latest(db,row['e'].id)
        details = db.get(CustodyTransaction, prior.transaction_id).details
        row['origin'] = details.get('transferred_to','')
        row['from_lab'] = details.get('reason') == 'Transferred to Outside Laboratory'
        if selected == row['e'].id and fields is None:
            fields = dict(direction='IN', transferred_from=row['origin'],
                          transferred_to=person_name(u)+' · '+u.department,
                          reason='Returned from Outside Laboratory' if row['from_lab'] else '')
    response = render('custody.html', u=u, s=s, c=c, active='Cases', rows=rows,
                      formal=formal_history(db,c), signing_enabled=signing.enabled(), locations=internal_locations(db), occupied=rack_snapshot(db,c),
                      in_reasons=transfer_reasons(db,'IN'), out_reasons=[r for r in transfer_reasons(db,'OUT') if not final_reason(r)],
                      selected=selected, saved=saved, actor=person_name(u)+' · '+u.department,
                      fields=fields or {}, message=message)
    if message:
        response.status_code = 400
    return response

@app.get('/cases/{cid}/custody')
def custody_page(cid:str,request:Request,item:str='',saved:str=''):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid)
        return custody_form(db,u,s,c,item,saved)

@app.post('/custody/review-status')
async def review_status(request:Request):
    from fastapi.responses import JSONResponse
    try:
        with DB() as db:
            _,session=auth(db,request,touch=False)
            f=await form(request,session)
            ms=signing.remaining(session,f.get('review_digest'),now())
    except (HTTPException,TypeError):
        ms=0
    return JSONResponse({'remaining_ms':ms},status_code=200 if ms else 409)


def review_screen(f,s,record,actual,allowed,mode):
    """Rebuild the transaction before each call. Only final success returns a payload."""
    pairs=list(f.multi_items() if hasattr(f,'multi_items') else f.items())
    if len([k for k,v in pairs if k!='items'])!=len({k for k,v in pairs if k!='items'}):
        raise HTTPException(400,'Duplicate transfer fields')
    if mode=='review':
        record['reviewed_at']=signing.timestamp(actual)
        fingerprint=signing.issue(record,s)
    elif mode in ('entries','accept'):
        signing.check(f,record,s,mode,actual)
        if f.get('review_cancel')=='yes':
            signing.transition(s,f['review_digest'])
            return None,render('transfer_cancelled.html')
        if mode=='entries':
            signing.confirm_entries(f,record)
            fingerprint=signing.challenge(record,s,'accept')
            signing.transition(s,f['review_digest'],fingerprint)
        else:
            signed=signing.accept(f,record)
            signing.transition(s,f['review_digest'])
            return signed,None
    else:
        raise HTTPException(400,'Invalid signing request')
    stage='entries' if mode=='review' else 'accept'
    response=render('transfer_review.html',s=s,record=record,stage=stage,
                    fingerprint=fingerprint,transfer=[(k,v) for k,v in pairs if k in allowed])
    response.headers['Cache-Control']='no-store'
    return None,response


@app.post('/cases/{cid}/custody')
async def custody_save(cid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);f=await form(request,s);c=get_case(db,cid,True)
        request.state.signer_view='review_digest' in f
        if c.status not in ('Active','On Hold','Awaiting Pickup'):raise HTTPException(409,'Case is not open for evidence movements')
        direction=required(f,'direction',10)
        if direction not in ('IN','OUT'):raise HTTPException(400,'Choose IN or OUT')
        if not f.getlist('items'):
            return custody_form(db,u,s,c,fields=f,message=f'No evidence items selected. Check at least one evidence item before recording the {direction} transaction.')
        frm=required(f,'transferred_from',500);to=required(f,'transferred_to',500);reason=required(f,'reason',200)
        if reason not in transfer_reasons(db,direction):raise HTTPException(400,'Select a transfer reason')
        if reason=='Other':reason=required(f,'other_reason',500)
        if direction=='OUT' and final_reason(reason):
            raise HTTPException(400,'Use Evidence Return & Case Closure for a final return.')
        items=selected_items(db,c,f.getlist('items'))
        if f.get('confirm')!='yes':raise HTTPException(400,'Confirm physical boundary transfer')
        # Legacy evidence may have no IN entry. Never invent one; an observed OUT is recorded as such.
        for e,i,prior in items:
            if direction=='IN' and (not prior or not prior.after.get('outside')):raise HTTPException(409,'IN applies to evidence previously recorded OUT; initial IN is recorded at intake')
            if direction=='OUT' and prior and prior.after.get('outside'):raise HTTPException(409,'Evidence is already recorded outside the lab')
        where=destination(db,f,items) if direction=='IN' else {'location_id':None,'location':'Outside laboratory','location_detail':None,'rack_slot':None,'outside':True}
        states={}
        for e,i,prior in items:
            state={**(prior.after if prior else receipt_state(db,e,i)),**where,**identity(u),
                   'ack_pending':False,'item_number':e.item_number,'description':e.description}
            if direction=='OUT':state.update(holder_id=None,holder_name=to,holder_agency='')
            states[e.id]=state
        signed=None
        mode=f.get('signing')
        if not mode:raise HTTPException(409,'Review and sign the boundary transfer.')
        notes=optional(f,'transfer_notes',1000) or ''
        actual=now()
        if any(k.startswith(('signing','review','releasing_','receiving_','witness')) for k in f):
            record=signing.review(c,u,items,direction,frm,to,reason,where,recorded_actor(u),notes,states)
            allowed={'items','direction','transferred_from','transferred_to','reason','other_reason',
                     'location_id','rack_slot','location_detail','confirm','transfer_notes'}
            signed,response=review_screen(f,s,record,actual,allowed,mode)
            if response is not None:return response
        try:
            # Use baseline for a legacy first OUT, transfer for subsequent events. Details identify the formal boundary.
            groups={}
            for e,i,prior in items:groups.setdefault('transfer' if prior else 'baseline',[]).append((e,i,prior))
            for kind,group in groups.items():
                tx=create_tx(db,c,u,kind,notes=notes,boundary_direction=direction,transferred_from=frm,transferred_to=to,reason=reason,
                             **(dict(attestation=signed,signed_at=actual) if signed else {}))
                if signed:
                    audit(db,u,'transfer_attested','case',cid,dict(transaction_id=tx.id,digest=tx.details['attestation_digest']))
                for e,i,prior in group:
                    row=append(db,tx,e,i,prior,actual,states[e.id])
                    audit(db,u,'custody_boundary_'+direction.lower(),'evidence',e.id,{'case_id':cid,'transaction_id':tx.id,'direction':direction,'from':frm,'to':to,'reason':reason})
            db.commit()
        except IntegrityError:
            db.rollback();raise HTTPException(409,'Concurrent update or occupied rack slot; no transfer saved')
        return redirect(f'/cases/{cid}/custody?saved=yes')

@app.get('/cases/{cid}/custody/print')
def custody_print(cid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid);history=formal_history(db,c)
        audit(db,u,'custody_history_viewed_for_print','case',cid,{'transactions':len(history),'unsigned':any(not x['signed'] for x in history),'attested_groups':sum(bool(x['signed']) for x in history)});db.commit()
        return render('custody_print.html',u=u,s=s,c=c,agency=db.get(Agency,c.agency_id),formal=history,generated=now(),active='Cases')

def inventory(db):
    # All registered physical items; assignment to an examiner remains independent.
    result=[]
    for e,i,c in db.execute(select(Evidence,EvidenceIntake,Case).join(EvidenceIntake,EvidenceIntake.evidence_id==Evidence.id).join(Case,Case.id==Evidence.case_id).where(EvidenceIntake.physical==True).order_by(Case.incident_number,Evidence.item_number)):
        result.append({'e':e,'c':c,'state':current_state(db,e,i)})
    return result

@app.get('/custody')
def custody_inventory(request:Request,q:str='',state:str='',page:int=1):
    with DB() as db:
        u,s=auth(db,request)
        if state not in ('','unconfirmed','pending','rack'):raise HTTPException(400,'Invalid custody filter')
        if len(q)>200 or page<1:raise HTTPException(400,'Invalid custody search')
        all_rows=inventory(db);rows=[];needle=q.casefold().strip()
        for r in all_rows:
            x=r['state'];e=r['e'];c=r['c']
            if state=='unconfirmed' and x['sequence']!=0:continue
            if state=='pending' and not x['ack_pending']:continue
            if state=='rack' and x['location']!=RACK:continue
            text=' '.join(str(v or '') for v in (c.incident_number,c.name,e.item_number,e.description,x.get('location'),x.get('location_detail'),x.get('holder_name'))).casefold()
            if needle and needle not in text:continue
            rows.append(r)
        size=100;total=len(rows);pages=max(1,(total+size-1)//size);page=min(page,pages)
        return render('custody_inventory.html',u=u,s=s,active='Custody',rows=rows[(page-1)*size:page*size],q=q,state=state,page=page,pages=pages,total=total,physical_count=len(all_rows),unconfirmed=sum(x['state']['sequence']==0 for x in all_rows),pending=sum(x['state']['ack_pending'] for x in all_rows))
