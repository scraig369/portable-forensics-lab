from app.site_config import SITE
"""Bench Notes assembled from source events and versioned examiner entries."""
from hmac import compare_digest
from datetime import datetime
from uuid import UUID, NAMESPACE_URL, uuid5
from hashlib import sha256
import json
from pathlib import PurePath

from fastapi import HTTPException, Request
from sqlalchemy import event, inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy import select
from sqlalchemy.orm import defer

from app.acquisitions import operation_id
from app.attachments import verified_history
from app.bench_images import form_images, MAX_IMAGES, TOTAL_LIMIT, creation_record
from app.main import app, DB, audit, auth, form, get_case, person_name, redirect, render, required, utc
from app.models import (
    Acquisition, AcquisitionActivity, AcquisitionAttachment, Audit, BenchNote, BenchNoteImage, BenchNoteRevision, BenchNoteFerMark, Case,
    CustodyItem, CustodyTransaction, Publication, Evidence, EvidenceIntake, EvidenceSubmission, Examination, IntakeAttachment, Lookup, SubmissionItem, User, now, uid,
)


def note_url(case, evidence_id=None):
    path = f'/cases/{case.id}/bench-notes'
    return f'{path}?evidence_id={evidence_id}' if evidence_id else path


def selected_items(db, case, evidence_id):
    items = db.scalars(select(Evidence).where(Evidence.case_id == case.id).order_by(Evidence.item_number)).all()
    if evidence_id and not any(item.id == evidence_id for item in items):
        raise HTTPException(404, 'Evidence item not found in this case')
    return items


def _intake_events(db, case, items, add):
    """Retain original captions and append each recorded correction separately."""
    if not items:
        return
    statement = (select(IntakeAttachment, SubmissionItem, EvidenceSubmission.case_id)
                 .join(SubmissionItem, SubmissionItem.id == IntakeAttachment.item_id)
                 .join(EvidenceSubmission, EvidenceSubmission.id == SubmissionItem.submission_id)
                 .where(SubmissionItem.evidence_id.in_(items), IntakeAttachment.kind == 'photo')
                 .order_by(IntakeAttachment.created, IntakeAttachment.id))
    photos = {}
    for photo, item, case_id in db.execute(statement):
        if case_id != case.id or photo.submission_id != item.submission_id:
            raise HTTPException(409, 'Intake photograph scope requires review.')
        photos[photo.id] = (photo, item)
    if not photos:
        return
    # Read only events for the selected originals. A correction can predate
    # registration, so the submission item supplies the eventual evidence ID.
    corrections = db.scalars(select(Audit).where(
        Audit.action == 'intake_photo_annotated',
        Audit.detail['attachment_id'].as_string().in_(photos)
    ).order_by(Audit.at, Audit.id)).all()
    verified_history(db, case.id)
    for photo, item in photos.values():
        url = f'/cases/{case.id}/submissions/{photo.submission_id}/attachments/{photo.id}'
        add(photo.created, item.evidence_id, photo.actor_id, 'Intake photos',
            visuals=[{'url': url, 'caption': photo.description, 'at': photo.created}], photo=True,
            originals=(('intake', photo.id),))
    for event in corrections:
        detail = event.detail
        photo, item = photos[detail['attachment_id']]
        # A wrong case_id would be excluded by the case-wide integrity check.
        if (detail.get('case_id') != case.id or event.object_type != 'submission'
                or event.object_id != photo.submission_id):
            raise HTTPException(409, 'Photograph annotation scope requires review.')
        lines = [f'Original · {photo.description} · {photo.id}', f'SHA-256 · {photo.sha256}',
                 'Previous description · ' + detail['previous_description'],
                 'New description · ' + detail['description']]
        previous = detail['previous_superseded_by']
        replacement = detail['superseded_by']
        changed_from = previous if previous != replacement else None
        for target, label in ((changed_from, 'Previous replacement'), (replacement, 'Superseded by')):
            if not target:
                continue
            if target not in photos or photos[target][1].id != item.id:
                raise HTTPException(409, 'Replacement photograph scope requires review.')
            other = photos[target][0]
            lines.append(f'{label} · {other.description} · {other.id}')
        if previous and not replacement:
            lines.append('Replacement cleared. Original photograph active again.')
        lines.append('Reason · ' + detail['reason'])
        add(event.at, item.evidence_id, event.actor_id, 'Intake photo annotation',
            body='\n'.join(lines),
            link=f'/cases/{case.id}/submissions/{item.submission_id}/items/{item.id}/photos#photo-{photo.id}')


