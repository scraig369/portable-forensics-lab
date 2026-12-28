"""Validate and serve examiner screenshots as immutable originals."""
from hashlib import sha256
from hmac import compare_digest
from pathlib import PurePath
from urllib.parse import quote

from fastapi import HTTPException, Request, Response
from starlette.datastructures import UploadFile

from app.attachments import validate_image
from app.main import app, auth, DB
from app.models import BenchNote, BenchNoteImage

MAX_IMAGES = 6
IMAGE_LIMIT = 10 * 1024 * 1024
TOTAL_LIMIT = 32 * 1024 * 1024


async def form_images(fields):
    images = []
    total = 0
    for upload in fields.getlist('images'):
        if not isinstance(upload, UploadFile):
            if upload=='':
                continue
            raise HTTPException(400,'Invalid screenshot selection')
        if not upload.filename:
            if await upload.read(1):
                raise HTTPException(400,'A screenshot requires a filename')
            continue
        data = await upload.read(IMAGE_LIMIT + 1)
        total += len(data)
        if not data or len(data) > IMAGE_LIMIT or total > TOTAL_LIMIT:
            raise HTTPException(413, 'Use images up to 10 MiB each and 32 MiB per note')
        filename = PurePath(upload.filename.replace(chr(92), '/')).name
        if not filename or len(filename)>200 or filename in ('.','..'):
            raise HTTPException(400,'Use a screenshot filename up to 200 characters')
        images.append(BenchNoteImage(position=len(images) + 1, filename=filename,
                                     media_type=validate_image(data), sha256=sha256(data).hexdigest(),
                                     content=data))
    return images


@app.get('/cases/{cid}/bench-notes/{nid}/images/{iid}')
def read_image(request: Request, cid: str, nid: str, iid: str):
    with DB() as db:
        auth(db, request)
        note = db.get(BenchNote, nid)
        image = db.get(BenchNoteImage, iid)
        if not note or note.case_id != cid or not image or image.note_id != nid:
            raise HTTPException(404, 'Screenshot not found')
        content = image.content
        if not compare_digest(sha256(content).hexdigest(), image.sha256):
            raise HTTPException(409, 'Screenshot integrity check failed')
        return Response(content, media_type=image.media_type,
                        headers={'Content-Disposition': "inline; filename*=UTF-8''" + quote(image.filename, safe='')})


