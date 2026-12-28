from app.site_config import SITE
"""Acquisition attempts, examiner activities, and integrity-checked report originals."""
from datetime import datetime
from hashlib import sha256
from pathlib import PurePath
from urllib.parse import quote
from uuid import UUID
from fastapi import HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.datastructures import UploadFile
from app.main import (
    app, DB, auth, form, audit, render, redirect, required, optional,
    person_name, EASTERN, utc,
)
from app.models import (
    Acquisition, AcquisitionActivity, AcquisitionAttachment, Case, Component,
    Evidence, Lookup, User, uid,
)

RESULTS = ('In progress', 'Successful', 'Partial', 'Failed')
CATEGORIES = ('Acquisition summary', 'Hashbro verification', 'Cyohash verification')
ACTIVITIES = {
    'Unlock': ('Utilized', 'Attempted', 'Successful', 'Unsuccessful', 'Unknown'),
    'Advanced action': ('Performed', 'Attempted'),
    'Storage transfer': ('Completed', 'Failed', 'Unknown'),
    'Initial verification': ('Match', 'Mismatch', 'Unknown', 'Exception'),
    'Post-examination verification': ('Match', 'Mismatch', 'Unknown', 'Exception'),
}
DETAIL_FIELDS = {
    'method': 'Extraction method or profile', 'filename': 'Extraction filename',
    'local_path': 'Local extraction path', 'nas_path': 'Evidence storage path',
    'write_blocker': 'Write blocker used and identifier', 'errors': 'Errors or warnings',
    'notes': 'Notes',
}
MAX_ATTACHMENT = 16 * 1024 * 1024

def parse_local(value):
    try:
        local = datetime.fromisoformat(value)
        if local.tzinfo or local.strftime('%Y-%m-%dT%H:%M') != value:
            raise ValueError()
        first = local.replace(tzinfo=EASTERN, fold=0)
        if first.utcoffset() != local.replace(tzinfo=EASTERN, fold=1).utcoffset():
            raise ValueError()
        return utc(first)
    except ValueError as exc:
        raise HTTPException(400, 'Invalid or ambiguous local date/time') from exc

def target(db, eid, lock=False):
    evidence = db.get(Evidence, eid)
    if evidence is None:
        raise HTTPException(404, 'Evidence not found')
    case = db.get(Case, evidence.case_id, with_for_update=lock)
    if lock and case.status not in ('Active', 'On Hold', 'Awaiting Pickup'):
        raise HTTPException(409, 'Case is closed for acquisition entries')
    return evidence, case

def advance_acquisition(db, user, case, row):
    """Advance only active intake/acquisition work. Keep the existing vocabulary."""
    from app.workflow import STATUSES, current_status
    if case.status != 'Active':
        return
    db.flush()
    e = db.get(Evidence, row.evidence_id, with_for_update=True, populate_existing=True)
    old = e.status
    if current_status(old) not in (STATUSES[0], STATUSES[4], STATUSES[5]):
        return
    others = db.scalars(select(Acquisition).where(Acquisition.evidence_id==e.id,
                                                   Acquisition.id!=row.id)).all()
    from app.models import Audit, EvidenceIntake, now
    history=db.scalars(select(Audit).where(Audit.object_type=='evidence', Audit.object_id==e.id)
                       .order_by(Audit.at.desc(),Audit.id.desc()))
    first_status=True
    for event in history:
        changes=(event.detail or {}).get('changes',{})
        if 'status' not in changes:
            continue
        if event.action in ('whiteboard_updated','evidence_updated'):
            change=changes['status']
            if first_status or not isinstance(change,dict) or change.get('new')==old:
                return
        first_status=False
    results = {row.result, *(other.result for other in others)}
    if 'In progress' in results:
        new = STATUSES[4]
    elif 'Successful' in results:
        new = STATUSES[6]
    elif max([row,*others],key=lambda a:(utc(a.started),utc(a.completed),a.id)).result=='Failed':
        new = STATUSES[5]
    else:
        new = STATUSES[4]  # Partial requires examiner disposition.
    if old != new:
        e.status = new
        intake=db.get(EvidenceIntake,e.id)
        if intake:
            intake.revision+=1
            intake.updated=now()
        audit(db,user,'acquisition_workflow_updated','evidence',e.id,
              {'case_id':case.id,'acquisition_id':row.id,
               'changes':{'status':{'previous':old,'new':new}}})