_REPORT_ACTIONS = {
    'publication_freeze': 'Report frozen',
    'publication_correct': 'QA corrections requested',
    'publication_approve': 'QA approved',
    'publication_finalize': 'Report finalized',
    'publication_delivery': 'Report delivery recorded',
    'publication_reopen': 'Report reopened',
}


def _publication_history(db, report):
    """Project one complete, reconciled report. Never return the audit payload."""
    from app.readiness import check_reports
    from app.main import EASTERN
    records = db.scalars(select(Audit).where(
        Audit.object_id == report.id, Audit.action.in_(_REPORT_ACTIONS)
    ).order_by(Audit.at, Audit.id)).all()
    check_reports(db, report_id=report.id)
    if not records:
        return []
    if str(UUID(report.id)) != report.id:
        raise ValueError
    # Every post-freeze transition refers to the entire frozen group by ID.
    # Its audit revision describes the state before that transition, which is
    # distinct from the immutable edition revision displayed in the notebook.
    groups = {}
    finalized = {}
    for entry in records:
        if not isinstance(entry.at, datetime) or str(UUID(entry.id)) != entry.id:
            raise ValueError
        d = entry.detail
        if entry.action == 'publication_freeze':
            groups[frozenset(d['artifacts'])] = d
        elif entry.action == 'publication_finalize':
            finalized[frozenset(d['editions'])] = d['revision']
    projected = []
    for entry in records:
        d = entry.detail
        frozen = entry.action == 'publication_freeze'
        group = frozenset(d['artifacts'] if frozen else d['editions'])
        freeze = groups[group]
        revision = freeze['revision']
        variants = freeze['artifacts']
        title = _REPORT_ACTIONS[entry.action]
        body = [f'Report {report.id[:8]} · Frozen revision {revision}']
        if entry.action == 'publication_delivery':
            if d['revision'] == finalized[group] + 2:
                title = 'Repeat report delivery recorded'
            variant = variants[d['edition']]['variant']
            actual = datetime.fromisoformat(d['delivered_at']).astimezone(EASTERN)
            body.extend([f'Delivered PDF · {variant}',
                         actual.strftime('Reported delivery time · %m/%d/%Y %H:%M:%S '+SITE['timezone_label']+' (UTC%z)'),
                         'Physical custody is recorded separately.'])
        else:
            body.append('PDF variants · original and sanitized' if len(variants) == 2
                        else 'PDF variant · original')
        if 'freeze_version' not in freeze:
            body.append('Legacy freeze · source and author role were not bound.')
        elif frozen:
            body.append('QA required' if freeze['qa_required'] else 'No QA review required')
        body.append('Audit reference · ' + entry.id)
        projected.append((entry, report.kind + ' · ' + title, '\n'.join(body)))
    return projected


def _publication_events(db, case, items, events, for_export):
    if not items:
        return
    stmt = (select(Publication).options(defer(Publication.data))
            .where(Publication.case_id == case.id).order_by(Publication.id))
    for report in db.scalars(stmt):
        try:
            if (not isinstance(report.scope, list) or not report.scope or
                    not all(isinstance(key, str) for key in report.scope)):
                raise ValueError
            selected = [key for key in items if key in report.scope]
            if not selected:
                continue
            history = _publication_history(db, report)
        except (RuntimeError, ValueError, TypeError, KeyError, OverflowError, AttributeError):
            if for_export:
                raise HTTPException(409, 'Report history could not be verified. Review the case before exporting.') from None
            # Flag the existing receipt without inventing a dated event. Keep
            # unrelated entries and the note editor usable during review.
            events[0]['report_warning'] = True
            continue
        for entry, title, body in history:
            for key in selected:
                events.append(dict(at=entry.at, item=items[key], actor=person_name(db.get(User, entry.actor_id)),
                                   title=title, body=body, link='/workspace/'+report.id,
                                   report_author=report.author_id, report_event=entry.id,
                                   revisions=(), visuals=(), photo=False, originals=()))


