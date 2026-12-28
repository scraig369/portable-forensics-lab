from app.site_config import SITE
"""Record examination sessions and provide the filterable examination register."""
import csv
from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import re
import json
from io import StringIO
from urllib.parse import urlencode

from fastapi import HTTPException, Request, Response
from sqlalchemy import func, or_, select, and_, exists, true
from sqlalchemy.orm import aliased

from app.acquisitions import examiner, operation_id, parse_local, target
from app.main import app, DB, EASTERN, audit, auth, form, optional, person_name, redirect, render, required, utc
from app.models import (Acquisition, AcquisitionActivity, AcquisitionAttachment, Agency,
                        Audit, Case, Component, Evidence, EvidenceIntake, Examination,
                        Lookup, Publication, User, uid)

EXAM_IN_PROGRESS = 'examination in progress'
EXAM_COMPLETE = 'examination complete'
EXAM_SOURCES = frozenset(('Receipt (lab intake)', 'preservation', 'acquisition',
                          'acquisition failed', 'awaiting examination', EXAM_IN_PROGRESS,
                          EXAM_COMPLETE, 'unable to process'))
FINAL_OUTCOMES = ('Completed', 'Unable to complete', 'Cancelled')

LOG_FILTERS = ('year', 'agency', 'examiner', 'outcome', 'device', 'case_type',
               'case_status', 'evidence_status', 'focus', 'grouping', 'sort')
DEVICE_GROUPS = {
    'mobile': ('Mobile Phone', 'Tablet', 'Smartwatch'),
    'computer': ('Desktop Computer', 'Laptop Computer'),
    'iot': ('IoT Device', 'Vehicle Infotainment System', 'DVR / NVR'),
    'cloud': ('Cloud Data', 'Provider Records'),
}
PRESETS = {
    'current-year': ('Current calendar year', {}),
    'all-years': ('All years', {'year': 'all'}),
    'portable': ('Internal cases', {'agency': 'internal'}),
    'outside': ('Outside agency cases', {'agency': 'outside'}),
    'missing-fpr': ('Missing FPR numbers', {'fpr': 'missing'}),
    'completed': ('Completed examinations', {'outcome': 'Completed'}),
    'active': ('Active examinations', {'outcome': 'In progress'}),
    'mobile': ('Mobile device examinations', {'device': 'mobile'}),
    'computer': ('Computer examinations', {'device': 'computer'}),
    'iot': ('IoT device examinations', {'device': 'iot'}),
    'cloud': ('Cloud / provider records', {'device': 'cloud'}),
    'physical-sim': ('Physical SIM examinations', {'device': 'physical-sim'}),
    'mine': ('My examinations', {'examiner': 'mine'}),
}

FOCUS = {
    'child-exploitation': 'Child exploitation examinations',
    'trafficking': 'Human trafficking examinations',
    'unlock-success': 'Successful unlocks',
    'unlock-failed': 'Unsuccessful unlock attempts',
    'graykey': 'GrayKey unlock utilization',
    'cellebrite': 'Cellebrite unlock utilization',
    'assistance': 'External laboratory assistance',
    'advanced': 'Advanced actions performed',
    'fer-complete': 'FERs completed',
    'reader': 'Reader-only reports',
    'acquisition-only': 'Acquisition-only requests',
    'preservation-only': 'Preservation-only requests',
}
PRESETS.update({key:(label,{'focus':key}) for key,label in FOCUS.items()})
SORTS = {'oldest':'Oldest session first','receipt':'Latest receipt first',
         'incident':'Incident number','item':'Evidence number','completion':'Latest completion first'}
GROUPS = {'parents':'Group by submitted item','targets':'Component detail'}

# Approved S09-02 order plus the operational outcome retained from development 019.
# Notes may be displayed inside the authenticated application but are intentionally
# excluded from CSV so a register export cannot silently become a narrative export.
LOG_COLUMNS = (
    ('received', 'Date received'), ('case', 'Case name'),
    ('incident', 'Agency incident number'), ('evidence', 'Evidence number'),
    ('aoj', 'Agency reference number'), ('fpr', 'FPR number'),
    ('agency', 'Requesting agency'), ('case_type', 'Case type'),
    ('legal_process', 'Legal process'), ('device_type', 'Device type'),
    ('manufacturer', 'Manufacturer / brand'), ('model', 'Device model'),
    ('capacity', 'Storage capacity'), ('extraction_tool', 'Extraction tool'),
    ('extraction_type', 'Extraction type'), ('physical_sim', 'Physical SIM present'),
    ('external_media', 'External storage media'), ('exam_tool', 'Examination tool'),
    ('exam_version', 'Examination tool version'), ('tool_report', 'Tool report'),
    ('examiner_fer', 'Examiner FER'), ('additional_tools', 'Additional tools'),
    ('unlock', 'Unlock utilized'), ('external_assistance', 'External laboratory assistance'),
    ('advanced_actions', 'Advanced actions performed'),
    ('physical_drives', 'Number of physical drives'),
    ('examination_count', 'Number of examinations'), ('case_status', 'Case status'),
    ('evidence_status', 'Evidence status'), ('examiner', 'Examiner'),
    ('completion', 'Examination completion date'), ('notes', 'Notes'),
    ('outcome', 'Outcome'),
)
COLUMN_LABELS = dict(LOG_COLUMNS)
COLUMN_KEYS = tuple(COLUMN_LABELS)
CSV_EXCLUDED_COLUMNS = frozenset(('notes',))
DRIVE_KINDS = frozenset(('HDD', 'SSD', 'Other drive'))


