"""Manager corrections to case-type grant defaults, using schema 17 audit history."""
from collections import defaultdict
from hashlib import sha256
import hmac
import json
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException, Request
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from app.main import app, auth, DB, redirect, render
from app.models import Audit, Case, Evidence, GrantCaseType, GrantCategory, Lookup, User, now
from app.statistics_backlog import utc


ACTION = 'evidence_grants_changed'
OBJECT = 'evidence_grants'
ERROR = 'Evidence grant history is inconsistent'
_KEYS = {'revision', 'case_id', 'case_type_id', 'active', 'defaults', 'previous',
         'selection', 'reason', 'previous_digest', 'digest'}


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _event_id(eid, revision):
    # The audit primary key also makes concurrent writes to one revision conflict.
    return str(uuid5(NAMESPACE_URL, f'portable/evidence-grants/{eid}/{revision}'))


def _digest(event):
    data = {k:v for k,v in event.detail.items() if k != 'digest'}
    return _hash([event.id, event.action, event.object_type, event.object_id,
                  event.actor_id, utc(event.at).isoformat(), data])


def _check(condition):
    if not condition:
        raise ValueError(ERROR)


def _reason(value):
    return (isinstance(value, str) and bool(value) and value == value.strip()
            and len(value) <= 1000 and '\x00' not in value)


def _ids(value, available):
    return (isinstance(value, list) and value == sorted(set(value))
            and set(value).issubset(available))


def _read(db, eid=None):
    histories = defaultdict(list)
    stmt = select(Audit).where(or_(Audit.action == ACTION, Audit.object_type == OBJECT))
    if eid is not None:
        stmt = stmt.where(Audit.object_id == eid)
    for event in db.scalars(stmt):
        _check(event.action == ACTION and event.object_type == OBJECT and event.object_id
               and isinstance(event.detail, dict) and set(event.detail) == _KEYS)
        histories[event.object_id].append(event)
    if not histories:
        return {}
    grants = set(db.scalars(select(GrantCategory.id)))
    types = set(db.scalars(select(Lookup.id).filter_by(domain='Case types')))
    users = set(db.scalars(select(User.id)))
    parents = select(Evidence.id, Case.id).join(Case, Evidence.case_id == Case.id)
    if eid is not None:
        parents = parents.where(Evidence.id == eid)
    cases = dict(db.execute(parents).all())
    for key, events in histories.items():
        events.sort(key=lambda item:item.detail['revision'])
        prior = previous_digest = last_at = None
        for revision, event in enumerate(events, 1):
            data = event.detail
            _check(type(data['revision']) is int and data['revision'] == revision
                   and event.id == _event_id(key, revision) and event.actor_id in users
                   and data['case_id'] == cases[key] and data['case_type_id'] in types
                   and _reason(data['reason']) and data['previous'] == prior
                   and data['previous_digest'] == previous_digest)
            # Old settings can be inactive, and even the case type may have
            # changed. Check references and the saved context, not today's map.
            _check(_ids(data['active'], grants) and _ids(data['defaults'], data['active']))
            selection = data['selection']
            _check(selection != prior and (selection is None or _ids(selection, data['active'])))
            at = utc(event.at)
            _check((last_at is None or at >= last_at) and data['digest'] == _digest(event))
            prior, previous_digest, last_at = selection, data['digest'], at
    return dict(histories)


def _history(db, eid=None):
    with db.no_autoflush:
        try:
            return _read(db, eid)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            raise ValueError(ERROR) from None


def _explicit(histories):
    return {key:set(events[-1].detail['selection']) for key, events in histories.items()
            if events[-1].detail['selection'] is not None}


def overrides(db):
    """Current explicit sets, including empty sets and now-inactive categories."""
    return _explicit(_history(db))


def validate_grants(db):
    """Aggregate-only recovery result. Raises ValueError on inconsistent history."""
    histories = _history(db)
    chosen = _explicit(histories)
    return dict(changes=sum(map(len, histories.values())), overrides=len(chosen),
                excluded=sum(not ids for ids in chosen.values()))