def _selection(note, text, images, marked, title_length):
    """Digest a creation request after the same trimming as the saved text."""
    import json
    ordered = [[image.position, image.filename, image.media_type, image.sha256]
               for image in images]
    body = ['manual-note-v1', note.id, note.case_id, note.evidence_id, note.author_id,
            title_length, text, marked, ordered]
    return sha256(json.dumps(body, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def creation_record(note, text, images, fields, number):
    if number != 1:
        return {}
    for name in ('operation_id','tag','text','include_fer','origin'):
        if len(fields.getlist(name)) > 1 or not isinstance(fields.get(name,''),str):
            raise HTTPException(400,'Use a single value for each note field')
    mark = fields.get('include_fer')
    if mark not in (None,'on'):
        raise HTTPException(400,'Invalid report selection')
    length = len(str(fields.get('tag','')).strip())
    return dict(creation=dict(version=1,marked=mark=='on',title_length=length,
                digest=_selection(note, text, images, mark=='on', length)))


def _confirmed(db, note, event, images):
    from app.models import BenchNoteRevision
    d = event.detail
    if (not isinstance(d,dict) or event.object_type!='bench_note'
            or note.id!=event.object_id or event.actor_id!=note.author_id
            or d.get('case_id')!=note.case_id or 'evidence_id' not in d
            or d['evidence_id']!=note.evidence_id or type(d.get('revision')) is not int
            or d['revision']!=1 or d.get('images')!=[
                {'filename':image.filename,'sha256':image.sha256} for image in images]):
        return False
    rc=d.get('creation')
    if (not isinstance(rc,dict) or rc.keys()!={'version','title_length','marked','digest'}
            or type(rc['version']) is not int or rc['version']!=1 or type(rc['marked']) is not bool
            or (rc['marked'] and not note.evidence_id) or type(rc['title_length']) is not int
            or not 0<=rc['title_length']<=150):
        return False
    initial=db.get(BenchNoteRevision,(note.id,1))
    if not initial or not initial.text:
        return False
    length=rc['title_length']
    if length and initial.text[length:length+2]!='\n\n':
        return False
    return rc['digest']==_selection(note,initial.text,images,rc['marked'],length)


def _originals(db,note):
    from sqlalchemy import select
    return db.scalars(select(BenchNoteImage).where(BenchNoteImage.note_id==note.id)
                      .order_by(BenchNoteImage.position)).all()


def verify_retry(db,existing,text,images,fields):
    """Acknowledge only the initial selection. Do not edit later versions or FER marks."""
    from sqlalchemy import select
    from app.models import Audit
    query=select(Audit).filter_by(action='bench_note_saved',object_id=existing.id)
    events=[evt for evt in db.scalars(query) if isinstance(evt.detail,dict)
            and evt.detail.get('revision')==1]
    from app.bench_notes import _note_details, _note_state
    revisions,originals=_note_details(db,existing)
    try:
        _note_state(db,existing,revisions,originals,check_bytes=True)
    except RuntimeError:
        raise HTTPException(409,'Note history requires review.') from None
    expected=creation_record(existing,text,images,fields,1)['creation']
    if (len(events)!=1 or not _confirmed(db,existing,events[0],originals)
            or events[0].detail['creation']!=expected):
        raise HTTPException(409,'This note may already be saved. Compare the original entry and screenshots before creating another note.')


def validate_creations(db):
    """Compare new creation receipts. check_blobs separately verifies every image byte."""
    from sqlalchemy import select
    from app.models import Audit, BenchNoteRevision
    notes={n.id:n for n in db.scalars(select(BenchNote))}
    revisions=set(db.execute(select(BenchNoteRevision.note_id, BenchNoteRevision.number)).tuples())
    if any((nid,1) not in revisions for nid in notes) or any(nid not in notes for nid,_ in revisions):
        raise RuntimeError('Missing original note or revision')
    # Include open notes that have never had a finalization decision.
    from app.bench_notes import _note_details, _note_state, _NOTE_ACTIONS
    decided=set(db.scalars(select(Audit.object_id).where(Audit.action.in_(_NOTE_ACTIONS))))
    for nid in notes.keys()-decided:
        note=notes[nid]
        _note_state(db,note,*_note_details(db,note))
    saved=set()
    checked=set()
    initial_ids=set()
    legacy=0
    for event in db.scalars(select(Audit).filter_by(action='bench_note_saved')):
        detail=event.detail
        note=notes.get(event.object_id)
        rev=detail.get('revision') if isinstance(detail,dict) else None
        key=(event.object_id,rev)
        if (not note or event.object_type!='bench_note' or type(rev) is not int or rev<1
                or key not in revisions or key in saved or event.actor_id!=note.author_id
                or detail.get('case_id')!=note.case_id or 'evidence_id' not in detail
                or detail['evidence_id']!=note.evidence_id):
            raise RuntimeError('Invalid or duplicate note audit record')
        saved.add(key)
        if rev==1:
            initial_ids.add(note.id)
        if 'creation' not in detail:
            if rev==1:
                legacy+=1
                if 'images' in detail and detail['images']!=[
                        {'filename':image.filename,'sha256':image.sha256}
                        for image in _originals(db,note)]:
                    raise RuntimeError('Earlier note screenshot record mismatch')
            continue
        if not _confirmed(db,note,event,_originals(db,note)):
            raise RuntimeError('Note creation receipt mismatch')
        checked.add(note.id)
    # A historical import may predate save events. Never count missing
    # evidence as verified, or infer a creation receipt from the current text.
    return dict(verified=len(checked),legacy=legacy,missing_initial_audit=len(notes.keys()-initial_ids),
                unaudited_revisions=len(revisions-saved))