def attempt(db, eid, aid, lock=False):
    row = db.get(Acquisition, aid, with_for_update=lock)
    if row is None or row.evidence_id != eid:
        raise HTTPException(404, 'Acquisition not found')
    return row

def option(db, value, domain):
    row = db.get(Lookup, value)
    if not row or not row.active or row.domain != domain:
        raise HTTPException(400, f'Select an active option in {domain}')
    return row

def examiner(db, fields):
    user = db.get(User, required(fields, 'examiner_id', 36))
    if not user or not user.active:
        raise HTTPException(400, 'Select the active examiner who performed this activity')
    return user

def finishing(fields, started):
    result = required(fields, 'result', 25)
    raw = optional(fields, 'completed', 30)
    if result not in RESULTS or (result == RESULTS[0]) == bool(raw):
        if result in RESULTS[1:] and not raw:
            raise HTTPException(400, 'Enter a completion time for the selected outcome.')
        raise HTTPException(400, 'Select an outcome. Leave completion time blank for an attempt in progress.')
    completed = parse_local(raw) if raw else None
    if completed and utc(completed) < utc(started):
        raise HTTPException(400, 'Completion must be on or after the start')
    return result, completed

def entries(db, model, aid):
    return db.scalars(select(model).where(model.acquisition_id == aid).order_by(model.at, model.id)).all()

def operation_id(fields):
    raw = optional(fields, 'operation_id', 36)
    if raw is None:
        return uid()
    try:
        if str(UUID(raw, version=4)) != raw:
            raise ValueError()
    except ValueError as exc:
        raise HTTPException(400, 'Invalid submission identifier') from exc
    return raw

def detail_values(fields):
    values = {key: optional(fields, key, 4000) for key in DETAIL_FIELDS}
    size = optional(fields, 'size_bytes', 19)
    if size and (not size.isascii() or not size.isdecimal() or int(size) > 2**63 - 1):
        raise HTTPException(400, 'Extraction size must be a whole number of bytes')
    values.update(size_bytes=int(size) if size else None,
                  external_assistance=fields.get('external_assistance') == 'yes')
    return values

@app.get('/acquisitions')
def acquisition_index(request: Request):
    with DB() as db:
        user, session = auth(db, request)
        rows = db.execute(select(Acquisition, Evidence, Case).join(Evidence, Evidence.id == Acquisition.evidence_id)
                          .join(Case, Case.id == Evidence.case_id).order_by(Acquisition.started.desc())).all()
        return render('acquisition_index.html', u=user, s=session, active='Acquisition Management', rows=rows)

@app.get('/evidence/{eid}/acquisitions')
def acquisition_page(eid: str, request: Request):
    with DB() as db:
        user, session = auth(db, request)
        return render_page(db, user, session, eid)

LABS = tuple(SITE['stations'])


def movement_options(db, evidence, attempts):
    from app import custody
    from app.models import EvidenceIntake
    intake = db.get(EvidenceIntake, evidence.id)
    if not intake or not intake.physical:
        return None
    state = custody.current_state(db, evidence, intake)
    locations = [x.label for x in custody.internal_locations(db)]
    occupied = set(db.scalars(select(Evidence.rack_slot).where(
        Evidence.id != evidence.id, Evidence.rack_slot.is_not(None))))
    active = [a for a in attempts if a.result == RESULTS[0]]
    previous = next((a.details.get('previous_slot') for a in active if a.details.get('previous_slot')), evidence.rack_slot)
    return dict(state=state, active=len(active), labs=[x for x in LABS if x in locations],
                storage=[x for x in locations if x not in LABS and x != custody.RACK],
                slots=[n for n in range(1,26) if n not in occupied] if custody.RACK in locations else [],
                previous=previous)


