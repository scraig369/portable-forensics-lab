from app.site_config import SITE, LOGO
"""Authenticated Bench Notes export, with optional retention in the bound case folder."""
from hashlib import sha256
from hmac import compare_digest
import re
from threading import Lock
from urllib.parse import quote
from uuid import uuid4

from fastapi import HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from app import storage, retained
from app.bench_notes import chronology, selected_items, shared_publications
from app.bench_pdf import ExportError, render_pdf
from app.main import app, audit, auth, DB, EASTERN, get_case, LAB, person_name, render, ROOT, utc
from app.models import (Acquisition, AcquisitionAttachment, Agency, BenchNote, BenchNoteImage,
                        CaseStorage, EvidenceSubmission, IntakeAttachment, SubmissionItem, now)

EXPORT_LOCK = Lock()


def eastern(value):
    return utc(value).astimezone(EASTERN).strftime('%m/%d/%Y %H:%M:%S '+SITE['timezone_label'])


def export_page(db, user, session, case, items, *, values=None, error=None):
    response = render('bench_export.html', u=user, s=session, active='Bench Notes', c=case, items=items,
                      values=values or {}, can_store=db.get(CaseStorage, case.id) is not None,
                      message=error.detail if error else '')
    if error:
        response.status_code = error.status_code
    return response


@app.get('/cases/{cid}/bench-notes-pdf')
def export_options(request: Request, cid: str, evidence_id: str | None = None):
    with DB() as db:
        user, session = auth(db, request)
        case = get_case(db, cid)
        items = selected_items(db, case, evidence_id or None)
        return export_page(db, user, session, case, items, values={
            'scope': 'selected' if evidence_id else 'case', 'evidence_ids': [evidence_id] if evidence_id else [],
            'layout': 'grouped', 'general': not evidence_id,
        })


def export_sections(events, items, layout, history):
    data = []
    if layout == 'chronological':
        events = shared_publications(events)
    for event in events:
        item = event['item']
        event['metadata'] = ' · '.join(filter(None, (
            eastern(event['at']), event.get('report_items') or (f'Item #{item.item_number}' if item else 'General case notes'),
            event['actor'],
        )))
        if history and len(event['revisions']) > 1:
            event['history'] = [
                f'Superseded revision {revision.number} · {eastern(revision.recorded)}'
                + (f' · {revision.reason}' if revision.reason else '') + '\n' + revision.text
                for revision in reversed(event['revisions'][1:])
            ]
        # Keep adjacent intake photos in a single gallery while retaining each photo's timestamp.
        previous = data[-1] if data else None
        if event['photo'] and previous and previous['photo'] and item == previous['item'] and event['actor'] == previous['actor']:
            previous['originals'] += event['originals']
        else:
            data.append(event)
    if layout == 'chronological':
        return [('Case chronology', data)]
    general = [event for event in data if not event['item']]
    sections = [('General case notes', general)] if general else []
    for item in items:
        sections.append((f'Item #{item.item_number} · {item.description}',
                         [event for event in data if event['item'] == item]))
    return sections


def original(db, case, kind, identifier, sources):
    """Check both the selected event and the source relationship before reading bytes."""
    error = 'An original does not match the selected case and item. Review the source record.'
    if (kind,identifier) not in sources:
        raise ExportError(error)
    evidence_id, note_id = sources[kind,identifier]
    if kind == 'intake':
        photo = db.get(IntakeAttachment, identifier)
        if not photo or photo.kind != 'photo' or not photo.item_id or not evidence_id:
            raise ExportError(error)
        item = db.get(SubmissionItem,photo.item_id)
        sub = db.get(EvidenceSubmission,photo.submission_id)
        if (not item or not sub or item.submission_id != sub.id or sub.case_id != case.id
                or item.evidence_id != evidence_id):
            raise ExportError(error)
        data = storage.read(db, case, photo)
        return f'{photo.description} · {eastern(photo.created)}', data, photo.sha256
    if kind == 'report':
        row = db.get(AcquisitionAttachment, identifier)
        source = db.get(Acquisition,row.acquisition_id) if row else None
        if not evidence_id or not source or source.evidence_id != evidence_id:
            raise ExportError(error)
    elif kind == 'screenshot':
        row = db.get(BenchNoteImage, identifier)
        note = db.get(BenchNote,row.note_id) if row else None
        if (not note or note.id != note_id or note.case_id != case.id
                or note.evidence_id != evidence_id):
            raise ExportError(error)
    else:
        raise ExportError(error)
    if sha256(row.content).hexdigest() != row.sha256:
        raise ExportError('The stored hash of an attachment does not match its original.')
    return row.filename, row.content, row.sha256


def source_map(events, case, allowed, general):
    result={}
    for event in events:
        item=event['item']
        if (item is None and not general) or (
                item is not None and (item.id not in allowed or item.case_id != case.id)):
            raise ExportError('Bench Notes do not match the selected scope. Review the selection.')
        eid = item.id if item else None
        note = event.get('note')
        if note and (note.case_id != case.id or note.evidence_id != eid):
            raise ExportError('The note is outside this selection.')
        for kind,identifier in event.get('originals',()):
            if (kind,identifier) in result:
                raise ExportError('An original appears more than once. Review the source records.')
            result[kind,identifier]=(eid,note.id if note else None)
    return result


