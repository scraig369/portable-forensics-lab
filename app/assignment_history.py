"""Check recorded assignment notices in a stationary recovery copy, without writes."""
from collections import Counter, defaultdict
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import load_only

from app.models import Audit, Case, Evidence, InboxNotice, User
from app.notices import ASSIGNED, TRANSFERRED, NOTIFIED

_TITLES = (*ASSIGNED.values(), *TRANSFERRED.values())
_ORIGINS = {
    'case_created': ('case', 'primary_examiner_id', True),
    'case_updated': ('case', 'primary_examiner_id', False),
    'evidence_registered': ('evidence', 'examiner_id', True),
    'evidence_updated': ('evidence', 'examiner_id', False),
    'whiteboard_updated': ('evidence', 'examiner_id', False),
    'whiteboard_reassigned': ('evidence', 'examiner_id', False),
}


def _require(ok):
    # Never emit the subject, names, message text or user-provided values.
    if not ok:
        raise RuntimeError('Assignment history is inconsistent')


def _identifier(value):
    return isinstance(value,str) and bool(value.strip())


def _utc(value):
    _require(isinstance(value,datetime))
    # SQLite reloads UTC timestamps as naive. PostgreSQL returns aware ones.
    return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None
            else value.astimezone(timezone.utc))


def _subjects(db):
    cases={c.id:c.primary_examiner_id for c in db.scalars(
        select(Case).options(load_only(Case.id,Case.primary_examiner_id)))}
    owners={('case',cid):(cid,owner) for cid,owner in cases.items()}
    for item in db.scalars(select(Evidence).options(load_only(
            Evidence.id,Evidence.case_id,Evidence.examiner_id))):
        if item.case_id in cases:
            owners['evidence',item.id]=(item.case_id,item.examiner_id)
    return owners


def _receipts(db, notices):
    receipts={}
    for event in db.scalars(select(Audit).where(Audit.action=='notice_read')):
        if event.object_id not in notices:
            continue
        row=notices[event.object_id]
        _require(event.action=='notice_read' and event.object_type=='notice'
                 and row.id not in receipts and event.actor_id==row.recipient_id
                 and row.read_at is not None and _utc(event.at)>=_utc(row.read_at))
        receipts[row.id]=event
    return receipts


def _origin(event):
    """Represent a domain event without relying on ordering between equal clocks."""
    kind,key,initial=_ORIGINS[event.action]
    d=event.detail
    if not isinstance(d,dict):
        _require(not initial and event.action!='whiteboard_reassigned')
        return None
    if initial:
        previous,recipient=None,d.get(key)
    else:
        changes=d.get('changes')
        if not isinstance(changes,dict) or key not in changes:
            _require(event.action!='whiteboard_reassigned')
            return None  # unrelated edit of the case or evidence
        change=changes[key]
        _require(isinstance(change,dict))
        previous,recipient=change.get('previous'),change.get('new')
    cid=d.get('case_id') if kind=='evidence' else event.object_id
    return (cid,event.actor_id,previous,recipient,d.get('reason'),d.get('handoff'))


def _match_origins(db, required):
    # Domain events predate assignment bindings and have no common event ID.
    # Match each available combination only once, including the former owner.
    found=defaultdict(Counter)
    for event in db.scalars(select(Audit).where(Audit.action.in_(_ORIGINS))):
        if event.action not in _ORIGINS:
            continue
        kind,_,initial=_ORIGINS[event.action]
        key=((kind,event.object_id),initial)
        if key not in required:
            continue
        origin=_origin(event)
        if origin is not None:
            _require(event.object_type==kind)
            found[key][origin]+=1
    limited=0
    for key,wanted in required.items():
        available=found[key]
        # No evidence of an origin is different from a conflicting origin.
        # Direct fixture calls may have no domain history. Older unrelated
        # assignments may also lack binding metadata. Never backfill either.
        unmatched=sum((wanted-available).values())
        _require(unmatched<=max(0,sum(wanted.values())-sum(available.values())))
        limited+=unmatched
    return limited