def shared_publications(events):
    """One row per recorded action across exactly the items in a combined timeline."""
    seen = {}
    result = []
    for event in events:
        identity = event.get('report_event')
        if identity:
            number = 'Item #' + event['item'].item_number
            if identity in seen:
                seen[identity]['report_items'] += ', ' + number
                continue
            event = dict(event, report_items=number)
            seen[identity] = event
        result.append(event)
    return result


def chronology(db, case, items, evidence_id, *, for_export=False, include_general=True):
    items = {row.id: row for row in items if not evidence_id or row.id == evidence_id}
    if any(row.case_id != case.id for row in items.values()):
        raise HTTPException(404, 'Evidence item not found in this case')
    events = []

    def add(at, eid, actor, title, *, body='', link='', revisions=(), visuals=(), photo=False, originals=()):
        events.append(dict(at=at, item=items[eid], actor=person_name(db.get(User, actor)) if actor else '',
                           title=title, body=body, link=link, revisions=revisions, visuals=visuals, photo=photo, originals=originals))

    for item in items.values():
        intake = db.get(EvidenceIntake, item.id)
        add(item.received, item.id, intake.receiver_id if intake else None, 'Evidence received',
            body='\n'.join([f'{label} · {value}' for label, value in (
                ('Condition', intake.condition), ('Power state', intake.power),
                ('Intake notes', intake.intake_notes)
            ) if value]) if intake else '',
            link=f'/cases/{case.id}/evidence/{item.id}')

    _intake_events(db, case, items, add)
    _publication_events(db, case, items, events, for_export)

    for record, transfer in db.execute(select(CustodyItem, CustodyTransaction)
                                      .join(CustodyTransaction, CustodyTransaction.id == CustodyItem.transaction_id)
                                      .where(CustodyItem.evidence_id.in_(items))):
        add(record.actual_at, record.evidence_id, transfer.actor_id, f'Custody · {transfer.kind.replace("_", " ")}',
            link=f'/cases/{case.id}/custody?item={record.evidence_id}')

    from app.models import ScopeReview
    for review,si in db.execute(select(ScopeReview,SubmissionItem).join(SubmissionItem,
            SubmissionItem.submission_id==ScopeReview.submission_id).where(
            SubmissionItem.evidence_id.in_(items),
            (ScopeReview.item_id==SubmissionItem.id) | ScopeReview.item_id.is_(None))):
        level='Item' if review.item_id else 'Shared submission'
        path=f'/cases/{case.id}/submissions/{si.submission_id}'
        if review.item_id:
            path+=f'/items/{si.id}'
        add(review.created,si.evidence_id,review.reviewer_id,f'{level} scope review · {review.state}',
            body=f'Version {review.version}',link=path+'/scope')

    for source in db.scalars(select(Acquisition).where(Acquisition.evidence_id.in_(items))):
        link = f'/evidence/{source.evidence_id}/acquisitions#{source.id}'
        tool = db.get(Lookup, source.tool_id).label
        add(source.started, source.evidence_id, source.examiner_id, f'Acquisition started · {tool}', link=link,
            body=f'{db.get(Lookup, source.type_id).label} · Version {source.tool_version}' +
                 ('\nNotes · '+source.details['notes'] if source.details.get('notes') and not source.completed else ''))
        if source.completed:
            add(source.completed, source.evidence_id, source.examiner_id, f'Acquisition outcome · {source.result}', link=link,
                body=source.details.get('notes') or '')

    for action in db.scalars(select(AcquisitionActivity).where(AcquisitionActivity.evidence_id.in_(items))):
        anchor = action.acquisition_id or 'standalone-activities'
        details = '\n'.join(f'{label} · {action.details[key]}' for key, label in (
            ('tool', 'Tool'), ('technique', 'Technique'), ('algorithm', 'Algorithm'),
            ('original_hash', 'Reported original hash'), ('working_hash', 'Reported working copy hash'),
            ('notes', 'Notes')
        ) if action.details.get(key))
        add(action.at, action.evidence_id, action.examiner_id, f'{action.kind} · {action.details.get("outcome", "Unknown")}',
            body=details, link=f'/evidence/{action.evidence_id}/acquisitions#{anchor}')

    for report, source in db.execute(select(AcquisitionAttachment, Acquisition)
                                     .join(Acquisition, Acquisition.id == AcquisitionAttachment.acquisition_id)
                                     .where(Acquisition.evidence_id.in_(items))):
        url = f'/evidence/{source.evidence_id}/acquisitions/{source.id}/attachments/{report.id}'
        suffix = PurePath(report.filename).suffix.lower()
        visuals = [{'url': url + '?preview=image', 'caption': report.filename}] if suffix in ('.png', '.jpg', '.jpeg') else []
        inline_text = ''
        if suffix == '.txt' and not for_export:
            from hashlib import sha256
            if sha256(report.content).hexdigest() == report.sha256:
                inline_text = report.content[:128_000].decode('utf-8', errors='replace')
                if len(report.content) > 128_000:
                    inline_text += '\n[Preview ends here. Open the original report to read the rest.]'
        add(report.at, source.evidence_id, report.recorder_id, f'Report · {report.category}',
            body=inline_text or (report.filename if not visuals else ''), link=url, visuals=visuals,
            originals=(('report', report.id),))


    for exam in db.scalars(select(Examination).where(Examination.evidence_id.in_(items))):
        link = f'/evidence/{exam.evidence_id}/examinations#{exam.id}'
        add(exam.started, exam.evidence_id, exam.examiner_id, f'Examination started · {exam.tool} {exam.tool_version}',
            body=exam.notes or '', link=link)
        if exam.completed:
            title = 'Examination completed' if exam.outcome == 'Completed' else f'Examination ended · {exam.outcome}'
            add(exam.completed, exam.evidence_id, exam.completed_by, title,
                body=exam.completion_notes or '', link=link)

    # A selected PDF can have several items or none. A missing single-item
    # filter does not mean all item notes are in scope.
    events.extend(_scoped_notes(db, case, items, include_general and not evidence_id, for_export=for_export))
    return sorted(events, key=lambda entry: utc(entry['at']))


