"""Append-only registration of physical components on submitted evidence."""
from decimal import Decimal
import hmac
import re
import unicodedata
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.main import app, DB, auth, audit, render, redirect
from app.models import Audit, Case, Component, Evidence, EvidenceIntake, Lookup, uid
from app.intake import DIGITAL

DRIVES = ('HDD', 'SSD', 'Other drive')
KINDS = (*DRIVES, 'Physical SIM', 'Memory card')
DESIGNATIONS = ('OS Drive', 'Supplemental Drive', 'Other')
INTERFACES = ('SATA', 'NVMe', 'SAS', 'IDE', 'USB', 'Other')
FIELDS = {'sub_id', 'kind', 'designation', 'interface', 'capacity', 'unit'}
STANDALONE = {'Hard Disk Drive (HDD)', 'Solid State Drive (SSD)', 'USB Flash Drive',
              'Memory Card', 'SIM Card'}


def sub_id_key(text):
    """Compare without case, compatibility forms or spacing, preserving display text."""
    return ''.join(unicodedata.normalize('NFKC', text).casefold().split())


def parse_fields(fields):
    sub_id = ' '.join(fields.get('sub_id', '').split())
    if (not sub_id or len(sub_id) > 100 or not sub_id_key(sub_id)
            or any(unicodedata.category(c).startswith('C') for c in sub_id)):
        raise HTTPException(400, 'Enter a visible component sub-ID of up to 100 characters.')
    kind = fields.get('kind')
    if kind not in KINDS:
        raise HTTPException(400, 'Choose a physical component type.')
    designation = fields.get('designation') or None
    interface = fields.get('interface') or None
    if designation and (kind not in DRIVES or designation not in DESIGNATIONS):
        raise HTTPException(400, 'Choose a drive designation only for a drive.')
    if interface and (kind not in DRIVES or interface not in INTERFACES):
        raise HTTPException(400, 'Choose an interface only for a drive.')
    raw = fields.get('capacity', '').strip()
    unit = fields.get('unit') or None
    capacity = None
    if raw or unit:
        if kind == 'Physical SIM':
            raise HTTPException(400, 'Leave capacity and unit blank for physical SIMs.')
        if (unit not in ('GB', 'TB') or not re.fullmatch(r'[0-9]{1,15}(?:\.[0-9]{1,3})?', raw)
                or Decimal(raw) <= 0):
            raise HTTPException(400, 'Enter a positive capacity with up to three decimal places and select GB or TB.')
        capacity = Decimal(raw)
    return dict(sub_id=sub_id, kind=kind, designation=designation, interface=interface,
                capacity=capacity, unit=unit)


def component_detail(case_id, row, interface=None):
    return dict(case_id=case_id, evidence_id=row.evidence_id, sub_id=row.sub_id, kind=row.kind,
                designation=row.designation, interface=interface, unit=row.unit,
                capacity=format(row.capacity, '.3f') if row.capacity is not None else None)


def _parent(db, eid, lock=False):
    # Same lock order as acquisition and examination. Re-read evidence after
    # waiting for the case lock, before checking any child identifier.
    cid = db.scalar(select(Evidence.case_id).filter_by(id=eid))
    if not cid:
        raise HTTPException(404, 'Registered evidence not found.')
    case = db.get(Case, cid, with_for_update=lock)
    evidence = db.get(Evidence, eid, with_for_update=lock, populate_existing=True)
    if not case or not evidence or evidence.case_id != case.id:
        raise HTTPException(409, 'Reopen the registered evidence record.')
    intake = db.get(EvidenceIntake, eid)
    typ = db.get(Lookup, evidence.type_id)
    reason = ''
    if case.status not in ('Active', 'On Hold', 'Awaiting Pickup'):
        reason = 'This case is closed for component registration.'
    elif not typ or typ.domain != 'Evidence types' or not typ.label.strip():
        reason = 'Review the evidence type before registering components.'
    elif typ.label in DIGITAL or (intake and not intake.physical):
        reason = 'Digital-only evidence cannot contain physical components.'
    elif typ.label in STANDALONE:
        reason = 'This item is already registered as separately submitted media.'
    return case, evidence, reason