def move_for_acquisition(db, user, case, row, fields, creating, completed):
    from app import custody
    from app.models import EvidenceIntake
    e = db.get(Evidence, row.evidence_id, with_for_update=True, populate_existing=True)
    intake = db.get(EvidenceIntake, e.id)
    if not intake or not intake.physical:
        return
    prior = custody.latest(db, e.id)
    if not prior or prior.after.get('outside'):
        raise HTTPException(409, 'Confirm the device is in the lab in Chain of Custody first.')
    if fields.get('location_sequence', str(prior.sequence)) != str(prior.sequence):
        raise HTTPException(409, 'Location changed. Review the current location before saving again.')
    others = db.scalars(select(Acquisition).where(Acquisition.evidence_id==e.id,
        Acquisition.result==RESULTS[0], Acquisition.id!=row.id)).all()
    locations = {x.label:x.id for x in custody.internal_locations(db)}
    if creating:
        lab = fields.get('acquisition_lab')
        if lab not in LABS or lab not in locations:
            raise HTTPException(400, 'Select a configured workstation for this acquisition.')
        if others and prior.after.get('location') != lab:
            raise HTTPException(409, 'Use the current workstation while another acquisition is running.')
        previous = next((a.details.get('previous_slot') for a in others if a.details.get('previous_slot')), e.rack_slot)
        row.details = dict(row.details, acquisition_lab=lab, previous_slot=previous)
    if completed and others:
        if fields.get('return_storage'):
            raise HTTPException(409, 'Another acquisition is still running. Review the device location.')
        return
    if completed:
        label = fields.get('return_storage','')
        slot = ''
        if label.startswith('rack:'):
            slot = label[5:]
            label = custody.RACK
        if label not in locations or label in LABS:
            raise HTTPException(400, 'Select the storage location where the device was returned.')
        data = dict(location_id=locations[label], rack_slot=slot, location_detail=fields.get('location_detail',''))
    else:
        data = dict(location_id=locations[lab])
    where = custody.destination(db, data, [(e,intake,prior)])
    try:
        custody.record_location(db,case,user,e,intake,prior,where)
    except IntegrityError as exc:
        raise HTTPException(409, 'Location conflict. Check availability and retry.') from exc


def render_page(db, user, session, eid, fields=None, error=None, finish_id=None):
    evidence, case = target(db, eid)
    attempts = db.scalars(select(Acquisition).where(Acquisition.evidence_id == eid).order_by(Acquisition.started.desc())).all()
    choices = {domain: db.scalars(select(Lookup).where(Lookup.domain == domain, Lookup.active == True).order_by(Lookup.label)).all()
               for domain in ('Acquisition tools', 'Extraction types', 'Advanced actions')}
    people = db.scalars(select(User).where(User.active == True).order_by(User.last_name)).all()
    components = db.scalars(select(Component).where(Component.evidence_id == eid).order_by(Component.sub_id)).all()
    from app.scope_review import scope_context, routes
    from app.models import SubmissionItem, EvidenceSubmission
    item=db.scalar(select(SubmissionItem).where(SubmissionItem.evidence_id==eid))
    sub=db.get(EvidenceSubmission,item.submission_id) if item else None
    response = render('acquisitions.html', scope=scope_context(db,sub,item) if item else None,
                  scope_url=routes(case,sub,item) if item else None, u=user, s=session, active='Acquisition Management', e=evidence, c=case,
                  rows=[(row, entries(db, AcquisitionActivity, row.id), entries(db, AcquisitionAttachment, row.id)) for row in attempts],
                  person=lambda id: person_name(db.get(User, id)), label=lambda id: db.get(Lookup, id).label,
                  component=lambda id: db.get(Component, id).sub_id,
                  standalone=db.scalars(select(AcquisitionActivity).where(
                      AcquisitionActivity.evidence_id == eid,
                      AcquisitionActivity.acquisition_id.is_(None)).order_by(AcquisitionActivity.at)).all(),
                  choices=choices, people=people, components=components, results=RESULTS,
                  categories=CATEGORIES, activities=ACTIVITIES, detail_fields=DETAIL_FIELDS,
                  movement=movement_options(db,evidence,attempts), attempt_values=fields or {}, validation_error=error, finish_id=finish_id,
                  operation_id=uid, editable=case.status in ('Active', 'On Hold', 'Awaiting Pickup'))
    if error:
        response.status_code = error.status_code
    return response