def manual_notes(db,case,evidence_id=None,case_only=False):
    items = {} if case_only else {e.id:e for e in selected_items(db,case,evidence_id)
                                  if not evidence_id or e.id == evidence_id}
    return _scoped_notes(db, case, items, not evidence_id)


_NOTE_ACTIONS = ('bench_note_finalized', 'bench_note_reopened')
_NOTE_ISSUE = 'Note history could not be verified. Preserve the records for review.'


def _valid_form_token(fields, expected):
    values = fields.getlist('csrf')
    return (len(values) == 1 and isinstance(values[0], str)
            and compare_digest(values[0].encode(), expected.encode()))


def _check(ok):
    if not ok:
        raise RuntimeError(_NOTE_ISSUE)


@event.listens_for(Audit, 'before_update')
@event.listens_for(Audit, 'before_delete')
def _protect_note_action(mapper, connection, target):
    # Inspect the stored action in case the caller also changed the action or
    # primary key. This guard covers ORM writes, not privileged database access.
    identity = inspect(target).identity
    if identity and connection.scalar(select(Audit.action).where(Audit.id == identity[0])) in (*_NOTE_ACTIONS,'bench_note_saved'):
        raise RuntimeError('Note decisions are append-only.')


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False,
                             separators=(',', ':')).encode('ascii')).hexdigest()


def _stamp(at):
    return utc(at).isoformat(timespec='microseconds')


def _action_id(nid, sequence):
    # Two simultaneous requests for the same step cannot both insert a row.
    return str(uuid5(NAMESPACE_URL, f'urn:portable:bench-note:{nid}:decision:{sequence}'))