def _page(db, user, session, case, evidence, reason, values=None, error=None):
    rows = db.scalars(select(Component).filter_by(evidence_id=evidence.id)
                      .order_by(Component.sub_id)).all()
    # Only display approved interface labels from events scoped to this item.
    interfaces = {}
    events = db.scalars(select(Audit).join(Component, Audit.object_id == Component.id)
                        .where(Audit.action == 'component_registered', Audit.object_type == 'component',
                               Component.evidence_id == evidence.id))
    for event in events:
        detail = event.detail
        if (isinstance(detail, dict) and detail.get('case_id') == case.id
                and detail.get('evidence_id') == evidence.id and detail.get('interface') in INTERFACES):
            interfaces[event.object_id] = detail['interface']
    response = render('components.html', u=user, s=session, active='Cases', c=case, e=evidence,
                      rows=rows, interfaces=interfaces, reason=reason, kinds=KINDS,
                      designations=DESIGNATIONS, interface_choices=INTERFACES, operation_id=uid(),
                      values=values or {}, message=error.detail if error else '')
    if error:
        response.status_code = error.status_code
    return response


def _register(db, user, case, evidence, fields):
    raw = fields.get('operation_id', '')
    try:
        if str(UUID(raw, version=4)) != raw:
            raise ValueError
    except ValueError:
        raise HTTPException(400, 'Reopen the component form and try again.') from None
    values = parse_fields(fields)
    interface = values.pop('interface')
    row = Component(id=raw, evidence_id=evidence.id, **values)
    detail = component_detail(case.id, row, interface)
    prior = db.get(Component, raw)
    events = db.scalars(select(Audit).filter_by(action='component_registered',
                        object_type='component', object_id=raw)).all()
    if prior or events:
        if (not prior or len(events) != 1 or events[0].actor_id != user.id or events[0].detail != detail
                or component_detail(case.id, prior, interface) != detail):
            raise HTTPException(409, 'This form was already used. Review registered components.')
        return raw
    key = sub_id_key(row.sub_id)
    if any(sub_id_key(value) == key for value in db.scalars(
            select(Component.sub_id).filter_by(evidence_id=evidence.id))):
        raise HTTPException(409, 'That sub-ID is already registered on this item.')
    if any(sub_id_key(value) == key for value in db.scalars(
            select(Evidence.item_number).filter_by(case_id=case.id))):
        raise HTTPException(409, 'Choose a sub-ID distinct from submitted item numbers in this case.')
    db.add(row)
    db.flush()
    if row.capacity is not None:
        # A SQLite development copy may round large NUMERIC values. Refuse to
        # record a capacity if reading it back would disagree with the audit.
        db.refresh(row, ['capacity'])
        if row.capacity != values['capacity']:
            raise HTTPException(400, 'Capacity cannot be preserved at this precision.')
    audit(db, user, 'component_registered', 'component', row.id, detail)
    db.commit()
    return raw


@app.get('/evidence/{eid}/components')
def component_list(request: Request, eid: str):
    with DB() as db:
        user, session = auth(db, request)
        return _page(db, user, session, *_parent(db, eid))


@app.post('/evidence/{eid}/components')
async def register_component(request: Request, eid: str):
    with DB() as db:
        user, session = auth(db, request)
        fields = await request.form(max_fields=12, max_files=0)
        if (len(fields.getlist('csrf')) != 1 or
                not hmac.compare_digest(fields['csrf'].encode(), session.csrf.encode())):
            raise HTTPException(403, 'Invalid request token')
        if (set(fields) - FIELDS - {'csrf', 'operation_id'}
                or any(len(fields.getlist(k)) != 1 for k in fields)):
            raise HTTPException(400, 'Submit one value for each component field.')
        case, evidence, reason = _parent(db, eid, lock=True)
        if reason:
            raise HTTPException(409, reason)
        try:
            identifier = _register(db, user, case, evidence, fields)
        except HTTPException as error:
            db.rollback()
            return _page(db, user, session, case, evidence, reason, fields, error)
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, 'Component conflict. Reopen the current record.') from None
        return redirect(f'/evidence/{eid}/components#{identifier}')