def _column_preferences(db, user_id):
    """Return the last well-formed append-only layout decision for one user."""
    events = db.scalars(select(Audit).where(
        Audit.actor_id == user_id, Audit.object_type == 'examination_columns',
        Audit.object_id == user_id, Audit.action == 'examination_columns_saved'
    ).order_by(Audit.at.desc(), Audit.id.desc())).all()
    for event in events:
        detail = event.detail if isinstance(event.detail, dict) else {}
        order, visible = detail.get('order'), detail.get('visible')
        frozen = detail.get('frozen')
        widths = detail.get('widths', {})
        if (not isinstance(widths, dict) or any(k not in COLUMN_KEYS or type(v) is not int
                or not 96 <= v <= 480 for k,v in widths.items())):
            continue
        if (detail.get('owner_id') == user_id and isinstance(order, list)
                and all(isinstance(x, str) for x in order)
                and tuple(sorted(order)) == tuple(sorted(COLUMN_KEYS))
                and len(order) == len(set(order)) == len(COLUMN_KEYS)
                and isinstance(visible, list) and visible and all(isinstance(x,str) for x in visible)
                and len(visible) == len(set(visible)) and set(visible) <= set(COLUMN_KEYS)
                and type(frozen) is int and 0 <= frozen <= min(3, len(visible))):
            return {'order': order, 'visible': [key for key in order if key in visible],
                    'frozen': frozen, 'widths': widths, 'custom': True}
    return {'order': list(COLUMN_KEYS), 'visible': list(COLUMN_KEYS),
            'frozen': 0, 'widths': {}, 'custom': False}


def _one(query, key, default=None):
    values = query.getlist(key)
    if len(values) > 1:
        raise HTTPException(400, 'Choose each examination-log filter once.')
    return values[0] if values else default


def _saved_views(db, user_id):
    """Rebuild one user's active view list from append-only audit decisions."""
    events = db.scalars(select(Audit).where(
        Audit.actor_id == user_id, Audit.object_type == 'examination_view',
        Audit.action.in_(('examination_view_saved', 'examination_view_removed'))
    ).order_by(Audit.at, Audit.id)).all()
    views = {}
    for event in events:
        detail = event.detail if isinstance(event.detail, dict) else {}
        if detail.get('owner_id') != user_id or event.object_id != detail.get('view_id'):
            continue
        if event.action == 'examination_view_removed':
            views.pop(event.object_id, None)
        elif isinstance(detail.get('name'), str) and isinstance(detail.get('filters'), dict):
            views[event.object_id] = {'id': event.object_id, 'name': detail['name'],
                                      'filters': detail['filters']}
    return sorted(views.values(), key=lambda row: (row['name'].casefold(), row['id']))


def _validate_filters(db, values, user, *, saved=False):
    current = str(datetime.now(EASTERN).year)
    clean = {}
    year = str(values.get('year', current)).strip() or 'all'
    if year != 'all' and (not re.fullmatch(r'[1-9][0-9]{3}', year) or int(year) > 9998):
        raise HTTPException(400, 'Choose a four-digit receipt year or all years.')
    clean['year'] = year
    if values.get('agency'):
        if values['agency'] not in ('internal', 'outside'):
            raise HTTPException(400, 'Choose internal or outside agency cases.')
        clean['agency'] = values['agency']
    if values.get('examiner'):
        examiner_id = user.id if values['examiner'] == 'mine' else values['examiner']
        examiner = db.get(User, examiner_id)
        if not examiner or (not examiner.active and examiner.id != user.id):
            raise HTTPException(400, 'Choose an available examiner.')
        clean['examiner'] = values['examiner']
    if values.get('outcome'):
        if values['outcome'] not in ('In progress', *FINAL_OUTCOMES):
            raise HTTPException(400, 'Choose a valid examination outcome.')
        clean['outcome'] = values['outcome']
    if values.get('device'):
        if values['device'] not in (*DEVICE_GROUPS, 'physical-sim'):
            raise HTTPException(400, 'Choose a valid device group.')
        clean['device'] = values['device']
    if values.get('case_type'):
        row = db.get(Lookup, values['case_type'])
        if not row or row.domain != 'Case types':
            raise HTTPException(400, 'Choose an available case type.')
        clean['case_type'] = row.id
    for key, model, column in (('case_status', Case, Case.status),
                               ('evidence_status', Evidence, Evidence.status)):
        value = values.get(key)
        if value:
            exists = db.scalar(select(column).where(column == value).limit(1))
            if exists is None:
                raise HTTPException(400, 'Choose an available status.')
            clean[key] = value
    if values.get('fpr'):
        if values['fpr'] != 'missing':
            raise HTTPException(400, 'Choose a valid FPR filter.')
        clean['fpr'] = 'missing'
    for key, options in (('focus',FOCUS),('grouping',GROUPS),('sort',SORTS)):
        if values.get(key):
            if values[key] not in options:
                raise HTTPException(400, 'Choose a supported examination display or filter.')
            clean[key] = values[key]
    if saved and set(values) - set(LOG_FILTERS) - {'fpr'}:
        raise HTTPException(400, 'The saved view contains an unsupported filter.')
    return clean


def _log_request(db, request, user):
    query = request.query_params
    allowed = set(LOG_FILTERS) | {'fpr', 'preset', 'view', 'q', 'page', 'format'}
    if set(query) - allowed:
        raise HTTPException(400, 'Unknown examination-log option.')
    for key in query:
        _one(query, key)
    page_number = _one(query, 'page', '1')
    if not re.fullmatch(r'[0-9]{1,6}',page_number) or not 1 <= int(page_number) <= 100000:
        raise HTTPException(400, 'Choose a valid examination-log page.')
    output = _one(query, 'format', 'html')
    if output not in ('html', 'csv', 'print'):
        raise HTTPException(400, 'Choose an examination-log format.')
    search = _one(query, 'q', '').strip()
    if len(search) > 100:
        raise HTTPException(400, 'Search text is limited to 100 characters.')
    views = _saved_views(db, user.id)
    selected_view = None
    view_id = _one(query, 'view')
    preset = _one(query, 'preset')
    filter_keys = set(query) & (set(LOG_FILTERS) | {'fpr'})
    if view_id:
        if preset or filter_keys:
            raise HTTPException(400, 'Open a saved view without additional stored filters.')
        selected_view = next((view for view in views if view['id'] == view_id), None)
        if not selected_view:
            raise HTTPException(404, 'Saved examination view not found.')
        criteria = _validate_filters(db, selected_view['filters'], user, saved=True)
    elif preset:
        if preset not in PRESETS or filter_keys:
            raise HTTPException(400, 'Choose one available examination view.')
        criteria = _validate_filters(db, PRESETS[preset][1], user)
    else:
        criteria = _validate_filters(db, {key: _one(query, key) for key in filter_keys}, user)
    return criteria, search, int(page_number), output, views, selected_view, preset