def _decision(note, sequence, version, source, previous, reason, at):
    action = _NOTE_ACTIONS[(sequence - 1) % 2]
    identity = _action_id(note.id, sequence)
    detail = dict(format=1, case_id=note.case_id, evidence_id=note.evidence_id, sequence=sequence,
                  revision=version, source_sha256=source, previous_sha256=previous, reason=reason)
    detail['decision_sha256'] = _digest([identity, action, note.author_id, note.id, _stamp(at), detail])
    return Audit(id=identity, action=action, actor_id=note.author_id, object_type='bench_note',
                 object_id=note.id, at=at, detail=detail)


def _note_state(db, note, revisions, images, *, check_bytes=False):
    """Replay the decision chain and the exact source at every locked revision."""
    try:
        _check(revisions and db.get(User, note.author_id) and db.get(Case, note.case_id))
        if note.evidence_id is not None:
            item = db.get(Evidence, note.evidence_id)
            _check(item and item.case_id == note.case_id)
        media = []
        for position,image in enumerate(images,1):
            _check(image.position==position and image.note_id==note.id)
            if check_bytes:
                _check(sha256(image.content).hexdigest() == image.sha256)
            media.append([image.id, image.position, image.filename, image.media_type, image.sha256])
        anchors = [_digest([note.id,note.author_id,note.case_id,note.evidence_id,_stamp(note.created),media])]
        for number, rev in enumerate(reversed(revisions), 1):
            _check(rev.number == number and rev.note_id == note.id)
            anchors.append(_digest([anchors[-1], number, _stamp(rev.recorded), rev.text, rev.reason]))
        rows = db.scalars(select(Audit).where(Audit.object_id == note.id, Audit.action.in_(_NOTE_ACTIONS))).all()
        _check(all(isinstance(row.detail,dict) and type(row.detail.get('sequence')) is int for row in rows))
        rows.sort(key=lambda row: row.detail['sequence'])
        previous = None
        version = 1
        history = []
        for sequence, row in enumerate(rows, 1):
            d = row.detail
            current, reason = d['revision'], d['reason']
            _check(type(current) is int and version <= current <= len(revisions)
                   and (sequence % 2 or current == version)
                   and isinstance(reason,str) and reason.strip() == reason and 0 < len(reason) <= 1000
                   and utc(row.at) >= utc(revisions[-current].recorded)
                   and (sequence == 1 or utc(row.at) >= utc(rows[sequence-2].at)))
            expected = _decision(note, sequence, current, anchors[current], previous, reason, row.at)
            _check(row.actor_id == note.author_id and row.object_type == 'bench_note'
                   and row.id == expected.id and row.action == expected.action
                   and _digest(d) == _digest(expected.detail))
            previous, version = d['decision_sha256'], current
            history.append(dict(at=row.at, label='Finalized' if sequence % 2 else 'Reopened',
                                revision=current, reason=reason))
            if not sequence % 2 and current < len(revisions):
                _check(utc(revisions[-current-1].recorded) >= utc(row.at))
        locked = bool(len(rows) % 2)
        _check(not locked or len(revisions) == version)
        return dict(locked=locked, decisions=history, previous=previous, source=anchors[-1],
                    token=_digest([anchors[-1], previous]))
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError, IndexError):
        raise RuntimeError(_NOTE_ISSUE) from None


def _note_details(db, note):
    versions = db.scalars(select(BenchNoteRevision).filter_by(note_id=note.id)
                          .order_by(BenchNoteRevision.number.desc())).all()
    images = db.scalars(select(BenchNoteImage).filter_by(note_id=note.id)
                        .order_by(BenchNoteImage.position)).all()
    return versions, images


def validate_note_history(db):
    """Read-only restoration check. Return counts, never reasons or note data."""
    totals = dict(notes=0, finalized=0, decisions=0)
    for nid in db.scalars(select(Audit.object_id).where(Audit.action.in_(_NOTE_ACTIONS)).distinct()):
        note = db.get(BenchNote, nid) if nid else None
        _check(note)
        state = _note_state(db, note, *_note_details(db, note), check_bytes=True)
        totals['notes'] += 1
        totals['finalized'] += int(state['locked'])
        totals['decisions'] += len(state['decisions'])
    return totals


