"""Authenticated lab-only intake attachments; preserve exact submitted bytes."""
import hashlib, hmac, io, re, warnings
from urllib.parse import unquote
from fastapi import Request, HTTPException
from fastapi.responses import Response, JSONResponse
from sqlalchemy import select, func
from sqlalchemy.exc import SQLAlchemyError
from PIL import Image
from app.models import IntakeAttachment, SubmissionItem, EvidenceSubmission, EvidenceIntake, Case, Agency, Lookup, User, Audit
from app.main import app, DB, auth, audit, render, get_case, person_name, form, required, optional, redirect
from app import storage, retained
from app.report_artifacts import UnsafeArtifact
from app.upload_identity import attachment_id
from starlette.requests import ClientDisconnect
from app.submissions import get_submission, get_draft_item, allowed_case, path

COMMON=['Overall View','Evidence Packaging','Evidence Label','Identification Markings','Visible Damage','Other - Custom Description']
SPECIFIC={'Mobile Phone':['Front','Rear','Left Side','Right Side','Top','Bottom','Device Screen'],'Tablet':['Front','Rear','Left Side','Right Side','Top','Bottom','Device Screen'],'Laptop Computer':['Top','Bottom','Open View','Closed View','Ports'],'Desktop Computer':['Front','Rear','Left Side','Right Side','Ports'],'Hard Disk Drive (HDD)':['Top','Bottom','Connector','Manufacturer Label'],'Solid State Drive (SSD)':['Top','Bottom','Connector','Manufacturer Label'],'USB Flash Drive':['Connector'],'Memory Card':['Front','Rear'],'SIM Card':['Front','Rear'],'DVR / NVR':['Front','Rear','Ports'],'Smartwatch / Wearable':['Front','Rear','Sides','Band']}
DOCS=['Incident Report','Search Warrant','Consent','Other Legal Authority','Other Supporting Documentation']
MAX_PHOTO=10*1024*1024;MAX_DOC=20*1024*1024;MAX_TOTAL=100*1024*1024

def scope(db,cid,sid,iid=None,lock=False):
    c=get_case(db,cid,lock);sub=get_submission(db,cid,sid,lock)
    item=get_draft_item(db,sub,iid) if iid else None
    return c,sub,item

def allowed_item(item):
    if item.fields.get('physical')!='Physical':raise HTTPException(400,'Photos are for physical evidence')

def metadata(db,sid,iid):
    return db.scalars(select(IntakeAttachment).where(IntakeAttachment.submission_id==sid,IntakeAttachment.item_id==iid).order_by(IntakeAttachment.created)).all()

def gallery(db,u,s,c,sub,item,fragment=False):
    if item:allowed_item(item)
    lookup=db.get(Lookup,item.fields.get('type_id')) if item else None
    labels=COMMON+SPECIFIC.get(lookup.label if lookup else '',[]) if item else DOCS
    if lookup and lookup.label in ('Mobile Phone','Tablet') and item.fields.get('tech_protective_case')=='Present':labels+=['Front With Protective Case','Rear With Protective Case','Front Without Protective Case','Rear Without Protective Case','Protective Case']
    url=path(c,sub)+('/items/'+item.id+'/photos' if item else '/documents')
    rows=metadata(db,sub.id,item.id if item else None)
    annotations=photo_annotations(db,sub)[0] if item else {}
    return render('attachment_rows.html' if fragment else 'attachments.html',annotations=annotations,u=u,s=s,active='Cases',c=c,sub=sub,item=item,labels=labels,url=url,rows=rows,actors={x.actor_id:person_name(db.get(User,x.actor_id)) for x in rows},writable=sub.state in ('Draft','Completed') and c.status in ('Active','On Hold'))

@app.get('/cases/{cid}/submissions/{sid}/items/{iid}/photos')
def photos(cid:str,sid:str,iid:str,request:Request,fragment:bool=False):
    with DB() as db:
        u,s=auth(db,request);c,sub,item=scope(db,cid,sid,iid);return gallery(db,u,s,c,sub,item,fragment)
@app.get('/cases/{cid}/submissions/{sid}/documents')
def documents(cid:str,sid:str,request:Request,fragment:bool=False):
    with DB() as db:
        u,s=auth(db,request);c,sub,item=scope(db,cid,sid);return gallery(db,u,s,c,sub,item,fragment)

def header(request,key,limit):
    v=unquote(request.headers.get(key,''),errors='replace').strip()
    if not v or len(v)>limit or any(ord(x)<32 for x in v):raise HTTPException(400,'Invalid attachment metadata')
    return v