def _focus_filter(db, key):
    """Match recorded activity without multiplying sessions in the register."""
    if key in ('child-exploitation','trafficking'):
        from app.models import GrantCaseType, GrantCategory
        from app.evidence_grants import overrides
        category = 'Child Exploitation' if key=='child-exploitation' else 'Human Trafficking'
        gid = db.scalar(select(GrantCategory.id).filter_by(name=category, active=True))
        if not gid:
            return False
        try:
            explicit = overrides(db)
        except ValueError:
            raise HTTPException(409,'Check grant classification history before filtering.') from None
        types = select(GrantCaseType.case_type_id).filter_by(category_id=gid)
        return or_(and_(Case.case_type_id.in_(types), Evidence.id.not_in(list(explicit))),
                   Evidence.id.in_([i for i,ids in explicit.items() if gid in ids]))
    services = {'reader':'Reader Report Only','acquisition-only':'Acquisition Only',
                'preservation-only':'Preservation Only'}
    if key in services:
        return EvidenceIntake.service_id.in_(select(Lookup.id).filter_by(
            domain='Requested services', label=services[key]))
    if key=='assistance':
        return exists(select(Acquisition.id).where(Acquisition.id==Examination.acquisition_id,
            Acquisition.evidence_id==Evidence.id, Acquisition.details['external_assistance'].as_boolean().is_(True)))
    if key=='fer-complete':
        # An examiner's own finalized or released FER must cover this exact item.
        pg = db.get_bind().dialect.name=='postgresql'
        members = (func.json_array_elements_text(Publication.scope) if pg else
                   func.json_each(Publication.scope)).table_valued('value')
        members=members.render_derived(name='scope_items') if pg else members.alias('scope_items')
        return exists(select(Publication.id).select_from(Publication).join(members,true()).where(
            members.c.value==Evidence.id,Publication.kind=='FER',
            Publication.status.in_(('Finalized','Released')),Publication.case_id==Case.id,
            Publication.author_id==Examination.examiner_id).correlate(Examination,Case,Evidence))
    activity=AcquisitionActivity
    recorded=activity.details['outcome'].as_string()
    filters=[activity.evidence_id==Evidence.id]
    if key=='advanced':
        filters.extend([activity.kind=='Advanced action',recorded=='Performed'])
    else:
        filters.append(activity.kind=='Unlock')
        if key in ('unlock-success','unlock-failed'):
            filters.append(recorded==('Successful' if key=='unlock-success' else 'Unsuccessful'))
        else:
            name=func.lower(func.trim(activity.details['tool'].as_string()))
            prefix={'graykey':'graykey','cellebrite':'cellebrite'}[key]
            filters.append(or_(name==prefix,name.startswith(prefix+' ')))
    return exists(select(activity.id).where(*filters))


def _log_rows(db, criteria, search, user):
    case_type = aliased(Lookup)
    evidence_type = aliased(Lookup)
    component = aliased(Component)
    stmt = (select(Examination, Evidence, Case, User, Agency, case_type.label,
                   evidence_type.label, EvidenceIntake, component.kind)
            .join(Evidence, Evidence.id == Examination.evidence_id)
            .join(Case, Case.id == Evidence.case_id)
            .join(User, User.id == Examination.examiner_id)
            .join(Agency, Agency.id == Case.agency_id)
            .join(case_type, case_type.id == Case.case_type_id)
            .join(evidence_type, evidence_type.id == Evidence.type_id)
            .outerjoin(EvidenceIntake, EvidenceIntake.evidence_id == Evidence.id)
            .outerjoin(component, component.id == Examination.component_id))
    if criteria['year'] != 'all':
        year = int(criteria['year'])
        start = datetime(year, 1, 1, tzinfo=EASTERN).astimezone(timezone.utc)
        end = datetime(year + 1, 1, 1, tzinfo=EASTERN).astimezone(timezone.utc)
        stmt = stmt.where(Evidence.received >= start, Evidence.received < end)
    if criteria.get('agency'):
        stmt = stmt.where(Agency.internal.is_(criteria['agency'] == 'internal'))
    if criteria.get('examiner'):
        stmt = stmt.where(Examination.examiner_id == (
            user.id if criteria['examiner'] == 'mine' else criteria['examiner']))
    for key, column in (('outcome', Examination.outcome), ('case_type', Case.case_type_id),
                        ('case_status', Case.status), ('evidence_status', Evidence.status)):
        if criteria.get(key):
            stmt = stmt.where(column == criteria[key])
    if criteria.get('fpr') == 'missing':
        stmt = stmt.where(or_(Case.fpr.is_(None), func.trim(Case.fpr) == ''))
    device = criteria.get('device')
    if device == 'physical-sim':
        stmt = stmt.where(component.kind == 'Physical SIM')
    elif device:
        stmt = stmt.where(evidence_type.label.in_(DEVICE_GROUPS[device]))
    if search:
        stmt = stmt.where(or_(Case.name.icontains(search, autoescape=True),
                              Case.incident_number.icontains(search, autoescape=True),
                              Evidence.item_number.icontains(search, autoescape=True),
                              Evidence.description.icontains(search, autoescape=True),
                              Case.aoj.icontains(search, autoescape=True),
                              Case.fpr.icontains(search, autoescape=True)))
    if criteria.get('focus'):
        stmt=stmt.where(_focus_filter(db,criteria['focus']))
    sort = {'oldest':Examination.started.asc(), 'receipt':Evidence.received.desc(),
            'incident':Case.incident_number.asc(), 'item':Evidence.item_number.asc(),
            'completion':Examination.completed.desc().nullslast()}.get(criteria.get('sort'))
    prefix = [Case.incident_number,Case.id,Evidence.item_number,Evidence.id] if criteria.get('grouping')=='parents' else []
    if sort is not None:prefix.append(sort)
    return stmt.order_by(*prefix,Examination.started.desc(), Examination.id.desc())


