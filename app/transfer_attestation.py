"""Fictional witnessed transfer exercise. No external identity provider or PKI."""
import os
import secrets
import hmac
from threading import Lock
from collections import OrderedDict
import json
from hashlib import sha256
from datetime import datetime, timezone
from fastapi import HTTPException

_KEY = secrets.token_bytes(32)
WINDOW = 600
_active = OrderedDict()
_lock = Lock()
STATEMENT='I confirm that I personally transferred or received the listed items as shown and intend my typed entry to be my electronic signature.'


def enabled():
    return os.getenv('DFL_WITNESSED')=='approved-v1'


def digest(value):
    return sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()


def timestamp(dt):
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


def review(case,user,items,direction,frm,to,reason,where,witness,notes,states):
    if not enabled():
        raise HTTPException(403,'Signature exercise is disabled')
    if len({prior is None for _,_,prior in items})!=1:
        raise HTTPException(409,'Record legacy and registered transfers separately.')
    if frm.casefold()==to.casefold():
        raise HTTPException(400,'The two parties must be distinct.')
    entries=[]
    for e,i,prior in items:
        before = prior.after if prior else {
            'reported_receipt_slot':e.rack_slot,
            'note':'Earlier receipt metadata only; not verified historical custody'}
        entries.append(dict(evidence=e.id,number=e.item_number,description=e.description,
                            prior=prior.id if prior else None,revision=i.revision,
                            sequence=prior.sequence+1 if prior else 1,
                            before=before,after=states[e.id]))
    return dict(version=2,case=case.id,incident=case.incident_number,actor=user.id,
                witness=witness,notes=notes,direction=direction,releasing=frm,
                receiving=to,reason=reason,destination=where,statement=STATEMENT,entries=entries)


def _challenge(record,session,stage,nonce):
    message=digest([record,session.csrf,stage,nonce])
    return hmac.digest(_KEY,message.encode(),'sha256').hex()


def challenge(record,session,stage):
    # Restart, worker change or supersession requires a fresh review.
    with _lock:
        pending=_active.get(digest(session.csrf))
        if pending is None:
            raise HTTPException(409,'Review superseded or already closed. Start again.')
        nonce=pending[2]
    return _challenge(record,session,stage,nonce)


def issue(record,session):
    # A repeated clock tick must never reactivate an earlier review. The nonce
    # stays in worker memory and is excluded from forms and historical receipts.
    nonce=secrets.token_hex(32)
    token=_challenge(record,session,'entries',nonce)
    key=digest(session.csrf)
    with _lock:
        _active[key]=(token,record['reviewed_at'],nonce)
        _active.move_to_end(key)
        if len(_active)>1024:
            _active.popitem(last=False)
    return token


def transition(session,token,next_token=None):
    key=digest(session.csrf)
    with _lock:
        if key not in _active or _active[key][0]!=token:
            raise HTTPException(409,'Review superseded or already closed. Start again.')
        if next_token is None:
            del _active[key]
        else:
            _active[key]=(next_token,*_active[key][1:])


def remaining(session,token,at):
    """Check a pending review without extending its deadline or the login session."""
    key=digest(session.csrf)
    with _lock:
        pending=_active.get(key)
        if not enabled() or not pending or not isinstance(token,str) or not token.isascii() or not hmac.compare_digest(pending[0],token):
            return 0
        age=(at-datetime.fromisoformat(pending[1])).total_seconds()
        if not 0<=age<WINDOW:
            del _active[key]
            return 0
        return int((WINDOW-age)*1000)


def check(form,record,session,stage,at):
    issued=form.get('reviewed_at','')
    try:
        age=(at-datetime.fromisoformat(issued)).total_seconds()
    except (ValueError,TypeError,OverflowError):
        age=-1
    record['reviewed_at']=issued
    supplied=form.get('review_digest','')
    if not (0 <= age < WINDOW and isinstance(supplied,str) and supplied.isascii()
            and hmac.compare_digest(supplied,challenge(record,session,stage))):
        raise HTTPException(409,'Transfer review expired or changed. Review the transfer again.')


def confirm_entries(form,record):
    for role in ('releasing','receiving'):
        if form.get(role+'_intent')!='yes' or form.get(role+'_signature','').strip()!=record[role]:
            raise HTTPException(400,'Check the '+role+' entry and personal confirmation.')

def accept(form,record):
    if form.get('witness')!='yes':
        raise HTTPException(400,'The examiner must witness both entries.')
    return dict(record=record,witnessed=True,method='witnessed typed entry · Portable v1',
                signatures={role:record[role] for role in ('releasing','receiving')})