@app.post('/evidence/{eid}/acquisitions')
async def create(eid: str, request: Request):
    with DB() as db:
        user, session = auth(db, request)
        fields = await form(request, session)
        _, case = target(db, eid, lock=True)
        identifier = operation_id(fields)
        prior = db.get(Acquisition, identifier)
        if prior:
            if prior.evidence_id == eid and prior.recorder_id == user.id:
                return redirect(f'/evidence/{eid}/acquisitions#{prior.id}')
            raise HTTPException(409, 'Submission identifier already used')
        try:
            actor = examiner(db, fields)
            tool = option(db, required(fields, 'tool_id', 36), 'Acquisition tools')
            extraction = option(db, required(fields, 'type_id', 36), 'Extraction types')
            component_id = optional(fields, 'component_id', 36)
            if component_id:
                component = db.get(Component, component_id)
                if not component or component.evidence_id != eid:
                    raise HTTPException(400, 'Select a component belonging to this evidence item')
            started = parse_local(required(fields, 'started', 30))
            result, completed = finishing(fields, started)
            row = Acquisition(id=identifier, evidence_id=eid, component_id=component_id, examiner_id=actor.id,
                              recorder_id=user.id, tool_id=tool.id, type_id=extraction.id,
                              tool_version=required(fields, 'tool_version', 100), started=started,
                              completed=completed, result=result, details=detail_values(fields))
            move_for_acquisition(db,user,case,row,fields,True,completed)
        except HTTPException as exc:
            db.rollback()
            return render_page(db, user, session, eid, fields, exc)
        db.add(row)
        db.flush()
        audit(db, user, 'acquisition_recorded', 'acquisition', row.id,
              {'case_id': case.id, 'evidence_id': eid, 'examiner_id': actor.id, 'result': result,
               **({'component_id':row.component_id} if row.component_id else {})})
        advance_acquisition(db, user, case, row)
        db.commit()
        return redirect(f'/evidence/{eid}/acquisitions#{row.id}')

@app.post('/evidence/{eid}/acquisitions/{aid}/finish')
async def finish(eid: str, aid: str, request: Request):
    with DB() as db:
        user, session = auth(db, request)
        fields = await form(request, session)
        _, case = target(db, eid, lock=True)
        row = attempt(db, eid, aid, lock=True)
        if row.result != RESULTS[0]:
            raise HTTPException(409, 'This acquisition already has a recorded outcome')
        try:
            result, completed = finishing(fields, row.started)
            if not completed:
                raise HTTPException(400, 'Choose a finished outcome')
            updates = {key: value for key, value in detail_values(fields).items()
                       if key in fields}
            move_for_acquisition(db,user,case,row,fields,False,completed)
        except HTTPException as exc:
            db.rollback()
            return render_page(db, user, session, eid, fields, exc, aid)
        previous = row.details
        row.details = {**previous, **updates}
        row.result, row.completed = result, completed
        audit(db, user, 'acquisition_finished', 'acquisition', aid,
              {'case_id': case.id, 'evidence_id': eid, 'result': result, 'completed': completed.isoformat(), 'previous_details': previous})
        advance_acquisition(db, user, case, row)
        db.commit()
        return redirect(f'/evidence/{eid}/acquisitions#{aid}')

@app.post('/evidence/{eid}/acquisitions/activities')
@app.post('/evidence/{eid}/acquisitions/{aid}/activities')
async def add_activity(eid: str, request: Request, aid: str = ''):
    with DB() as db:
        user, session = auth(db, request)
        fields = await form(request, session)
        _, case = target(db, eid, lock=True)
        if aid:
            attempt(db, eid, aid)
        identifier = operation_id(fields)
        prior = db.get(AcquisitionActivity, identifier)
        anchor = aid or 'standalone-activities'
        if prior:
            if prior.evidence_id == eid and prior.acquisition_id == (aid or None) and prior.recorder_id == user.id:
                return redirect(f'/evidence/{eid}/acquisitions#{anchor}')
            raise HTTPException(409, 'Submission identifier already used')
        kind = required(fields, 'kind', 30)
        outcome = required(fields, 'outcome', 25)
        if (not aid and kind not in ('Unlock', 'Advanced action')) or outcome not in ACTIVITIES.get(kind, ()):
            raise HTTPException(400, 'Select an outcome applicable to the activity')
        actor = examiner(db, fields)
        details = {'outcome': outcome, 'notes': optional(fields, 'notes', 4000)}
        if outcome == 'Exception' and not details['notes']:
            raise HTTPException(400, 'Document the reason for the verification exception')
        if kind == 'Unlock':
            details['tool'] = required(fields, 'tool', 200)
        if kind == 'Advanced action':
            details['technique'] = option(db, required(fields, 'action_id', 36), 'Advanced actions').label
        if kind.endswith('verification'):
            for key in ('algorithm', 'original_hash', 'working_hash'):
                details[key] = optional(fields, key, 200)
            if outcome in ('Match','Mismatch'):
                details['algorithm'] = required(fields, 'algorithm', 200)
        row = AcquisitionActivity(id=identifier, evidence_id=eid, acquisition_id=aid or None, recorder_id=user.id, examiner_id=actor.id,
                                  at=parse_local(required(fields, 'at', 30)), kind=kind, details=details)
        db.add(row)
        db.flush()
        audit(db, user, 'acquisition_activity_recorded', 'acquisition' if aid else 'evidence', aid or eid,
              {'case_id': case.id, 'evidence_id': eid, 'activity_id': row.id, 'kind': kind})
        db.commit()
        return redirect(f'/evidence/{eid}/acquisitions#{anchor}')