def _chunks(values, size=500):
    values = tuple(values)
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _log_entries(db, rows):
    """Enrich one page/export from recorded fields without backfilling or inference."""
    rows = list(rows)
    if not rows:
        return []
    evidence_ids = {row[1].id for row in rows}
    case_ids = {row[2].id for row in rows}
    acquisition_ids = {row[0].acquisition_id for row in rows if row[0].acquisition_id}

    acquisitions = {}
    for keys in _chunks(acquisition_ids):
        acquisitions.update((row.id, row) for row in db.scalars(
            select(Acquisition).where(Acquisition.id.in_(keys))))
    lookup_ids = {value for row in acquisitions.values() for value in (row.tool_id, row.type_id)}
    labels = {}
    for keys in _chunks(lookup_ids):
        labels.update((row.id, row.label) for row in db.scalars(
            select(Lookup).where(Lookup.id.in_(keys))))

    attachments = defaultdict(set)
    for keys in _chunks(acquisition_ids):
        for acquisition_id, category in db.execute(select(
                AcquisitionAttachment.acquisition_id, AcquisitionAttachment.category
        ).where(AcquisitionAttachment.acquisition_id.in_(keys))):
            attachments[acquisition_id].add(category)

    components = {}
    drive_counts = defaultdict(int)
    for keys in _chunks(evidence_ids):
        for evidence_id, kind, cid, sub in db.execute(select(Component.evidence_id, Component.kind, Component.id, Component.sub_id).where(
                Component.evidence_id.in_(keys))):
            components[(evidence_id,cid)] = sub
            if kind in DRIVE_KINDS:
                drive_counts[evidence_id] += 1
    examination_counts = defaultdict(int)
    for keys in _chunks(evidence_ids):
        for evidence_id, count in db.execute(select(
                Examination.evidence_id, func.count(Examination.id)
        ).where(Examination.evidence_id.in_(keys)).group_by(Examination.evidence_id)):
            examination_counts[evidence_id] = count

    unlocks = defaultdict(int)
    advanced = defaultdict(set)
    for keys in _chunks(evidence_ids):
        for evidence_id, kind, details in db.execute(select(
                AcquisitionActivity.evidence_id, AcquisitionActivity.kind,
                AcquisitionActivity.details
        ).where(AcquisitionActivity.evidence_id.in_(keys))):
            details = details if isinstance(details, dict) else {}
            if kind == 'Unlock':
                unlocks[evidence_id] += 1
            elif kind == 'Advanced action' and details.get('outcome') == 'Performed':
                technique = details.get('technique')
                if isinstance(technique, str) and technique.strip():
                    advanced[evidence_id].add(' '.join(technique.split()))

    fer_status = defaultdict(set)
    for keys in _chunks(case_ids):
        for report in db.scalars(select(Publication).where(
                Publication.case_id.in_(keys), Publication.kind == 'FER')):
            if not isinstance(report.scope, list):
                continue
            for evidence_id in report.scope:
                if evidence_id in evidence_ids:
                    fer_status[(evidence_id, report.author_id)].add(report.status)

    entries = []
    for raw in rows:
        exam, evidence, case, actual_examiner, agency, case_label, evidence_label, intake, component_kind = raw
        technical = intake.technical if intake and isinstance(intake.technical, dict) else {}
        acquisition = acquisitions.get(exam.acquisition_id)
        details = acquisition.details if acquisition and isinstance(acquisition.details, dict) else {}
        assistance = details.get('external_assistance')
        if type(assistance) is bool:
            assistance_value = 'Yes' if assistance else 'No'
        else:
            assistance_value = None
        notes = '\n'.join(value for value in (exam.notes, exam.completion_notes) if value)
        fer = sorted(fer_status[(evidence.id, exam.examiner_id)])
        report_files = sorted(attachments[exam.acquisition_id]) if exam.acquisition_id else []
        values = {
            'received': utc(evidence.received).astimezone(EASTERN).date().isoformat(),
            'case': case.name, 'incident': case.incident_number,
            'evidence': evidence.item_number, 'aoj': case.aoj, 'fpr': case.fpr,
            'agency': agency.name, 'case_type': case_label,
            'legal_process': intake.legal_process if intake else None,
            'device_type': evidence_label, 'manufacturer': technical.get('manufacturer'),
            'model': technical.get('model'),
            'capacity': (str(technical.get('capacity_gb')) + ' GB'
                         if technical.get('capacity_gb') not in (None, '') else None),
            'extraction_tool': labels.get(acquisition.tool_id) if acquisition else None,
            'extraction_type': labels.get(acquisition.type_id) if acquisition else None,
            'physical_sim': technical.get('physical_sim'),
            'external_media': technical.get('external_media'),
            'exam_tool': exam.tool, 'exam_version': exam.tool_version,
            'tool_report': '; '.join(report_files) if report_files else None,
            'examiner_fer': '; '.join(fer) if fer else None,
            'additional_tools': exam.additional_tools,
            'unlock': f'{unlocks[evidence.id]} recorded' if unlocks[evidence.id] else None,
            'external_assistance': assistance_value,
            'advanced_actions': '; '.join(sorted(advanced[evidence.id])) if advanced[evidence.id] else None,
            'physical_drives': str(drive_counts[evidence.id]),
            'examination_count': str(examination_counts[evidence.id]),
            'case_status': case.status, 'evidence_status': evidence.status,
            'examiner': person_name(actual_examiner),
            'completion': (utc(exam.completed).astimezone(EASTERN).isoformat()
                           if exam.completed else None),
            'notes': notes or None, 'outcome': exam.outcome,
        }
        entries.append({'exam': exam, 'evidence': evidence, 'case': case,
                        'component_kind': component_kind, 'component_label': components.get((evidence.id,exam.component_id)),
                        'values': values})
    return entries


