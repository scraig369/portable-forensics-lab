"""Internal operational events. Persist in the originating transaction only."""
from sqlalchemy import and_, func, or_, select
from app.models import Audit, Case, Evidence, InboxNotice, Publication, User, now, uid
from app.workflow import current_status

QA='Awaiting QA'

def visible(user):
    where=InboxNotice.recipient_id==user.id
    if user.role!='manager':
        where=where & (InboxNotice.title!=QA)
    # A malformed cross-case reference must not disclose a sibling record
    # through the list, badge count or mark-read endpoint.
    for model,key in ((Evidence,InboxNotice.evidence_id),(Publication,InboxNotice.report_id)):
        linked = select(model.id).where(model.id==key,model.case_id==InboxNotice.case_id)
        where = where & (key.is_(None) | linked.correlate(InboxNotice).exists())
    return where

def notify(db,actor,recipient,cid,title,*,item=None,report=None,reason=None,handoff=None):
    db.add(InboxNotice(recipient_id=recipient,actor_id=actor.id,case_id=cid,
                       evidence_id=item,report_id=report,title=title,reason=reason,handoff=handoff))

ASSIGNED = {False:'Case assigned to you', True:'Evidence assigned to you'}
TRANSFERRED = {False:'Case transferred from you', True:'Evidence transferred from you'}
NOTIFIED = 'assignment_notified'


def assignment(db,actor,cid,previous,recipient,reason,item=None,handoff=None):
    if previous==recipient:
        return
    # All callers either create the case/item or hold its lock until commit.
    # Count existing assignment notices including older unbound ones. The
    # generation distinguishes A-B-A even when every timestamp is identical.
    evidence = item is not None
    assigned = ASSIGNED[evidence]
    count = db.scalar(select(func.count()).select_from(InboxNotice).filter_by(
        case_id=cid,evidence_id=item,title=assigned,report_id=None))
    incoming, outgoing = uid(), uid() if previous else None
    stamp = now()
    fields = dict(actor_id=actor.id,case_id=cid,evidence_id=item,created=stamp,reason=reason)
    db.add(InboxNotice(id=incoming,recipient_id=recipient,title=assigned,handoff=handoff,**fields))
    if previous:
        db.add(InboxNotice(id=outgoing,recipient_id=previous,title=TRANSFERRED[evidence],**fields))
    # Keep message text and handoff notes solely in their original records.
    db.add(Audit(actor_id=actor.id,at=stamp,action=NOTIFIED,
                 object_type='evidence_notice' if evidence else 'case_notice',object_id=item or cid,
                 detail=dict(generation=count+1,assigned=incoming,transferred=outgoing)))


def _bindings(db,targets):
    # One bounded set of subjects per page. Never decide by timestamp or UUID order.
    case_ids = [cid for cid,item in targets if item is None]
    item_ids = [item for cid,item in targets if item is not None]
    query = select(Audit).where(Audit.action==NOTIFIED,or_(
        and_(Audit.object_type=='case_notice',Audit.object_id.in_(case_ids)),
        and_(Audit.object_type=='evidence_notice',Audit.object_id.in_(item_ids))))
    histories = {}
    for event in db.scalars(query):
        histories.setdefault((event.object_type,event.object_id),[]).append(event)
    bindings = {}
    for key,events in histories.items():
        generations, ids = set(), set()
        for event in events:
            d = event.detail
            if (not isinstance(d,dict) or set(d)!={'generation','assigned','transferred'}
                    or type(d['generation']) is not int or d['generation']<1
                    or d['generation'] in generations
                    or not isinstance(d['assigned'],str) or not d['assigned']
                    or d['assigned'] in ids or d['transferred']==d['assigned']
                    or d['transferred'] is not None and (
                        not isinstance(d['transferred'],str) or not d['transferred']
                        or d['transferred'] in ids)):
                break
            generations.add(d['generation'])
            ids.update((d['assigned'],d['transferred']))
        else:
            latest = max(generations)
            if latest-min(generations)+1 == len(generations):
                for event in events:
                    d = event.detail
                    bindings[key,d['assigned']] = (event.actor_id,event.at,d['generation'],latest)
    return bindings