def validate_image(data):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error',Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as im:
                if im.format not in ('JPEG','PNG') or im.width*im.height>30_000_000 or getattr(im,'n_frames',1)!=1:raise ValueError()
                fmt=im.format;im.verify()
            with Image.open(io.BytesIO(data)) as im:im.load()
        return 'image/jpeg' if fmt=='JPEG' else 'image/png'
    except (OSError,ValueError,SyntaxError,Image.DecompressionBombError,Image.DecompressionBombWarning):raise HTTPException(400,'Valid single-frame JPEG or PNG required (maximum 30 megapixels)')

def upload_context(db, request, cid, sid, iid, *, lock):
    u, s = auth(db, request, touch=lock)
    token = request.headers.get('x-dfl-csrf', '')
    if not token.isascii() or not hmac.compare_digest(token, s.csrf):
        raise HTTPException(403, 'Invalid request token')
    c, sub, item = scope(db, cid, sid, iid, lock)
    allowed_case(db, c)
    if sub.state not in ('Draft', 'Completed'):
        raise HTTPException(409, 'Submission is not open for attachments')
    if item:
        allowed_item(item)
    return u, c, sub, item


async def upload_bytes(request, limit):
    length = request.headers.get('content-length')
    if length is not None:
        if not re.fullmatch(r'[0-9]{1,18}', length):
            raise HTTPException(400, 'Invalid upload length')
        if int(length) > limit:
            raise HTTPException(413, 'Attachment exceeds size limit')
    data = bytearray()
    try:
        async for chunk in request.stream():
            if len(data) + len(chunk) > limit:
                raise HTTPException(413, 'Attachment exceeds size limit')
            data.extend(chunk)
    except (ClientDisconnect, OSError):
        raise HTTPException(400, 'Upload interrupted before storage') from None
    if not data or (length is not None and len(data) != int(length)):
        raise HTTPException(400, 'Empty or incomplete attachment')
    digest = hashlib.sha256(data).hexdigest()
    expected = request.headers.get('x-dfl-sha256')
    if expected is not None and expected != digest:
        raise HTTPException(422, 'Received bytes differ from the selected attachment')
    return bytes(data), digest


def verified_history(db, cid):
    try:
        retained.check_intake_history(db, case_id=cid)
    except UnsafeArtifact:
        raise HTTPException(409, 'Intake history could not be verified. Preserve the originals for review.') from None


def previous_receipt(db, c, u, ident, detail, data):
    """Never acknowledge a retry solely because a key or a digest matches."""
    prior = db.get(IntakeAttachment, ident)
    events = db.scalars(select(Audit).where(
        Audit.action.in_(('intake_photo_added', 'supporting_document_added')),
        (Audit.detail['upload_id'].as_string() == detail['upload_id']) |
        (Audit.detail['attachment_id'].as_string() == ident)
    ).limit(2)).all()
    if not prior and not events:
        return None
    if (not prior or len(events) != 1 or prior.actor_id != u.id
            or prior.submission_id != detail['submission_id'] or prior.item_id != detail['item_id']
            or events[0].actor_id != u.id or not isinstance(events[0].detail, dict)
            or events[0].detail != dict(detail, attachment_id=ident, relative_path=prior.relative_path)):
        raise HTTPException(409, 'Upload identifier already used. Recheck the gallery before continuing.')
    verified_history(db, c.id)
    if storage.read(db, c, prior) != data:
        raise HTTPException(409, 'The stored attachment does not match this selection.')
    return JSONResponse(dict(id=ident, sha256=prior.sha256, upload_id=detail['upload_id'], replayed=True))