def _csv(entries, columns, targets=False):
    from app.lab_admin import safe_cell
    out = StringIO()
    writer = csv.writer(out)
    writer.writerow((['Examination target'] if targets else []) + [COLUMN_LABELS[key] for key in columns])
    for row in entries:
        target = row['component_label'] or ('Unresolved component' if row['exam'].component_id else 'Submitted item')
        writer.writerow(([safe_cell(target)] if targets else []) + [safe_cell(row['values'].get(key) or '') for key in columns])
    return out.getvalue().encode('utf-8')


def set_workflow(db, user, evidence, examination, status):
    previous = evidence.status
    if previous != status:
        evidence.status = status
        audit(db, user, 'examination_workflow_updated', 'evidence', evidence.id,
              {'case_id': evidence.case_id, 'examination_id': examination.id,
               'changes': {'status': {'previous': previous, 'new': status}}})


def page(db, user, session, evidence, case, values=None, error=None, finishing=None, chosen=None):
    examinations = db.execute(select(Examination, User).join(User, User.id == Examination.examiner_id)
                              .where(Examination.evidence_id == evidence.id)
                              .order_by(Examination.started.desc())).all()
    sources = db.scalars(select(Acquisition).where(
        Acquisition.evidence_id == evidence.id, Acquisition.result.in_(('Successful', 'Partial')))
        .order_by(Acquisition.started.desc())).all()
    people = db.scalars(select(User).where(User.active.is_(True)).order_by(User.last_name, User.first_name)).all()
    components = db.scalars(select(Component).where(Component.evidence_id == evidence.id)
                            .order_by(Component.sub_id)).all()
    values = values if values is not None else {'acquisition_id': chosen, 'examiner_id': user.id}
    from app import bench_notes
    from app.models import Publication, BenchNoteFerMark
    reports = [r for r in db.scalars(select(Publication).filter_by(case_id=case.id,kind='FER'))
               if evidence.id in r.scope and (user.role=='manager' or r.author_id==user.id)]
    events = bench_notes.chronology(db, case, [evidence], evidence.id)
    response = render('examinations.html', reports=reports, events=bench_notes.group_events(events),
                      fer_marks=set(db.scalars(select(BenchNoteFerMark.note_id).join(bench_notes.BenchNote)
                                    .where(bench_notes.BenchNote.evidence_id==evidence.id))), u=user, s=session, active='Examination Log', e=evidence,
                      c=case, examinations=examinations, sources=sources, people=people, components=components,
                      source_tool_label=lambda source: db.get(Lookup, source.tool_id).label,
                      component_label=lambda component_id: db.get(Component, component_id).sub_id,
                      editable=case.status in ('Active', 'On Hold', 'Awaiting Pickup'),
                      can_start=evidence.status in EXAM_SOURCES, values=values,
                      message=error.detail if error else '', finishing=finishing, outcomes=FINAL_OUTCOMES,
                      operation_id=uid)
    if error:
        response.status_code = error.status_code
    return response


async def _selection(request, session, allow_empty=False):
    if request.headers.get('content-type','').split(';',1)[0]!='application/x-www-form-urlencoded':
        raise HTTPException(415,'A text form is required.')
    fields=await request.form(max_fields=110,max_files=0)
    token=str(fields.get('csrf',''))
    if len(fields.getlist('csrf'))!=1 or not token.isascii() or not hmac.compare_digest(token,session.csrf):
        raise HTTPException(403,'Invalid request token')
    if set(fields)-{'csrf','examination_id'}:
        raise HTTPException(400,'Unrecognized selection field.')
    ids=fields.getlist('examination_id')
    if not ids and not allow_empty:
        raise HTTPException(400,'Select at least one examination.')
    if len(ids)>100 or len(set(ids))!=len(ids) or any(not re.fullmatch(r'[A-Za-z0-9_-]{1,36}',i) for i in ids):
        raise HTTPException(400,'Choose up to 100 distinct examination sessions.')
    return ids


def _selected_rows(db,stmt,ids):
    rows=db.execute(stmt.where(Examination.id.in_(ids))).all()
    if {row[0].id for row in rows}!=set(ids):
        raise HTTPException(409,'The selection changed or no longer matches. Review the log again.')
    return rows