def assignment_states(db,user,rows):
    """Annotate this recipient's displayed notices using current ownership and all pages."""
    notices = [n for n,*_ in rows if n.recipient_id==user.id and n.report_id is None
               and n.title in (ASSIGNED[n.evidence_id is not None],TRANSFERRED[n.evidence_id is not None])]
    if not notices:
        return {}
    targets = {(n.case_id,n.evidence_id) for n in notices}
    bindings = _bindings(db,targets)
    # Count just the incoming notices for these cases/items. No other recipients'
    # messages, handoff text or identities are returned to the template.
    N = InboxNotice
    fields = (N.case_id,N.evidence_id,Case.primary_examiner_id,Case.status,
              Evidence.examiner_id,Evidence.status)
    stmt = (select(*fields,func.count(N.id)).join_from(N,Case,Case.id==N.case_id)
            .outerjoin(Evidence,and_(N.evidence_id==Evidence.id,Evidence.case_id==N.case_id))
            .where(N.report_id.is_(None),or_(
                and_(N.title==ASSIGNED[False],N.evidence_id.is_(None),
                     N.case_id.in_([cid for cid,item in targets if item is None])),
                and_(N.title==ASSIGNED[True],N.evidence_id.in_([item for _,item in targets if item]))))
            .group_by(*fields))
    owners = {}
    for cid,item,primary,case_status,examiner,status,count in db.execute(stmt):
        owners[cid,item] = (examiner if item else primary,case_status,status,count)

    states = {}
    for n in notices:
        item = n.evidence_id
        target = ('evidence_notice',item) if item else ('case_notice',n.case_id)
        owner,case_status,status,count = owners.get((n.case_id,item),(None,None,None,0))
        binding = bindings.get((target,n.id))
        if not owner:
            state = 'unknown','Check the assignment record'
        elif n.title==TRANSFERRED[item is not None]:
            state = ('earlier','Earlier transfer · Assigned to you again' if owner==user.id
                     else 'Transfer history · No longer assigned to you')
        elif owner!=user.id:
            state = 'earlier','Earlier assignment · No longer assigned to you'
        elif (not binding or binding[:2]!=(n.actor_id,n.created) or binding[3]!=count):
            state = 'unknown','Unverified notice · Assigned to you now. Check the latest handoff.'
        elif binding[2]!=count:
            state = 'earlier','Earlier assignment · Newer handoff on record'
        elif case_status in ('Closed','Cancelled') or status and current_status(status) in ('Completed','cancelled'):
            state = 'earlier','Last recorded assignment · Workflow ended'
        elif case_status in ('On Hold','Awaiting Pickup'):
            state = 'current','Current assignment · Case ' + case_status.lower()
        else:
            state = 'current','Current assignment'
        states[n.id] = state
    return states


def registered(db,actor,case,evidence):
    assignment(db,actor,case.id,None,evidence.examiner_id,None,evidence.id)
    if evidence.examiner_id!=case.primary_examiner_id:
        notify(db,actor,case.primary_examiner_id,case.id,'Evidence added to your case',item=evidence.id)

def review_event(db,actor,report,action):
    if action=='freeze' and report.status==QA:
        for uid in db.scalars(select(User.id).filter_by(role='manager',active=True).where(User.id!=report.author_id)):
            notify(db,actor,uid,report.case_id,QA,report=report.id)
    elif action=='retire' and actor.id!=report.author_id:
        notify(db,actor,report.author_id,report.case_id,'Report draft retired',report=report.id)
    elif action in ('approve','correct'):
        notify(db,actor,report.author_id,report.case_id,
               'QA approved' if action=='approve' else 'QA corrections required',report=report.id)