async def save(cid, sid, request, iid=None):
    # Never hold a case row lock or a DB connection while receiving a slow upload.
    # Check authorization and scope again under lock before touching storage.
    with DB() as db:
        upload_context(db, request, cid, sid, iid, lock=False)
    if any(len(request.headers.getlist(key)) > 1 for key in (
            'x-dfl-csrf', 'x-dfl-upload-id', 'x-dfl-sha256', 'x-dfl-description',
            'x-dfl-source', 'x-dfl-filename', 'content-length')):
        raise HTTPException(400, 'Ambiguous attachment headers')
    upload_id = request.headers.get('x-dfl-upload-id')
    try:
        ident = attachment_id(upload_id) if upload_id is not None else None
    except ValueError:
        raise HTTPException(400, 'Invalid upload identifier') from None
    description = header(request, 'x-dfl-description', 200)
    source = header(request, 'x-dfl-source', 30)
    name = header(request, 'x-dfl-filename', 200)
    if source not in (('Camera', 'Upload', 'Clipboard') if iid else ('Approved email', 'Paper scan', 'Other approved source')):
        raise HTTPException(400, 'Invalid attachment source')
    if not iid and description not in DOCS:
        raise HTTPException(400, 'Select a document category')
    data, sha = await upload_bytes(request, MAX_PHOTO if iid else MAX_DOC)
    if iid:
        media = validate_image(data)
    else:
        if not data.startswith(b'%PDF-') or b'%%EOF' not in data[-2048:]:
            raise HTTPException(400, 'PDF document required')
        media = 'application/pdf'
    with DB() as db:
        try:
            u, c, sub, item = upload_context(db, request, cid, sid, iid, lock=True)
            detail = dict(case_id=cid, submission_id=sid, item_number=item.item_number if item else None,
                          item_id=iid, media_type=media, description=description, source=source,
                          original_name=name, sha256=sha, bytes=len(data))
            if upload_id is not None:
                detail['upload_id'] = upload_id
                replay = previous_receipt(db, c, u, ident, detail, data)
                if replay is not None:
                    return replay
            total = db.scalar(select(func.coalesce(func.sum(IntakeAttachment.size), 0))
                              .where(IntakeAttachment.submission_id == sid))
            if total + len(data) > MAX_TOTAL:
                raise HTTPException(413, 'Submission attachment limit (100 MiB) reached')
            random_id, rel = storage.put(db, c, u, item, description, media, data, submission=sub)
            ident = ident or random_id
            a = IntakeAttachment(id=ident, relative_path=rel, submission_id=sid, item_id=iid,
                                 kind='photo' if item else 'document', description=description,
                                 source=source, original_name=name, media_type=media,
                                 sha256=sha, size=len(data), actor_id=u.id)
            db.add(a)
            db.flush()
            sub.revision += 1
            registered = item and item.evidence_id
            audit(db, u, 'intake_photo_added' if item else 'supporting_document_added',
                  'evidence' if registered else 'submission', registered or sid,
                  dict(detail, attachment_id=ident, relative_path=rel))
            db.commit()
            receipt = dict(id=ident, sha256=sha)
            if upload_id is not None:
                receipt['upload_id'] = upload_id
            return JSONResponse(receipt, status_code=201)
        except SQLAlchemyError:
            db.rollback()
            raise HTTPException(503, 'Attachment status uncertain. Check the gallery and retained files before retrying.') from None


@app.post('/cases/{cid}/submissions/{sid}/items/{iid}/photos')
async def add_photo(cid:str,sid:str,iid:str,request:Request):return await save(cid,sid,request,iid)
@app.post('/cases/{cid}/submissions/{sid}/documents')
async def add_document(cid:str,sid:str,request:Request):return await save(cid,sid,request)
@app.get('/cases/{cid}/submissions/{sid}/attachments/{aid}')
def read_attachment(cid:str,sid:str,aid:str,request:Request,view:str=''):
    with DB() as db:
        u,s=auth(db,request);c,sub,_=scope(db,cid,sid);a=db.get(IntakeAttachment,aid)
        if not a or a.submission_id!=sid:raise HTTPException(404,'Attachment not found')
        data=storage.read(db,c,a)
        ext={'image/jpeg':'jpg','image/png':'png','application/pdf':'pdf'}[a.media_type]
        item=db.get(SubmissionItem,a.item_id) if a.item_id else None
        def slug(v):return re.sub(r'[^A-Za-z0-9_-]+','_',str(v))[:60] or 'item'
        filename=slug(c.incident_number)+'_'+(slug(item.item_number) if item else 'submission')+'_'+a.id+'.'+ext
        return Response(data,media_type=a.media_type,headers={'Content-Disposition':('inline' if a.kind=='photo' or view=='inline' else 'attachment')+'; filename="'+filename+'"','Content-Security-Policy':"default-src 'none'"})

@app.get('/evidence-submissions')
@app.get('/submissions')
def queue(request:Request,state:str='Draft'):
    with DB() as db:
        u,s=auth(db,request)
        if state not in ('Draft','Completed','Cancelled','All'):raise HTTPException(400,'Invalid submission status')
        query=select(EvidenceSubmission,Case,Agency).join(Case,Case.id==EvidenceSubmission.case_id).join(Agency,Agency.id==Case.agency_id)
        if state!='All':query=query.where(EvidenceSubmission.state==state)
        rows=db.execute(query.order_by(EvidenceSubmission.created.desc()).limit(200)).all()
        return render('submission_queue.html',u=u,s=s,active='Submissions',rows=rows,state=state,counts={x.id:db.scalar(select(func.count()).select_from(SubmissionItem).where(SubmissionItem.submission_id==x.id)) for x,_,_ in rows})