def _lock_case(db, cid):
    # SQLite ignores SELECT FOR UPDATE. Reserve a write transaction before
    # reading state. PostgreSQL takes the same case-first locks as note edits.
    if db.get_bind().dialect.name == 'sqlite':
        conn = db.connection()
        if not conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql('BEGIN IMMEDIATE')
    case = get_case(db, cid, lock=True)
    if case.status not in ('Active', 'On Hold', 'Awaiting Pickup'):
        raise HTTPException(409, 'Case is closed for bench note changes')
    return case


def _author_state(db, user, cid, nid, evidence_id, fields, *, transition=False):
    note = db.get(BenchNote, nid, with_for_update=True)
    if not note or note.case_id != cid or ((transition or evidence_id) and note.evidence_id != evidence_id):
        raise HTTPException(404, 'Bench note not found')
    if note.author_id != user.id:
        raise HTTPException(403, 'Only the note author may change this note.')
    versions, images = _note_details(db, note)
    try:
        state = _note_state(db, note, versions, images, check_bytes=True)
    except RuntimeError:
        raise HTTPException(409, _NOTE_ISSUE) from None
    # Older revision-only forms remain valid until a first decision. Once
    # reopened, an unchanged revision number alone cannot identify a fresh tab.
    if (fields.getlist('revision') != [str(versions[0].number)]
            or ((transition or state['decisions'] or 'note_state' in fields)
                and fields.getlist('note_state') != [state['token']])):
        raise HTTPException(409, 'Note changed. Reload and review the latest revision before continuing.')
    return note, versions[0].number, state


@app.post('/cases/{cid}/bench-notes/{nid}/decision')
async def note_decision(request: Request, cid: str, nid: str, evidence_id: str | None = None):
    with DB() as db:
        user, session = auth(db, request)
        async with request.form(max_fields=8, max_files=0) as fields:
            if not _valid_form_token(fields, session.csrf):
                raise HTTPException(403, 'Invalid request token')
            if (len(request.query_params.getlist('evidence_id')) > 1 or
                    any(len(fields.getlist(key)) != 1 for key in ('action', 'reason', 'confirm'))):
                raise HTTPException(400, 'Review the decision, confirmation and reason.')
            action = fields['action']
            reason = fields['reason'].strip()
            if (action not in ('finalize','reopen') or fields['confirm'] != 'yes'
                    or not 0 < len(reason) <= 1000 or any(ord(ch)<32 for ch in reason)):
                raise HTTPException(400, 'Confirm the decision and enter a reason of up to 1000 characters.')
            try:
                case = _lock_case(db, cid)
                note, version, state = _author_state(db, user, cid, nid, evidence_id, fields, transition=True)
                if state['locked'] != (action == 'reopen'):
                    raise HTTPException(409, 'This note is no longer in the expected state.')
                record = _decision(note, len(state['decisions'])+1, version, state['source'],
                                   state['previous'], reason, now())
                db.add(record)
                db.flush()
                _note_state(db, note, *_note_details(db,note))
                db.commit()
            except SQLAlchemyError:
                db.rollback()
                raise HTTPException(409, 'Note status uncertain. Review the timeline before retrying.') from None
            except RuntimeError:
                db.rollback()
                raise HTTPException(409, _NOTE_ISSUE) from None
            target = note_url(case, evidence_id)
            if fields.get('origin') == 'exam' and evidence_id:
                target = f'/evidence/{evidence_id}/examinations'
            elif fields.get('origin') == 'case' and not evidence_id:
                target = f'/cases/{cid}'
            elif fields.get('origin') == 'whole':
                target = note_url(case)
            return redirect(f'{target}#note-{nid}')