def seal(attestation,transaction,at):
    return dict(attestation,transaction=transaction,at=timestamp(at))


def verify(tx,rows):
    payload=tx.details.get('attestation')
    if payload is None:
        if 'attestation_digest' in tx.details:raise RuntimeError('Missing transfer attestation')
        return
    try:
        record=payload['record']
        entries=[dict(evidence=r.evidence_id,number=r.after['item_number'],
                      description=r.after['description'],prior=r.previous_id) for r in sorted(rows,key=lambda r:r.evidence_id)]
        expected=record['entries']
        if 'version' in record:
            expected=[{k:e[k] for k in ('evidence','number','description','prior')} for e in expected]
        elif set(record)!={'case','incident','actor','direction','releasing','receiving',
                           'reason','destination','statement','entries'}:
            # Only the original manual boundary receipt lacked a version.
            raise ValueError('Unrecognized earlier receipt')
        if payload['method']!='witnessed typed entry · Portable v1':
            raise ValueError('Unknown confirmation method')
        occurred=payload['at']
        if tx.kind=='receipt' or 'intake' in record:
            intake=record['intake']
            occurred=intake['received']
            if not (tx.kind=='receipt' and record['direction']=='IN' and not record['destination']
                    and intake['submission_id']==tx.details['submission_id']
                    and intake['agency']==tx.details['requesting_agency']
                    and record['releasing']==tx.details['reported_from_name'] and 'boundary_direction' not in tx.details
                    and set(intake['items'])=={r.evidence_id for r in rows}
                    and datetime.fromisoformat(occurred)<=datetime.fromisoformat(payload['at'])
                    and all(r.previous_id is None and r.sequence==1 and not r.after.get('outside')
                            and r.after['holder_id']==intake['receiver']
                            and r.after['holder_name']==record['receiving']
                            and r.after['receipt_reason']==record['reason'] for r in rows)):
                raise ValueError('Invalid receipt')
        valid=(bool(entries) and digest(payload)==tx.details['attestation_digest']
               and payload['transaction']==tx.id and record['case']==tx.case_id
               and record['actor']==tx.actor_id and payload['witnessed'] is True
               and expected==entries and record['statement']==STATEMENT
               and record['direction']==('IN' if tx.kind=='receipt' else tx.details['boundary_direction'])
               and record['reason']==tx.details['reason']
               and record['releasing']==payload['signatures']['releasing']==tx.details['transferred_from']
               and record['receiving']==payload['signatures']['receiving']==tx.details['transferred_to']
               and all(timestamp(r.actual_at)==occurred and
                       all(r.after.get(k)==v for k,v in record['destination'].items()) for r in rows))
        if 'pickup' in record or tx.details.get('final_return'):
            extra=record['pickup']
            valid=(valid and extra['final_return'] is True and record['direction']=='OUT'
                   and set(extra)=={'final_return','recipient_agency','reference','acknowledgment'}
                   and all(tx.details[k]==v for k,v in extra.items()))
        if 'version' in record:
            elapsed=(datetime.fromisoformat(payload['at'])-datetime.fromisoformat(record['reviewed_at'])).total_seconds()
            valid=(valid and record['version']==2 and 0<=elapsed<=WINDOW
                   and timestamp(tx.recorded_at)==payload['at']
                   and record['witness']==tx.details['actor'] and record['witness']['id']==tx.actor_id
                   and record['notes']==tx.details['notes']
                   and all(row.transaction_id==tx.id and row.sequence==entry['sequence']
                           and row.before==entry['before'] and row.after==entry['after']
                           for row,entry in zip(sorted(rows,key=lambda r:r.evidence_id),record['entries'],strict=True)))
    except (KeyError,TypeError,AttributeError,ValueError,OverflowError):
        valid=False
    if not valid:raise RuntimeError('Transfer attestation integrity mismatch')


def matches_pickup(payload,detail):
    try:
        r=payload['record']
        extra=r['pickup']
        return (detail['transactions']==[payload['transaction']] and detail['actual']==payload['at']
                and detail['internal'] is False and detail['incident']==r['incident']
                and detail['case_name']==r['case_name'] and detail['requesting']==r['requesting']
                and detail['actor']==r['releasing'] and detail['recipient']==r['receiving']
                and detail['agency']==extra['recipient_agency'] and detail['reference']==extra['reference']
                and detail['acknowledgment']==extra['acknowledgment'] and detail['notes']==r['notes']
                and detail['items']==[dict(id=e['evidence'],number=e['number'],sequence=e['sequence']-1,
                                           description=e['description']) for e in r['entries']])
    except (KeyError,TypeError):
        return False