@app.post('/evidence/{eid}/acquisitions/{aid}/attachments')
async def add_attachment(eid: str, aid: str, request: Request):
    with DB() as db:
        user, session = auth(db, request)
        length = request.headers.get('content-length', '')
        if not length.isdecimal() or int(length) > MAX_ATTACHMENT + 16384:
            raise HTTPException(413, 'Report request exceeds the upload limit')
        async with request.form(max_files=1, max_fields=4, max_part_size=65536) as fields:
            from hmac import compare_digest
            if not compare_digest(str(fields.get('csrf', '')), session.csrf):
                raise HTTPException(403, 'Invalid request token')
            _, case = target(db, eid, lock=True)
            attempt(db, eid, aid)
            category = required(fields, 'category', 40)
            if category not in CATEGORIES:
                raise HTTPException(400, 'Select a report category')
            upload = fields.get('report')
            pasted = fields.get('paste', '')
            if isinstance(upload, UploadFile) and upload.filename and not pasted:
                filename = PurePath(upload.filename.replace(chr(92), '/')).name
                content = await upload.read(MAX_ATTACHMENT + 1)
            elif isinstance(pasted, str) and pasted.strip() and not getattr(upload, 'filename', None):
                filename, content = 'clipboard.txt', pasted.encode('utf-8')
            else:
                raise HTTPException(400, 'Choose one report file or paste report text')
            if not content or len(content) > MAX_ATTACHMENT or len(filename) > 255:
                raise HTTPException(400, 'Select a nonempty report of up to 16 MiB')
            if PurePath(filename).suffix.lower() not in ('.html', '.htm', '.txt', '.pdf', '.jpg', '.jpeg', '.png', '.webp'):
                raise HTTPException(400, 'Choose a PDF, HTML, text or image report')
            checksum = sha256(content).hexdigest()
            row = AcquisitionAttachment(acquisition_id=aid, recorder_id=user.id, category=category,
                                        filename=filename, sha256=checksum, content=content)
            db.add(row)
            try:
                db.flush()
                audit(db, user, 'acquisition_report_attached', 'acquisition', aid,
                      {'case_id': case.id, 'evidence_id': eid, 'attachment_id': row.id, 'sha256': checksum})
                db.commit()
            except IntegrityError as exc:
                raise HTTPException(409, 'This report is already attached in that category') from exc
            return redirect(f'/evidence/{eid}/acquisitions#{aid}')

@app.get('/evidence/{eid}/acquisitions/{aid}/attachments/{rid}')
def download(eid: str, aid: str, rid: str, request: Request, preview: str = ''):
    with DB() as db:
        auth(db, request)
        attempt(db, eid, aid)
        row = db.get(AcquisitionAttachment, rid)
        if not row or row.acquisition_id != aid:
            raise HTTPException(404, 'Report not found')
        if sha256(row.content).hexdigest() != row.sha256:
            raise HTTPException(409, 'Report integrity check failed')
        if preview == 'image':
            from app.attachments import validate_image
            media_type = validate_image(row.content)
            return Response(row.content, media_type=media_type, headers={'Content-Disposition': 'inline'})
        return Response(row.content, media_type='application/octet-stream',
                        headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(row.filename, safe='')})