def _scoped_notes(db, case, items, include_general, *, for_export=False):
    events=[]
    def add(at,eid,actor,title,**kwargs):
        events.append(dict(at=at,item=items[eid] if eid is not None else None,actor=person_name(db.get(User,actor)),
                           title=title,link='',photo=False,**kwargs))
    # Apply both limits before loading any revision text or screenshots.
    allowed = BenchNote.evidence_id.in_(items)
    if include_general:
        allowed = allowed | BenchNote.evidence_id.is_(None)
    query = select(BenchNote).where(BenchNote.case_id == case.id, allowed)
    for note in db.scalars(query):
        revisions, screenshots = _note_details(db, note)
        title = 'Bench note' if note.evidence_id else 'Case note'
        try:
            state = _note_state(db, note, revisions, screenshots)
        except RuntimeError:
            if for_export:
                raise HTTPException(409, _NOTE_ISSUE) from None
            add(note.created, note.evidence_id, note.author_id, title, body=_NOTE_ISSUE,
                revisions=(), visuals=(), originals=())
            continue
        if state['decisions']:
            label = 'Finalized' if state['locked'] else 'Open after reopening'
            title += f' · {label} · Revision {revisions[0].number}'
        add(note.created, note.evidence_id, note.author_id, title, body=revisions[0].text,
            revisions=revisions, visuals=[{'url': f'/cases/{case.id}/bench-notes/{note.id}/images/{image.id}',
                                           'caption': image.filename} for image in screenshots],
            originals=tuple(('screenshot', image.id) for image in screenshots))
        events[-1].update(note=note, state=state)
    return sorted(events, key=lambda entry: utc(entry['at']))


def page(db, user, session, case, evidence_id, search='', fields=None, error=None, revise=None):
    items = selected_items(db, case, evidence_id)
    item = next((item for item in items if item.id == evidence_id), None)
    events = chronology(db, case, items, evidence_id)
    report_warning = any(event.get('report_warning') for event in events)
    if search:
        term = search.casefold()
        events = [entry for entry in events if any(term in value.casefold() for value in (
            entry['title'], entry['body'] or '', entry['actor'] or '',
            *(visual['caption'] for visual in entry['visuals'])))]
    grouped = group_events(events)
    response = render('bench_notes.html', u=user, s=session, active='Bench Notes', c=case, items=items,
                      report_warning=report_warning,
                      evidence_id=evidence_id, item=item, events=grouped, search=search, note_url=note_url(case, evidence_id),
                      fer_marks=set(db.scalars(select(BenchNoteFerMark.note_id).join(BenchNote).where(BenchNote.case_id==case.id)).all()),
                      values=fields or {}, error=error, revise=revise, operation_id=uid,
                      editable=case.status in ('Active', 'On Hold', 'Awaiting Pickup'))
    if error:
        response.status_code = error.status_code
    return response


@app.get('/bench-notes')
def index(request: Request):
    with DB() as db:
        user, session = auth(db, request)
        cases = db.scalars(select(Case).order_by(Case.received.desc()).limit(100)).all()
        return render('bench_notes.html', u=user, s=session, active='Bench Notes', cases=cases, c=None)


@app.get('/cases/{cid}/bench-notes')
def notebook(request: Request, cid: str, evidence_id: str | None = None, search: str = ''):
    with DB() as db:
        user, session = auth(db, request)
        return page(db, user, session, get_case(db, cid), evidence_id or None, search=search[:200])


@app.post('/cases/{cid}/bench-notes')
@app.post('/cases/{cid}/bench-notes/{nid}')
async def save(request: Request, cid: str, nid: str | None = None, evidence_id: str | None = None):
    with DB() as db:
        user, session = auth(db, request)
        multipart = request.headers.get('content-type', '').startswith('multipart/form-data')
        if multipart:
            length = request.headers.get('content-length', '')
            if not length.isdecimal() or int(length) > TOTAL_LIMIT + 262144:
                raise HTTPException(413, 'Use at most 32 MiB of screenshots per note.')
        async with request.form(max_files=MAX_IMAGES, max_fields=8, max_part_size=131072) as fields:
            if not _valid_form_token(fields, session.csrf):
                raise HTTPException(403, 'Invalid request token')
            try:
                if len(request.query_params.getlist('evidence_id'))>1:
                    raise HTTPException(400, 'Select only one device.')
                receipt = not nid and request.headers.get('accept') == 'application/json'
                if receipt and not str(fields.get('operation_id','')).strip():
                    raise HTTPException(400, 'A note selection identifier is required.')
                result = await save_note(db, user, session, cid, nid, evidence_id, fields)
                if receipt and result.status_code == 303:
                    from fastapi.responses import JSONResponse
                    href = result.headers['location']
                    return JSONResponse(dict(id=href.rsplit('#note-',1)[-1], location=href))
                return result
            except SQLAlchemyError:
                db.rollback()
                raise HTTPException(409, 'Save uncertain. Review the note and its history before retrying.') from None