def _context(db, eid, lock=False):
    cid = db.scalar(select(Evidence.case_id).filter_by(id=eid))
    if not cid:
        raise HTTPException(404, 'Registered evidence not found.')
    case = db.get(Case, cid, with_for_update=lock)
    item = db.get(Evidence, eid, with_for_update=lock, populate_existing=True)
    if not case or not item or item.case_id != cid:
        raise HTTPException(409, 'Reopen the evidence record.')
    case_type = db.get(Lookup, case.case_type_id)
    if not case_type or case_type.domain != 'Case types':
        raise HTTPException(409, 'Review the case type before changing grant categories.')
    # The administration routes lock the category before changing a mapping.
    stmt = select(GrantCategory).order_by(GrantCategory.id)
    if lock:
        stmt = stmt.with_for_update()
    categories = list(db.scalars(stmt))
    active = {g.id for g in categories if g.active}
    linked = db.scalars(select(GrantCaseType.category_id).filter_by(case_type_id=case_type.id))
    defaults = sorted(active.intersection(linked))
    try:
        history = _history(db, eid).get(eid, [])
    except ValueError:
        raise HTTPException(409, 'Review grant history before continuing.') from None
    latest = history[-1].detail if history else {}
    # Bind the form to the item, context and exact event, including a reset to
    # defaults. A page held open across an A → B → A correction stays stale.
    revision = _hash([cid, eid, item.item_number, case_type.id, case_type.label, defaults,
                      [(g.id, g.name, g.active) for g in categories], latest.get('digest')])
    return dict(c=case, e=item, case_type=case_type, revision=revision, defaults=defaults,
                categories=categories, selected=latest.get('selection'), history=history)


@app.get('/evidence/{eid}/grants')
def grant_page(request: Request, eid: str):
    with DB() as db:
        user, session = auth(db, request, manager=True)
        ctx = _context(db, eid)
        ctx['categories'].sort(key=lambda g:g.name.casefold())
        names = {g.id:g.name for g in ctx['categories']}
        actors = {u.id:u.username for u in db.execute(select(User.id, User.username))}
        types = dict(db.execute(select(Lookup.id, Lookup.label).filter_by(domain='Case types')).all())
        return render('evidence_grants.html', u=user, s=session, active='Cases', names=names,
                      actors=actors, types=types, **ctx)


@app.post('/evidence/{eid}/grants')
async def grant_save(request: Request, eid: str):
    with DB() as db:
        user, session = auth(db, request, manager=True)
        f = await request.form(max_files=0)
        if len(f.getlist('csrf')) != 1 or not hmac.compare_digest(f['csrf'].encode(), session.csrf.encode()):
            raise HTTPException(403, 'Invalid request token')
        if (set(f) - {'csrf','revision','mode','category_id','reason'} or
                any(len(f.getlist(k)) != 1 for k in ('revision','mode','reason'))):
            raise HTTPException(400, 'Submit a single classification decision.')
        reason = f['reason'].strip()
        if not _reason(reason):
            raise HTTPException(400, 'Enter a reason of up to 1,000 characters.')
        ids = f.getlist('category_id')
        if (f['mode'] not in ('override','default') or len(set(ids)) != len(ids)
                or (f['mode'] == 'default' and ids)):
            raise HTTPException(400, 'Choose a valid classification mode and categories.')
        ctx = _context(db, eid, lock=True)
        if f['revision'] != ctx['revision']:
            raise HTTPException(409, 'This form is stale. Reopen grant classification and review the current settings.')
        active = sorted(g.id for g in ctx['categories'] if g.active)
        if not _ids(sorted(ids), active):
            raise HTTPException(400, 'Choose active grant categories only.')
        selection = sorted(ids) if f['mode'] == 'override' else None
        if selection == ctx['selected']:
            raise HTTPException(409, 'The item already uses this classification.')
        history = ctx['history']
        revision = len(history) + 1
        data = dict(revision=revision, case_id=ctx['c'].id, case_type_id=ctx['case_type'].id,
                    defaults=ctx['defaults'], active=active, previous=ctx['selected'],
                    selection=selection, reason=reason,
                    previous_digest=history[-1].detail['digest'] if history else None)
        event = Audit(id=_event_id(eid, revision), actor_id=user.id, at=now(), action=ACTION,
                      object_type=OBJECT, object_id=eid, detail=data)
        if history and utc(event.at) < utc(history[-1].at):
            raise HTTPException(409, 'Review the system clock before recording another correction.')
        data['digest'] = _digest(event)
        db.add(event)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, 'Reopen grant classification and review the current settings.') from None
        return redirect(f'/evidence/{eid}/grants')