@app.get('/examinations')
@app.post('/examinations')
async def examination_log(request: Request):
    with DB() as db:
        user,session=auth(db,request)
        column_preferences=_column_preferences(db,user.id)
        criteria,search,page_number,output,views,selected_view,preset=_log_request(db,request,user)
        stmt=_log_rows(db,criteria,search,user)
        ids=[]
        if request.method=='POST':
            if output!='html':
                raise HTTPException(400,'Use the selection export action.')
            ids=await _selection(request,session,allow_empty=True)
            if ids:_selected_rows(db,stmt,ids)
        total=db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
        if output in ('csv','print'):
            limit=10000 if output=='csv' else 500
            if total>limit:
                raise HTTPException(400,f'Narrow the filters to at most {limit:,} sessions.')
            rows=db.execute(stmt.limit(limit+1)).all()
            if len(rows)!=total:
                raise HTTPException(409,'The register changed. Refresh and try again.')
            columns=[k for k in column_preferences['visible'] if k not in CSV_EXCLUDED_COLUMNS]
            entries=_log_entries(db,rows)
            targets=criteria.get('grouping')=='targets'
            if output=='print':
                result=render('examination_print.html',rows=entries,columns=columns,
                    labels=COLUMN_LABELS,targets=targets,year=criteria['year'],
                    generated=datetime.now(EASTERN).strftime('%Y-%m-%d %H:%M '+SITE['timezone_label']))
                content=result.body
            else:
                content=_csv(entries,columns,targets)
                result=Response(content,media_type='text/csv',headers={
                    'Content-Disposition':'attachment; filename="examination-log.csv"'})
            audit(db,user,'examination_log_exported','examination_log',detail={
                'filters':criteria,'search_used':bool(search),'matched':total,'format':output,
                'columns':columns,'notes_excluded':'notes' in column_preferences['visible'],
                'sha256':sha256(content).hexdigest()})
            db.commit()
            return result
        per_page=100
        pages=max(1,(total+per_page-1)//per_page)
        if page_number>pages:
            raise HTTPException(404,'Examination-log page not found.')
        rows=_log_entries(db,db.execute(stmt.offset((page_number-1)*per_page).limit(per_page)).all())
        eligible={row['case'].id:row['case'] for row in rows
                  if 'fpr' in column_preferences['visible'] and _may_fpr(user,row['case'])}
        counts=_fpr_counts(db,list(eligible.values())) if eligible else {}
        tokens={cid:_fpr_revision(db,user,[case],counts) for cid,case in eligible.items()}
        for row in rows:
            row['fpr_token']=tokens.get(row['case'].id)
        offpage=sorted(set(ids)-{r['exam'].id for r in rows})
        examiners = db.scalars(select(User).where(User.active.is_(True)).order_by(
            User.last_name, User.first_name, User.id)).all()
        case_types = db.scalars(select(Lookup).where(
            Lookup.domain == 'Case types').order_by(Lookup.label, Lookup.id)).all()
        case_statuses = db.scalars(select(Case.status).distinct().order_by(Case.status)).all()
        evidence_statuses = db.scalars(select(Evidence.status).distinct().order_by(Evidence.status)).all()
        query_values = dict(criteria)
        if search:
            query_values['q'] = search
        canonical = urlencode(query_values)
        return render('examination_log.html', u=user, s=session, active='Examination Log',
                      rows=rows, total=total, page=page_number, pages=pages, criteria=criteria,
                      widths=column_preferences['widths'],focus_options=FOCUS,groups=GROUPS,sorts=SORTS,
                      selected_ids=ids,offpage=offpage,
                      search=search, examiners=examiners, case_types=case_types,
                      case_statuses=case_statuses, evidence_statuses=evidence_statuses,
                      presets=PRESETS, selected_preset=preset, saved_views=views,
                      selected_view=selected_view, canonical=canonical,
                      columns=LOG_COLUMNS, column_labels=COLUMN_LABELS,
                      column_layout=column_preferences['order'],
                      visible_columns=column_preferences['visible'],
                      frozen_columns=column_preferences['frozen'],
                      custom_columns=column_preferences['custom'])


@app.post('/examinations/export-selected')
async def export_selected_examinations(request: Request):
    with DB() as db:
        user, session = auth(db, request)
        identifiers=await _selection(request,session)
        criteria,search,*_=_log_request(db,request,user)
        if not request.query_params:
            criteria={'year':'all'}
        rows=_selected_rows(db,_log_rows(db,criteria,search,user),identifiers)
        preferences = _column_preferences(db, user.id)
        columns = [key for key in preferences['visible'] if key not in CSV_EXCLUDED_COLUMNS]
        content = _csv(_log_entries(db, rows), columns,criteria.get('grouping')=='targets')
        selection_digest = sha256('\0'.join(sorted(identifiers)).encode()).hexdigest()
        audit(db, user, 'examination_log_exported', 'examination_log', detail={
            'selection': 'selected', 'selected_count': len(identifiers), 'filters':criteria, 'search_used':bool(search),
            'selection_sha256': selection_digest, 'columns': columns,
            'notes_excluded': 'notes' in preferences['visible'],
            'format': 'csv', 'sha256': sha256(content).hexdigest()})
        db.commit()
        return Response(content, media_type='text/csv', headers={
            'Content-Disposition': 'attachment; filename="examination-log-selected.csv"'})


@app.post('/examinations/columns')
async def save_examination_columns(request: Request):
    with DB() as db:
        user, session = auth(db, request)
        fields = await form(request, session)
        if (set(fields)-{'layout','csrf','column','widths','frozen'}
                or any(len(fields.getlist(k))>1 for k in ('csrf','layout','widths','frozen'))):
            raise HTTPException(400,'Duplicate or unknown column control.')
        widths={}
        for part in filter(None,str(fields.get('widths','')).split(',')):
            key,sep,value=part.partition('=')
            if (key not in COLUMN_KEYS or key in widths or not sep
                or not re.fullmatch('[0-9]{2,3}',value) or not 96<=int(value)<=480):
                raise HTTPException(400,'Use one width from 96 to 480 pixels per column.')
            widths[key]=int(value)
        raw_layout = str(fields.get('layout', ''))
        order = [value.strip() for value in raw_layout.split(',') if value.strip()]
        visible = [str(value) for value in fields.getlist('column')]
        if (len(order) != len(COLUMN_KEYS) or len(set(order)) != len(order)
                or set(order) != set(COLUMN_KEYS)):
            raise HTTPException(400, 'Save one complete supported examination-column order.')
        if (not visible or len(visible) != len(set(visible))
                or not set(visible) <= set(COLUMN_KEYS)):
            raise HTTPException(400, 'Select at least one supported examination column.')
        if not any(key not in CSV_EXCLUDED_COLUMNS for key in visible):
            raise HTTPException(400, 'Select at least one column available to the CSV export.')
        frozen = str(fields.get('frozen', '0'))
        if not re.fullmatch('[0-3]',frozen) or not 0 <= int(frozen) <= min(3, len(visible)):
            raise HTTPException(400, 'Freeze zero through three visible columns.')
        visible = [key for key in order if key in visible]
        audit(db, user, 'examination_columns_saved', 'examination_columns', user.id,
              {'owner_id': user.id, 'order': order, 'visible': visible,
               'frozen': int(frozen), 'widths':widths, 'version': 'examination-columns-v2'})
        db.commit()
        return redirect('/examinations')


@app.post('/examinations/views')
async def save_examination_view(request: Request):
    with DB() as db:
        user, session = auth(db, request)
        fields = await form(request, session)
        name = required(fields, 'name', 60)
        values = {key: str(fields.get(key, '')).strip() for key in (*LOG_FILTERS, 'fpr')
                  if str(fields.get(key, '')).strip()}
        criteria = _validate_filters(db, values, user)
        views = _saved_views(db, user.id)
        if len(views) >= 20:
            raise HTTPException(409, 'Remove a saved view before adding another.')
        if any(view['name'].casefold() == name.casefold() for view in views):
            raise HTTPException(409, 'A saved examination view already uses that name.')
        view_id = uid()
        audit(db, user, 'examination_view_saved', 'examination_view', view_id,
              {'owner_id': user.id, 'view_id': view_id, 'name': name, 'filters': criteria,
               'version': 'examination-filter-v1'})
        db.commit()
        return redirect('/examinations?view=' + view_id)


@app.post('/examinations/views/{view_id}/remove')
async def remove_examination_view(request: Request, view_id: str):
    with DB() as db:
        user, session = auth(db, request)
        await form(request, session)
        view = next((row for row in _saved_views(db, user.id) if row['id'] == view_id), None)
        if not view:
            raise HTTPException(404, 'Saved examination view not found.')
        audit(db, user, 'examination_view_removed', 'examination_view', view_id,
              {'owner_id': user.id, 'view_id': view_id, 'name': view['name'],
               'filters': view['filters'], 'version': 'examination-filter-v1'})
        db.commit()
        return redirect('/examinations')


@app.get('/evidence/{eid}/examinations')
def examinations(request: Request, eid: str, acquisition_id: str | None = None):
    with DB() as db:
        user, session = auth(db, request)
        evidence, case = target(db, eid)
        return page(db, user, session, evidence, case, chosen=acquisition_id)


@app.post('/evidence/{eid}/examinations')
async def start(request: Request, eid: str):
    with DB() as db:
        user, session = auth(db, request)
        fields = await form(request, session)
        _, case = target(db, eid, lock=True)
        evidence = db.get(Evidence, eid, with_for_update=True, populate_existing=True)
        try:
            identifier = operation_id(fields)
            previous = db.get(Examination, identifier)
            if previous:
                if previous.evidence_id != eid or previous.recorder_id != user.id:
                    raise HTTPException(409, 'This form has already been used')
                return redirect(f'/evidence/{eid}/examinations#item-notes')
            if evidence.status not in EXAM_SOURCES:
                raise HTTPException(409, 'Update the evidence workflow status before starting a new examination')
            acquisition_id = optional(fields, 'acquisition_id', 36)
            component_id = optional(fields, 'component_id', 36)
            reason = optional(fields, 'source_reason', 4000)
            started = parse_local(required(fields, 'started', 30))
            if acquisition_id:
                acquisition = db.get(Acquisition, acquisition_id)
                if not acquisition or acquisition.evidence_id != eid or acquisition.result not in ('Successful', 'Partial'):
                    raise HTTPException(400, 'Choose a successful or partial acquisition for this evidence item')
                if acquisition.component_id and component_id and acquisition.component_id != component_id:
                    raise HTTPException(400, 'The selected component does not match this acquisition')
                component_id = component_id or acquisition.component_id
                if utc(started) < utc(acquisition.completed):
                    raise HTTPException(400, 'Examination start must be on or after the acquisition completion')
                if acquisition.result == 'Partial' and not reason:
                    raise HTTPException(400, 'Document the limitations of the partial acquisition')
            elif not reason:
                raise HTTPException(400, 'Document the examination source when no acquisition is linked')
            if component_id:
                component = db.get(Component, component_id)
                if not component or component.evidence_id != eid:
                    raise HTTPException(400, 'Choose a component belonging to this evidence item')
            row = Examination(id=identifier, evidence_id=eid, acquisition_id=acquisition_id,
                              component_id=component_id, examiner_id=examiner(db, fields).id,
                              recorder_id=user.id, started=started, outcome='In progress',
                              tool=required(fields, 'tool', 200), tool_version=required(fields, 'tool_version', 100),
                              notes=optional(fields, 'notes', 4000), source_reason=reason,
                              additional_tools=optional(fields, 'additional_tools', 2000))
            db.add(row)
            set_workflow(db, user, evidence, row, EXAM_IN_PROGRESS)
            audit(db, user, 'examination_started', 'examination', row.id,
                  {'case_id': case.id, 'evidence_id': eid, 'examiner_id': row.examiner_id,
                   **({'component_id':row.component_id,'acquisition_id':row.acquisition_id}
                      if row.component_id else {})})
            db.commit()
            return redirect(f'/evidence/{eid}/examinations#item-notes')
        except HTTPException as error:
            db.rollback()
            return page(db, user, session, evidence, case, fields, error)


@app.post('/evidence/{eid}/examinations/{exam_id}/finish')
async def finish(request: Request, eid: str, exam_id: str):
    with DB() as db:
        user, session = auth(db, request)
        fields = await form(request, session)
        _, case = target(db, eid, lock=True)
        evidence = db.get(Evidence, eid, with_for_update=True, populate_existing=True)
        row = db.get(Examination, exam_id, with_for_update=True)
        if row is None or row.evidence_id != eid:
            raise HTTPException(404, 'Examination not found')
        if row.examiner_id != user.id and user.role != 'manager':
            raise HTTPException(403, 'Only the assigned examiner or a lab manager may record this outcome')
        if row.outcome != 'In progress':
            raise HTTPException(409, 'This examination already has an outcome')
        try:
            outcome = required(fields, 'outcome', 25)
            completed = parse_local(required(fields, 'completed', 30))
            notes = optional(fields, 'completion_notes', 4000)
            if outcome not in FINAL_OUTCOMES or utc(completed) < utc(row.started):
                raise HTTPException(400, 'Choose a valid outcome and an end time on or after the start')
            if outcome != 'Completed' and not notes:
                raise HTTPException(400, 'Document why the examination was not completed')
            row.outcome, row.completed, row.completion_notes, row.completed_by = outcome, completed, notes, user.id
            db.flush()
            if evidence.status == EXAM_IN_PROGRESS:
                remaining = db.scalar(select(Examination.id).where(
                    Examination.evidence_id == eid, Examination.outcome == 'In progress').limit(1))
                if not remaining:
                    successfully_examined = db.scalar(select(Examination.id).where(
                        Examination.evidence_id == eid, Examination.outcome == 'Completed').limit(1))
                    status = EXAM_COMPLETE if successfully_examined else 'awaiting examination'
                    set_workflow(db, user, evidence, row, status)
            audit(db, user, 'examination_finished', 'examination', exam_id,
                  {'case_id': case.id, 'evidence_id': eid, 'outcome': outcome, 'examiner_id': row.examiner_id})
            db.commit()
            return redirect(f'/evidence/{eid}/examinations#{exam_id}')
        except HTTPException as error:
            db.rollback()
            return page(db, user, session, evidence, case, fields, error, finishing=exam_id)


def _may_fpr(user,case):
    return case.status in ('Active','On Hold','Awaiting Pickup') and (
        user.role=='manager' or user.id==case.primary_examiner_id)


def _fpr_cases(db,user,ids,lock=False):
    if not 1<=len(ids)<=100 or len(set(ids))!=len(ids) or any(
            not re.fullmatch(r'[a-zA-Z0-9_-]{1,36}',key) for key in ids):
        raise HTTPException(400,'Review each case once.')
    stmt=select(Case).where(Case.id.in_(ids)).order_by(Case.id)
    cases=list(db.scalars(stmt.with_for_update() if lock else stmt))
    if len(cases)!=len(ids):
        raise HTTPException(409,'A selected case is unavailable.')
    if not all(_may_fpr(user,c) for c in cases):
        raise HTTPException(403,'Only a manager or the primary examiner may update an open case here.')
    return cases


def _fpr_counts(db,cases):
    return dict(db.execute(select(Audit.object_id,func.count(Audit.id)).where(
        Audit.action=='case_updated',Audit.object_type=='case',
        Audit.object_id.in_([c.id for c in cases])).group_by(Audit.object_id)).all())


def _fpr_revision(db,user,cases,counts=None):
    # Bind the review to the full set, current case values and prior edit history.
    from app.main import case_revision
    if counts is None:
        counts=_fpr_counts(db,cases)
    state=[(c.id,case_revision(c),counts.get(c.id,0)) for c in cases]
    return sha256(json.dumps([user.id,state],separators=(',',':')).encode()).hexdigest()


def _fpr_page(db,u,s,ids):
    cases=_fpr_cases(db,u,ids)
    return render('examination_fpr.html',u=u,s=s,active='Examination Log',cases=cases,
                  revision=_fpr_revision(db,u,cases))


@app.get('/examinations/fpr/{cid}')
def review_one_fpr(request:Request,cid:str):
    with DB() as db:
        user,session=auth(db,request)
        return _fpr_page(db,user,session,[cid])


@app.post('/examinations/fpr-review')
async def review_fpr(request:Request):
    with DB() as db:
        user,session=auth(db,request)
        identifiers=await _selection(request,session)
        criteria,search,*_=_log_request(db,request,user)
        rows=_selected_rows(db,_log_rows(db,criteria,search,user),identifiers)
        return _fpr_page(db,user,session,sorted({r[2].id for r in rows}))


@app.post('/examinations/fpr-save')
async def apply_fpr(request:Request):
    with DB() as db:
        user,session=auth(db,request)
        if request.headers.get('content-type','').split(';',1)[0]!='application/x-www-form-urlencoded':
            raise HTTPException(415,'Use the FPR review form.')
        fields=await request.form(max_fields=103,max_files=0)
        token=str(fields.get('csrf',''))
        if not token.isascii() or not hmac.compare_digest(token,session.csrf):
            raise HTTPException(403,'Invalid request token')
        ids=[k[4:] for k in fields if k.startswith('fpr_')]
        if set(fields)!={'csrf','revision','reason',*('fpr_'+cid for cid in ids)} or any(
                len(fields.getlist(k))!=1 for k in fields):
            raise HTTPException(400,'Use one value per reviewed field.')
        reason=required(fields,'reason',1000)
        # FPR is a shared reference. Lock reviewed cases in ID order, never by number.
        cases=_fpr_cases(db,user,ids,lock=True)
        if fields['revision']!=_fpr_revision(db,user,cases):
            raise HTTPException(409,'Case records changed. Review the complete selection again.')
        values={}
        for case in cases:
            number=required(fields,'fpr_'+case.id,100)
            if any(not c.isprintable() for c in number):
                raise HTTPException(400,'Use a single printable FPR number.')
            values[case.id]=number
        changed=[c for c in cases if c.fpr!=values[c.id]]
        if not changed:
            raise HTTPException(400,'No FPR changes to save.')
        for c in changed:
            old=c.fpr
            c.fpr=values[c.id]
            audit(db,user,'case_updated','case',c.id,{'changes':{'fpr':{'previous':old,'new':c.fpr}},
                  'reason':reason,'origin':'examination_log'})
        db.commit()
        return redirect('/examinations')
