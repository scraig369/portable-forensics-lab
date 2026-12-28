"""Check component provenance and source links on a stationary recovery copy."""
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import load_only

from app.models import Acquisition, Audit, Case, Component, Evidence, EvidenceIntake, Examination, Lookup, User


_ERROR = 'Component recovery history is inconsistent'
_USAGE = {'acquisition_recorded': 'acquisition', 'examination_started': 'examination'}


def _require(ok):
    if not ok:
        raise RuntimeError(_ERROR)


def _identifier(value):
    return isinstance(value, str) and bool(value.strip())


def _utc(value):
    _require(isinstance(value, datetime))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _registration(event, row, case_id, components):
    detail = event.detail
    _require(event.action == 'component_registered' and event.object_type == 'component'
             and isinstance(detail, dict) and row.examined is None
             and str(UUID(row.id, version=4)) == row.id)
    # The interface is recorded only in the creation event in schema 17.
    # Reuse the original input rules as well as checking against the row.
    expected = components.component_detail(case_id, row, detail['interface'])
    _require(detail == expected)
    fields = {name: detail[name] if detail[name] is not None else ''
              for name in ('sub_id', 'kind', 'designation', 'capacity', 'unit', 'interface')}
    parsed = components.parse_fields(fields)
    _require(parsed['interface'] == detail['interface'] and
             all(parsed[key] == getattr(row, key)
                 for key in ('sub_id', 'kind', 'designation', 'capacity', 'unit')))


def _uses(db, evidence, rows, users):
    # The original device acquisition may have no component. A component-specific
    # acquisition, on the other hand, must pass its identity to the examination.
    attempts = {}
    linked = {}
    for model in (Acquisition, Examination):
        fields = (model.id, model.component_id, model.evidence_id, model.examiner_id, model.recorder_id)
        if model is Acquisition:
            fields += (model.result, model.completed)
        else:
            fields += (model.acquisition_id, model.started)
        for use in db.scalars(select(model).options(load_only(*fields))):
            _require(use.evidence_id in evidence)
            if model is Acquisition:
                _require(use.id not in attempts)
                attempts[use.id] = use
            elif use.acquisition_id is not None:
                attempt = attempts[use.acquisition_id]
                _require(attempt.evidence_id == use.evidence_id and
                         (attempt.component_id is None or attempt.component_id == use.component_id))
                if use.component_id is not None:
                    _require(attempt.result in ('Successful', 'Partial') and
                             _utc(attempt.completed) <= _utc(use.started))
            if use.component_id is not None:
                key = ('acquisition' if model is Acquisition else 'examination', use.id)
                _require(_identifier(use.id) and key not in linked and
                         rows[use.component_id].evidence_id == use.evidence_id and
                         use.examiner_id in users and use.recorder_id in users)
                linked[key] = use
    return linked


def _validate(db, components):
    users = {key for key in db.scalars(select(User.id)) if _identifier(key)}
    cases = {key for key in db.scalars(select(Case.id)) if _identifier(key)}
    # Registration permits older parents without an intake form. A recorded
    # digital-only classification or standalone media cannot host a new part.
    allowed = {typ.id for typ in db.scalars(select(Lookup).options(
        load_only(Lookup.id, Lookup.domain, Lookup.label)).where(Lookup.domain=='Evidence types'))
        if typ.domain=='Evidence types' and _identifier(typ.label)
        and typ.label not in components.DIGITAL and typ.label not in components.STANDALONE}
    digital = {intake.evidence_id for intake in db.scalars(select(EvidenceIntake).options(
        load_only(EvidenceIntake.evidence_id, EvidenceIntake.physical))) if intake.physical is not True}
    evidence = {}
    eligible = set()
    for item in db.scalars(select(Evidence).options(load_only(Evidence.id,Evidence.case_id,Evidence.type_id))):
        if _identifier(item.id) and item.case_id in cases:
            evidence[item.id] = item.case_id
            if item.type_id in allowed and item.id not in digital:
                eligible.add(item.id)
    rows = {}
    keys = set()
    for row in db.scalars(select(Component)):
        normalized = components.sub_id_key(row.sub_id)
        key = (row.evidence_id, normalized)
        _require(_identifier(row.id) and row.id not in rows and row.evidence_id in evidence
                 and normalized and key not in keys and _identifier(row.kind))
        rows[row.id] = row
        keys.add(key)

    linked = _uses(db,evidence,rows,users)
    registered = {}
    starts = {}
    query = select(Audit).where(or_(Audit.object_type=='component',
                                   Audit.action.startswith('component_',autoescape=True),
                                   Audit.action.in_(tuple(_USAGE))))
    for event in db.scalars(query):
        if event.action not in _USAGE:
            row = rows[event.object_id]
            _require(event.actor_id in users and row.id not in registered and row.evidence_id in eligible)
            _registration(event,row,evidence[row.evidence_id],components)
            registered[row.id] = _utc(event.at)
            continue

        kind = _USAGE[event.action]
        key = (kind,event.object_id)
        detail = event.detail
        if key not in linked:
            # A saved component reference must not silently disappear if its
            # corresponding use is missing or subsequently points at the parent.
            _require(event.object_type != 'component' and
                     not (isinstance(detail,dict) and detail.get('component_id') is not None))
            continue
        use = linked[key]
        _require(key not in starts and event.object_type == kind and event.actor_id == use.recorder_id
                 and isinstance(detail,dict) and detail['examiner_id'] == use.examiner_id
                 and detail['case_id'] == evidence[use.evidence_id] and detail['evidence_id'] == use.evidence_id)
        bound = 'component_id' in detail
        if bound:
            _require(detail['component_id'] == use.component_id)
        if kind == 'examination' and (bound or 'acquisition_id' in detail):
            _require(bound and detail['acquisition_id'] == use.acquisition_id)
        starts[key] = (_utc(event.at), bound)

    for key,use in linked.items():
        if use.component_id in registered:
            at,bound = starts[key]
            _require(bound and registered[use.component_id] <= at)
    return dict(total=len(rows), registered=len(registered), legacy_unbound=len(rows)-len(registered),
                linked_acquisitions=sum(kind=='acquisition' for kind,_ in linked),
                linked_examinations=sum(kind=='examination' for kind,_ in linked))


def validate_components(db):
    """Return counts only. Never mutate rows or supply missing historical events."""
    from app import components
    with db.no_autoflush:
        try:
            return _validate(db, components)
        except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError, HTTPException):
            raise RuntimeError(_ERROR) from None