@storage.guarded
def retain_copy(db, case, user, filename, data):
    if db.get(CaseStorage, case.id) is None:
        raise HTTPException(409, 'This case has no verified case folder. Download the PDF instead.')
    folder = storage.case_folder(db, case, user)
    reports = storage.safe_path(folder, '3_Reports')
    if not reports.is_dir():
        raise HTTPException(409, 'The case Reports folder is unavailable.')
    path = storage.publish_new(reports, [filename], data, 'bench')
    if storage.case_folder(db, case, user) != folder:
        storage.fail('Case folder changed during export')
    return path


@app.post('/cases/{cid}/bench-notes-pdf')
async def export_bench_pdf(request: Request, cid: str):
    fields = await request.form(max_files=0, max_fields=5000)
    return await run_in_threadpool(export_with_session, request, cid, fields)


def export_with_session(request, cid, fields):
    with DB() as db:
        user, session = auth(db, request)
        if not compare_digest(str(fields.get('csrf', '')).encode(), session.csrf.encode()):
            raise HTTPException(403, 'Invalid request token')
        if db.get_bind().dialect.name == 'postgresql':
            db.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
        case = get_case(db, cid)
        items = selected_items(db, case, None)
        chosen_ids = list(dict.fromkeys(fields.getlist('evidence_id')))
        values = dict(scope=fields.get('scope'), evidence_ids=chosen_ids, layout=fields.get('layout'),
                      general=fields.get('general') == 'yes', history=fields.get('history') == 'yes',
                      retain=fields.get('retain') == 'yes')
        protected_copy = None
        try:
            if values['scope'] not in ('case', 'selected') or values['layout'] not in ('grouped', 'chronological'):
                raise HTTPException(400, 'Choose a valid export scope and layout.')
            if values['scope'] == 'case':
                chosen = items
                values['general'] = True
            else:
                chosen = [item for item in items if item.id in chosen_ids]
                if len(chosen) != len(chosen_ids):
                    raise HTTPException(400, 'Choose evidence from this case.')
                if not chosen and not values['general']:
                    raise HTTPException(400, 'Select at least one evidence item or include general case notes.')
            events = chronology(db, case, chosen, None, for_export=True, include_general=values['general'])
            allowed = {item.id for item in chosen}
            sources = source_map(events, case, allowed, values['general'])
            sections = export_sections(events, chosen, values['layout'], values['history'])
            if not sections or not events:
                raise HTTPException(400, 'No notes or evidence are available for this export.')
            when = now()
            export_id = str(uuid4())
            agency = db.get(Agency, case.agency_id)
            filename = (f'Bench_Notes_{re.sub(r"[^A-Za-z0-9_-]", "_", case.incident_number)[:60]}_'
                        f'{when.astimezone(EASTERN):%Y%m%d_%H%M%S}_{export_id[:12]}.pdf')
            meta = dict(laboratory=LAB['name'], case_number=case.incident_number, export_id=export_id,
                        cover=[('Laboratory', LAB['name']), ('Requesting agency', agency.name),
                               ('Case number', case.incident_number), ('Case', case.name),
                               (LAB['reference_label'], case.aoj), (LAB['federal_label'], case.fpr),
                               ('Scope', 'Entire case' if values['scope'] == 'case' else 'Selected evidence and notes'),
                               ('Exported by', person_name(user)), ('Exported', eastern(when))])
            if not EXPORT_LOCK.acquire(blocking=False):
                raise HTTPException(503, 'Another Bench Notes export is running. Please retry.')
            try:
                data = render_pdf(meta, sections, lambda kind, ident: original(db, case, kind, ident, sources),
                                  LOGO)
            finally:
                EXPORT_LOCK.release()
            if values['retain']:
                protected_copy = retain_copy(db, case, user, filename, data)
            detail = {
                'export_id': export_id, 'filename': filename, 'sha256': sha256(data).hexdigest(),
                'scope': values['scope'], 'layout': values['layout'], 'evidence_ids': [item.id for item in chosen],
                'general_notes': values['general'], 'note_history': values['history'],
                'nas_copy': str(protected_copy.relative_to(storage.root())) if protected_copy else None,
            }
            detail['scope_sha256'] = retained.bench_binding(cid,user.id,detail)
            audit(db, user, 'bench_notes_exported', 'case', cid, detail)
            try:
                db.commit()
            except Exception:
                # A disconnect can occur after commit. Preserve any published copy.
                db.rollback()
                raise HTTPException(503, 'Export status uncertain. Check history and retained files before retrying.') from None
        except ExportError as error:
            return export_page(db, user, session, case, items, values=values, error=HTTPException(422, str(error)))
        except HTTPException as error:
            return export_page(db, user, session, case, items, values=values, error=error)
        return Response(data, media_type='application/pdf', headers={
            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(filename, safe=''),
        })