def photo_annotations(db, sub, focus=None):
    """Replay in the same order as the recovery checks, newest entry first here."""
    events = db.scalars(select(Audit).filter_by(object_type='submission', object_id=sub.id,
                        action='intake_photo_annotated').order_by(Audit.at.desc(), Audit.id.desc())).all()
    if events or focus:
        verified_history(db, sub.case_id)
    latest, history = {}, []
    for event in events:
        detail = event.detail
        if not isinstance(detail, dict) or detail.get('case_id') != sub.case_id:
            raise HTTPException(409, 'Photograph annotations require review.')
        ident = detail['attachment_id']
        if ident not in latest or ident == focus:
            entry = dict(detail, event_id=event.id, at=event.at,
                         actor=person_name(db.get(User, event.actor_id)))
            latest.setdefault(ident, entry)
            if ident == focus:
                history.append(entry)
    return latest, history


def photo_for_correction(db, sub, aid):
    a = db.get(IntakeAttachment, aid)
    if not a or a.submission_id != sub.id or a.kind != 'photo':
        raise HTTPException(404, 'Photograph not found')
    return a


def correction_context(db, u, s, cid, sid, aid, *, lock=False):
    c, sub, _ = scope(db, cid, sid, lock=lock)
    allowed_case(db, c)
    if sub.state not in ('Draft', 'Completed'):
        raise HTTPException(409, 'Submission is not open for annotations')
    photo = photo_for_correction(db, sub, aid)
    latest, history = photo_annotations(db, sub, aid)
    others = [x for x in metadata(db, sid, photo.item_id) if x.id != aid and x.kind == 'photo'
              and not latest.get(x.id, {}).get('superseded_by')]
    return dict(u=u, s=s, active='Cases', c=c, sub=sub, a=photo, others=others, latest=latest,
                item=get_draft_item(db, sub, photo.item_id), current=latest.get(aid, {}), history=history)


def correction_form(context, posted=None, error=None):
    response = render('photo_correction.html', **context, posted=posted,
                      error=error.detail if error else None, stale=bool(error and error.status_code == 409))
    if error:
        response.status_code = error.status_code
    return response


@app.get('/cases/{cid}/submissions/{sid}/attachments/{aid}/correction')
def correction_page(cid: str, sid: str, aid: str, request: Request):
    with DB() as db:
        u, s = auth(db, request)
        return correction_form(correction_context(db, u, s, cid, sid, aid))


@app.post('/cases/{cid}/submissions/{sid}/attachments/{aid}/correction')
async def save_correction(cid: str, sid: str, aid: str, request: Request):
    with DB() as db:
        u, s = auth(db, request)
        f = await form(request, s)
        context = correction_context(db, u, s, cid, sid, aid, lock=True)
        a, c, sub, current = (context[k] for k in ('a', 'c', 'sub', 'current'))
        try:
            if f.get('event_id', '') != current.get('event_id', ''):
                raise HTTPException(409, 'Another annotation was saved. Copy your text and reopen the latest version.')
            description = required(f, 'description', 200)
            reason = required(f, 'reason', 1000)
            replacement = optional(f, 'superseded_by', 36)
            target = None
            if replacement:
                target = photo_for_correction(db, sub, replacement)
                if target not in context['others']:
                    raise HTTPException(400, 'Choose a different, active photograph of the same item.')
            # Read both originals before attesting to their hashes. Corrections
            # never modify files, attachment rows, prior events or signed custody.
            storage.read(db, c, a)
            if target:
                storage.read(db, c, target)
        except HTTPException as exc:
            if exc.status_code in (400, 409, 503):
                return correction_form(context, f, exc)
            raise
        detail = dict(case_id=cid, attachment_id=aid, item_id=a.item_id, sha256=a.sha256,
                      previous_event_id=current.get('event_id'), original_description=a.description,
                      previous_description=current.get('description', a.description), description=description,
                      previous_superseded_by=current.get('superseded_by'), superseded_by=replacement,
                      replacement_sha256=target.sha256 if target else None, reason=reason)
        try:
            audit(db, u, 'intake_photo_annotated', 'submission', sid, detail)
            db.flush()
            # Validate the persisted ordering before commit, including a clock
            # regression which would hide the new entry behind a previous entry.
            verified_history(db, cid)
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            raise HTTPException(503, 'Annotation status uncertain. Check the history before retrying.') from None
        return redirect(path(c, sub) + '/items/' + a.item_id + '/photos')