async def save_note(db, user, session, cid, nid, evidence_id, fields):
    case = _lock_case(db, cid)
    selected_items(db, case, evidence_id)
    destination = note_url(case, evidence_id)
    if fields.get('origin') == 'exam' and evidence_id:
        destination = f'/evidence/{evidence_id}/examinations'
    elif fields.get('origin') == 'case' and not evidence_id:
        destination = f'/cases/{case.id}'
    if nid:
        note, version, state = _author_state(db, user, cid, nid, evidence_id, fields)
        if state['locked']:
            raise HTTPException(409, 'This revision is finalized. Reopen the note before editing.')
    try:
        text = required(fields, 'text', 16000)
        reason = None
        images = await form_images(fields)
        if nid and images:
            raise HTTPException(400, 'Add screenshots in a new note so existing originals stay with their entry')
        tag = str(fields.get('tag', '')).strip()
        if '\n' in tag or '\r' in tag or len(tag) > 150:
            raise HTTPException(400, 'Enter a single-line title of up to 150 characters')
        if tag and not nid:
            text = f'{tag}\n\n{text}'
        if nid:
            reason = required(fields, 'reason', 1000)
            number = version + 1
        else:
            identifier = operation_id(fields)
            existing = db.get(BenchNote, identifier)
            if existing:
                if (existing.case_id, existing.evidence_id, existing.author_id) != (cid, evidence_id, user.id):
                    raise HTTPException(409, 'This form has already been used')
                from app.bench_images import verify_retry
                verify_retry(db,existing,text,images,fields)
                return redirect(f'{destination}#note-{identifier}')
            note = BenchNote(id=identifier, case_id=cid, evidence_id=evidence_id, author_id=user.id)
            db.add(note)
            db.flush()
            if str(fields.get('include_fer',''))=='on':
                if not evidence_id:raise HTTPException(400,'Select a device before marking a note for the FER')
                db.add(BenchNoteFerMark(note_id=note.id,marked_by=user.id))
            number = 1
        db.add(BenchNoteRevision(note_id=note.id, number=number, text=text, reason=reason))
        for image in images:
            image.note_id = note.id
            db.add(image)
        audit(db, user, 'bench_note_saved', 'bench_note', note.id,
              {'case_id': cid, 'evidence_id': note.evidence_id, 'revision': number,
               'images': [{'filename': image.filename, 'sha256': image.sha256} for image in images],
               **creation_record(note,text,images,fields,number)})
        db.commit()
        return redirect(f'{destination}#note-{note.id}')
    except HTTPException as error:
        if error.status_code in (403, 404):
            raise
        db.rollback()
        return page(db, user, session, case, evidence_id, fields=fields, error=error, revise=nid)


@app.post('/cases/{cid}/bench-notes/{nid}/fer-mark')
async def fer_mark(request:Request,cid:str,nid:str):
    with DB() as db:
        user,session=auth(db,request);await form(request,session)
        case=get_case(db,cid,lock=True);note=db.get(BenchNote,nid)
        if not note or note.case_id!=cid or not note.evidence_id:raise HTTPException(404,'Device bench note not found')
        if case.status not in ('Active','On Hold','Awaiting Pickup'):raise HTTPException(409,'Case is closed for note changes')
        marked=db.get(BenchNoteFerMark,nid)
        if marked:db.delete(marked)
        else:db.add(BenchNoteFerMark(note_id=nid,marked_by=user.id))
        audit(db,user,'bench_note_fer_mark_changed','bench_note',nid,{'case_id':cid,'marked':not bool(marked)})
        db.commit();return redirect(note_url(case,note.evidence_id)+'#note-'+nid)


def group_events(events):
    grouped = []
    for entry in shared_publications(events):
        previous = grouped[-1] if grouped else None
        if (entry['photo'] and previous and previous['photo'] and entry['item'] == previous['item']
                and entry['actor'] == previous['actor']):
            previous['visuals'].extend(entry['visuals'])
        else:
            grouped.append(entry)
    return grouped