def _validate(db):
    users=set(db.scalars(select(User.id)))
    owners=_subjects(db)
    notices={}
    incoming=Counter()
    for row in db.scalars(select(InboxNotice).where(InboxNotice.title.in_(_TITLES))):
        item=row.evidence_id is not None
        subject=('evidence',row.evidence_id) if item else ('case',row.case_id)
        _require(subject in owners and owners[subject][0]==row.case_id
                 and row.actor_id in users and row.recipient_id in users and row.report_id is None
                 and row.title in (ASSIGNED[item],TRANSFERRED[item])
                 and _identifier(row.id) and row.id not in notices)
        created=_utc(row.created)
        if row.read_at is not None:
            _require(_utc(row.read_at)>=created)
        notices[row.id]=row
        if row.title==ASSIGNED[item]:
            incoming[subject]+=1
    receipts=_receipts(db,notices)
    used=set()
    history=defaultdict(dict)
    required=defaultdict(Counter)
    transfers=0
    for event in db.scalars(select(Audit).where(Audit.action==NOTIFIED)):
        d=event.detail
        _require(event.action==NOTIFIED and event.object_type in ('case_notice','evidence_notice')
                 and isinstance(d,dict) and d.keys()=={'generation','assigned','transferred'})
        is_item=event.object_type=='evidence_notice'
        subject=('evidence' if is_item else 'case',event.object_id)
        generation=d['generation']
        _require(subject in owners and type(generation) is int
                 and 1<=generation<=incoming[subject] and generation not in history[subject])
        cid,_=owners[subject]
        item_id=event.object_id if is_item else None

        def linked(ident,title):
            _require(_identifier(ident) and ident in notices and ident not in used)
            row=notices[ident]
            _require(row.case_id==cid and row.evidence_id==item_id and row.title==title
                     and row.actor_id==event.actor_id and _utc(row.created)==_utc(event.at)
                     and (row.read_at is None or ident in receipts))
            used.add(ident)
            return row

        new=linked(d['assigned'],ASSIGNED[is_item])
        previous=None
        if d['transferred'] is None:
            _require(generation==1 and new.reason is None and new.handoff is None)
        else:
            outgoing=linked(d['transferred'],TRANSFERRED[is_item])
            previous=outgoing.recipient_id
            _require(previous!=new.recipient_id and outgoing.handoff is None
                     and isinstance(new.reason,str) and new.reason.strip() and len(new.reason)<=1000
                     and new.reason==outgoing.reason and (new.handoff is None or (
                         is_item and isinstance(new.handoff,str) and new.handoff.strip()
                         and len(new.handoff)<=2000)))
            transfers+=1
        history[subject][generation]=(previous,new.recipient_id)
        required[subject,previous is None][
            cid,event.actor_id,previous,new.recipient_id,new.reason,new.handoff]+=1

    for subject,steps in history.items():
        # The earliest unbound notices are counted, never ordered by UUID or
        # assumed to be the most recent source of assignment.
        expected=incoming[subject]
        owner=owners[subject][1]
        for generation in sorted(steps,reverse=True):
            previous,recipient=steps[generation]
            _require(generation==expected and recipient==owner)
            expected-=1
            owner=previous
    for ident in notices.keys()-used:
        row=notices[ident]
        subject=('evidence',row.evidence_id) if row.evidence_id else ('case',row.case_id)
        # If every incoming assignment was bound, there is no historical
        # assignment that can account for an extra outgoing notice.
        if subject in history:
            _require(incoming[subject]>len(history[subject]))
    limited=_match_origins(db,required)
    return dict(bound_events=sum(len(steps) for steps in history.values()),
                subjects=len(history),transfers=transfers,legacy_notices=len(notices)-len(used),
                read_receipts=len(receipts),limited_domain_events=limited)


def validate(db):
    """Validate against the caller's read-only transaction, with no automatic flush."""
    try:
        with db.no_autoflush:
            return _validate(db)
    except (ValueError,TypeError,OverflowError,AttributeError):
        raise RuntimeError('Assignment history is inconsistent') from None
