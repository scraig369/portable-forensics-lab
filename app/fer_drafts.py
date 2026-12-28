from app.site_config import SITE
"""Versioned FER Word drafts and manager review of the exact uploaded version."""
from hashlib import sha256
from hmac import compare_digest
from io import BytesIO
from pathlib import PurePath
from urllib.parse import quote
from zipfile import ZipFile, BadZipFile
from xml.etree import ElementTree
from PIL import Image, UnidentifiedImageError

from fastapi import HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from starlette.datastructures import UploadFile

from app.main import app, DB, audit, auth, form, get_case, render, redirect, required, utc, EASTERN, person_name
from app.models import Agency, CaseProfile, Evidence, EvidenceIntake, Acquisition, Examination, Lookup, ForensicReport, ForensicReportItem, ForensicReportVersion, ForensicReportReview, ForensicReportContent, ForensicReportImage, ForensicReportFinding, ForensicReportFindingImage, BenchNote, BenchNoteRevision, BenchNoteFerMark, User, now
from app.fer_starter import make_starter
from app import fer_starter
from pathlib import Path

MAX_DOCX=20*1024*1024
MAX_EXPANDED=80*1024*1024
SECTIONS=('summary','methods','findings','conclusions','references')

def editable(report,case,u):
    if u.id!=report.author_id and u.role!='manager':raise HTTPException(403,'Report author or Lab Manager required')
    if report.status=='Awaiting QA':raise HTTPException(409,'Manager review is pending')
    if case.status not in ('Active','On Hold','Awaiting Pickup'):raise HTTPException(409,'Case is not open for draft updates')

def report_content(db,rid):
    row=db.get(ForensicReportContent,rid,with_for_update=True)
    if row is None:
        row=ForensicReportContent(report_id=rid,sections={});db.add(row);db.flush()
    return row

def report_images(db,rid):
    return db.scalars(select(ForensicReportImage).where(ForensicReportImage.report_id==rid).order_by(ForensicReportImage.created,ForensicReportImage.id)).all()

def findings_for(db,rid):
    return db.scalars(select(ForensicReportFinding).where(ForensicReportFinding.report_id==rid).order_by(ForensicReportFinding.position)).all()


def docx_valid(data):
    try:
        with ZipFile(BytesIO(data)) as archive:
            names=archive.namelist()
            if len(names)>1000 or sum(info.file_size for info in archive.infolist())>MAX_EXPANDED:
                raise ValueError()
            if not {'[Content_Types].xml','word/document.xml','_rels/.rels'}.issubset(names):
                raise ValueError()
            for info in archive.infolist():
                name=info.filename
                if info.flag_bits & 1 or name.startswith('/') or '\\' in name or any(part in ('..','.') for part in name.split('/')):
                    raise ValueError()
                if name.lower().endswith(('.bin','.exe','.js','.vba')) or 'vbaProject' in name:
                    raise ValueError()
            roots={'[Content_Types].xml':'{http://schemas.openxmlformats.org/package/2006/content-types}Types',
                   '_rels/.rels':'{http://schemas.openxmlformats.org/package/2006/relationships}Relationships',
                   'word/document.xml':'{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document'}
            for name,expected in roots.items():
                if ElementTree.fromstring(archive.read(name)).tag!=expected:raise ValueError()
            if archive.testzip() is not None:raise ValueError()
    except (BadZipFile,ValueError,RuntimeError,KeyError,OSError,ElementTree.ParseError) as error:
        raise HTTPException(400,'Upload a valid, unencrypted DOCX without active or embedded program content') from error


def target(db,rid):
    report=db.get(ForensicReport,rid,with_for_update=True)
    if not report:raise HTTPException(404,'FER not found')
    case=get_case(db,report.case_id)
    return report,case


def latest(db,rid):
    return db.scalar(select(ForensicReportVersion).where(ForensicReportVersion.report_id==rid).order_by(ForensicReportVersion.number.desc()).limit(1))


def build_report_doc(db,report,case):
    rid=report.id
    ids=db.scalars(select(ForensicReportItem.evidence_id).where(ForensicReportItem.report_id==rid)).all()
    items=db.scalars(select(Evidence).where(Evidence.case_id==case.id,Evidence.id.in_(ids)).order_by(Evidence.item_number)).all()
    if len(items)!=len(ids):raise HTTPException(409,'Report evidence selection changed; review required')
    lookups={x.id:x.label for x in db.scalars(select(Lookup)).all()}
    def date(value):return utc(value).astimezone(EASTERN).strftime('%m/%d/%Y %H:%M '+SITE['timezone_label']) if value else 'Not recorded'
    rows=[]
    for item in items:
        intake=db.get(EvidenceIntake,item.id)
        attempts=db.scalars(select(Acquisition).where(Acquisition.evidence_id==item.id).order_by(Acquisition.started)).all()
        exams=db.scalars(select(Examination).where(Examination.evidence_id==item.id).order_by(Examination.started)).all()
        rows.append(dict(number=item.item_number,description=item.description,received=date(item.received),type=lookups.get(item.type_id,'Not recorded'),
            condition=intake.condition if intake else None,legal=intake.legal_process if intake else None,
            service=lookups.get(intake.service_id,'Not recorded') if intake else None,
            acquisitions=[dict(tool=lookups.get(a.tool_id,'Not recorded'),version=a.tool_version,type=lookups.get(a.type_id,'Not recorded'),
                               result=a.result,started=date(a.started),completed=date(a.completed)) for a in attempts],
            examinations=[dict(tool=e.tool,version=e.tool_version,outcome=e.outcome,started=date(e.started),completed=date(e.completed)) for e in exams]))
    agency=db.get(Agency,case.agency_id);profile=db.get(CaseProfile,case.id)
    authorities={row['legal'] for row in rows if row['legal']}
    authority=next(iter(authorities)) if len(authorities)==1 else 'See item-specific legal process' if authorities else None
    pictures=[]
    numbers={item.id:item.item_number for item in items}
    for picture in report_images(db,rid):
        if picture.evidence_id not in numbers:raise HTTPException(409,'Report image evidence changed')
        if sha256(picture.content).hexdigest()!=picture.sha256:raise HTTPException(409,'Report image integrity check failed')
        pictures.append(dict(number=numbers[picture.evidence_id],caption=picture.caption,content=picture.content))
    content=db.get(ForensicReportContent,rid)
    imported=[]
    for finding in findings_for(db,rid):
        if finding.evidence_id not in numbers:raise HTTPException(409,'FER finding evidence changed')
        copies=[]
        for picture in db.scalars(select(ForensicReportFindingImage).where(ForensicReportFindingImage.finding_id==finding.id).order_by(ForensicReportFindingImage.position)):
            if not compare_digest(sha256(picture.content).hexdigest(),picture.sha256):raise HTTPException(409,'FER finding screenshot integrity check failed')
            copies.append(dict(content=picture.content,filename=picture.filename))
        imported.append(dict(number=numbers[finding.evidence_id],text=finding.source_text,
                             revision=finding.source_revision,explanation=finding.explanation,images=copies))
    doc=make_starter(dict(title=report.title,incident=case.incident_number,case_name=case.name,
        agency=agency.name if agency else None,aoj=case.aoj,fpr=case.fpr,
        investigator=(profile.data or {}).get('investigator') if profile else None,
        examiner=person_name(db.get(User,report.author_id)),received=date(case.received),authority=authority,items=rows,
        sections=content.sections if content else {},images=pictures,findings=imported))
    return doc,ids

@app.post('/reports/fer/{rid}/starter')
async def download_starter(request:Request,rid:str):
    with DB() as db:
        u,s=auth(db,request);await form(request,s);report,case=target(db,rid)
        if u.id!=report.author_id and u.role!='manager':raise HTTPException(403,'Report author or Lab Manager required')
        if report.status=='Awaiting QA':raise HTTPException(409,'Manager review is pending')
        doc,ids=build_report_doc(db,report,case)
        audit(db,u,'fer_starter_generated','forensic_report',rid,{'case_id':case.id,'item_ids':ids,
            'sha256':sha256(doc).hexdigest(),'generator_sha256':sha256(Path(fer_starter.__file__).read_bytes()).hexdigest()})
        db.commit()
        filename='FER_DRAFT_'+''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in case.incident_number)[:60]+'.docx'
        return Response(doc,media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                        headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(filename,safe='')})


@app.post('/cases/{cid}/reports/fer')
async def create_fer(request:Request,cid:str):
    with DB() as db:
        u,s=auth(db,request);fields=await form(request,s);case=get_case(db,cid)
        if case.status not in ('Active','On Hold','Awaiting Pickup'):raise HTTPException(409,'Case is not open for a new report')
        title=required(fields,'title',200)
        chosen=fields.getlist('evidence_id')
        if not 1<=len(chosen)<=20 or len(set(chosen))!=len(chosen):raise HTTPException(400,'Select 1–20 distinct evidence items')
        items=db.scalars(select(Evidence).where(Evidence.case_id==cid,Evidence.id.in_(chosen))).all()
        if len(items)!=len(chosen):raise HTTPException(400,'Every selected item must belong to this case')
        report=ForensicReport(case_id=cid,author_id=u.id,title=title)
        db.add(report);db.flush()
        db.add_all(ForensicReportItem(report_id=report.id,evidence_id=eid) for eid in chosen)
        db.add(ForensicReportContent(report_id=report.id,sections={}))
        audit(db,u,'fer_draft_created','forensic_report',report.id,{'case_id':cid,'item_ids':chosen})
        db.commit();return redirect('/reports/fer/'+report.id)


@app.get('/reports/fer/{rid}')
def fer_page(request:Request,rid:str):
    with DB() as db:
        u,s=auth(db,request);report,case=target(db,rid)
        if u.id!=report.author_id and u.role!='manager':raise HTTPException(403,'Report author or Lab Manager required')
        ids=db.scalars(select(ForensicReportItem.evidence_id).where(ForensicReportItem.report_id==rid)).all()
        items=db.scalars(select(Evidence).where(Evidence.id.in_(ids)).order_by(Evidence.item_number)).all()
        versions=db.scalars(select(ForensicReportVersion).where(ForensicReportVersion.report_id==rid).order_by(ForensicReportVersion.number.desc())).all()
        reviews=db.scalars(select(ForensicReportReview).where(ForensicReportReview.report_id==rid).order_by(ForensicReportReview.at.desc())).all()
        people={x.id:f'{x.first_name} {x.last_name}' for x in db.scalars(select(User)).all()}
        content=db.get(ForensicReportContent,rid)
        chosen={item.id for item in items}
        imported=findings_for(db,rid)
        imported_ids={f.source_note_id for f in imported}
        marked_ids=set(db.scalars(select(BenchNoteFerMark.note_id).join(BenchNote).where(BenchNote.case_id==case.id)).all())
        available=[]
        for note in db.scalars(select(BenchNote).where(BenchNote.case_id==case.id,BenchNote.evidence_id.in_(chosen)).order_by(BenchNote.created)):
            rev=db.scalar(select(BenchNoteRevision).where(BenchNoteRevision.note_id==note.id).order_by(BenchNoteRevision.number.desc()).limit(1))
            if rev and note.id not in imported_ids:available.append(dict(note=note,revision=rev,item=next(x for x in items if x.id==note.evidence_id),marked=note.id in marked_ids))
        available.sort(key=lambda entry:not entry['marked'])
        images_by_finding={f.id:db.scalars(select(ForensicReportFindingImage).where(ForensicReportFindingImage.finding_id==f.id).order_by(ForensicReportFindingImage.position)).all() for f in imported}
        revision_by_note={f.source_note_id:db.scalar(select(func.max(BenchNoteRevision.number)).where(BenchNoteRevision.note_id==f.source_note_id)) for f in imported}
        return render('fer_draft.html',u=u,s=s,active='Reports & Release',r=report,c=case,items=items,
                      content=content,sections=content.sections if content else {},images=report_images(db,rid),
                      findings=imported,available_notes=available,images_by_finding=images_by_finding,
                      revision_by_note=revision_by_note,hash_explanation=lambda value:sha256(value.encode()).hexdigest(),
                      versions=versions,reviews=reviews,version_numbers={v.id:v.number for v in versions},people=people,can_edit=u.id==report.author_id or u.role=='manager')

@app.post('/reports/fer/{rid}/content')
async def save_content(request:Request,rid:str):
    with DB() as db:
        u,s=auth(db,request);fields=await form(request,s);report,case=target(db,rid);editable(report,case,u)
        content=report_content(db,rid)
        if str(fields.get('revision',''))!=str(content.revision):raise HTTPException(409,'Report changed in another window; reload before saving')
        sections={key:str(fields.get(key,(content.sections or {}).get(key,''))).strip() for key in SECTIONS}
        if any(len(value)>40000 for value in sections.values()):raise HTTPException(413,'A report section exceeds 40,000 characters')
        content.sections=sections;content.revision+=1;content.updated=now()
        report.status='Draft';report.updated=now()
        audit(db,u,'fer_content_saved','forensic_report',rid,{'revision':content.revision,'sections':list(sections)})
        db.commit();return redirect('/reports/fer/'+rid)

@app.post('/reports/fer/{rid}/images')
async def add_image(request:Request,rid:str):
    with DB() as db:
        u,s=auth(db,request);report,case=target(db,rid);editable(report,case,u)
        fields=await request.form(max_files=1,max_fields=5)
        if not compare_digest(str(fields.get('csrf','')),s.csrf):raise HTTPException(403,'Invalid request token')
        evidence_id=str(fields.get('evidence_id',''))
        if not db.get(ForensicReportItem,(rid,evidence_id)):raise HTTPException(400,'Select an item in this report')
        caption=str(fields.get('caption','')).strip()
        if not caption or len(caption)>500:raise HTTPException(400,'Describe the screenshot in 1–500 characters')
        upload=fields.get('image')
        if not isinstance(upload,UploadFile):raise HTTPException(400,'Choose an image')
        blob=await upload.read(8*1024*1024+1)
        if len(blob)>8*1024*1024 or not blob:raise HTTPException(413,'Image must be 8 MiB or smaller')
        try:
            im=Image.open(BytesIO(blob));im.verify()
            im=Image.open(BytesIO(blob))
            if im.format not in ('PNG','JPEG') or im.width*im.height>30000000:raise ValueError()
        except (UnidentifiedImageError,ValueError,OSError) as error:
            raise HTTPException(400,'Upload a valid PNG or JPEG image under 30 megapixels') from error
        if db.scalar(select(func.count()).select_from(ForensicReportImage).where(ForensicReportImage.report_id==rid))>=60:
            raise HTTPException(409,'This report has reached the 60 image limit')
        image=ForensicReportImage(report_id=rid,evidence_id=evidence_id,caption=caption,
                                  mime='image/png' if im.format=='PNG' else 'image/jpeg',sha256=sha256(blob).hexdigest(),content=blob)
        db.add(image);report.status='Draft';report.updated=now();db.flush()
        audit(db,u,'fer_image_added','forensic_report',rid,{'image_id':image.id,'evidence_id':evidence_id,'sha256':image.sha256})
        db.commit();return redirect('/reports/fer/'+rid)

@app.get('/reports/fer/{rid}/images/{image_id}')
def get_image(request:Request,rid:str,image_id:str):
    with DB() as db:
        u,s=auth(db,request);report,case=target(db,rid)
        if u.id!=report.author_id and u.role!='manager':raise HTTPException(403,'Report author or Lab Manager required')
        picture=db.get(ForensicReportImage,image_id)
        if not picture or picture.report_id!=rid:raise HTTPException(404,'Report screenshot not found')
        if sha256(picture.content).hexdigest()!=picture.sha256:raise HTTPException(409,'Screenshot integrity check failed')
        return Response(picture.content,media_type=picture.mime,headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})


@app.post('/reports/fer/{rid}/versions')
async def upload_fer(request:Request,rid:str):
    with DB() as db:
        u,s=auth(db,request);report,case=target(db,rid)
        if u.id!=report.author_id and u.role!='manager':raise HTTPException(403,'Report author or Lab Manager required')
        if u.id!=report.author_id and u.role!='manager':raise HTTPException(403,'Report author or Lab Manager required')
        if report.status=='Awaiting QA':raise HTTPException(409,'Manager review is pending; do not replace the submitted draft')
        if case.status not in ('Active','On Hold','Awaiting Pickup'):raise HTTPException(409,'Case is not open for draft updates')
        fields=await request.form(max_files=1,max_fields=2)
        if not compare_digest(str(fields.get('csrf','')),s.csrf):raise HTTPException(403,'Invalid request token')
        upload=fields.get('document')
        if not isinstance(upload,UploadFile) or not upload.filename or not upload.filename.lower().endswith('.docx'):
            raise HTTPException(400,'Choose a DOCX draft')
        name=PurePath(upload.filename.replace('\\','/')).name
        if len(name)>200:raise HTTPException(400,'Filename is too long')
        content=await upload.read(MAX_DOCX+1)
        if not content or len(content)>MAX_DOCX:raise HTTPException(413,'Word draft must be 20 MiB or smaller')
        docx_valid(content)
        previous=latest(db,rid)
        version=ForensicReportVersion(report_id=rid,number=(previous.number+1 if previous else 1),filename=name,
                                      sha256=sha256(content).hexdigest(),size=len(content),content=content,author_id=u.id)
        prior_status=report.status
        db.add(version);report.status='Draft';report.updated=now()
        try:
            db.flush();audit(db,u,'fer_version_uploaded','forensic_report',rid,{'case_id':case.id,'version_id':version.id,'number':version.number,'sha256':version.sha256,'previous_status':prior_status})
            db.commit()
        except IntegrityError:db.rollback();raise HTTPException(409,'Concurrent report version; reload before uploading')
        return redirect('/reports/fer/'+rid)


@app.get('/reports/fer/{rid}/versions/{vid}')
def download_fer(request:Request,rid:str,vid:str):
    with DB() as db:
        u,s=auth(db,request);report,case=target(db,rid)
        if u.id!=report.author_id and u.role!='manager':raise HTTPException(403,'Report author or Lab Manager required')
        version=db.get(ForensicReportVersion,vid)
        if not version or version.report_id!=rid:raise HTTPException(404,'Draft version not found')
        content=version.content
        if len(content)!=version.size or not compare_digest(sha256(content).hexdigest(),version.sha256):
            raise HTTPException(409,'Word draft integrity check failed')
        return Response(content,media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                        headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(version.filename,safe='')})


@app.post('/reports/fer/{rid}/submit')
async def submit_fer(request:Request,rid:str):
    with DB() as db:
        u,s=auth(db,request);await form(request,s);report,case=target(db,rid)
        if report.author_id!=u.id:raise HTTPException(403,'Only the report author submits for QA')
        if report.status!='Draft':raise HTTPException(409,'Save revisions before submitting for QA')
        content=db.get(ForensicReportContent,rid)
        if content and (any((content.sections or {}).values()) or findings_for(db,rid)):
            if not (content.sections or {}).get('methods') or not ((content.sections or {}).get('findings') or findings_for(db,rid)):
                raise HTTPException(409,'Document examination process and findings before QA')
            document,ids=build_report_doc(db,report,case)
            if len(document)>MAX_DOCX:raise HTTPException(413,'Report exceeds 20 MiB; reduce images')
            previous=latest(db,rid)
            version=ForensicReportVersion(report_id=rid,number=previous.number+1 if previous else 1,
                 filename='FER_DRAFT_'+''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in case.incident_number)[:60]+'.docx',
                 sha256=sha256(document).hexdigest(),size=len(document),content=document,author_id=u.id)
            db.add(version);db.flush()
        else:
            version=latest(db,rid)
            if not version:raise HTTPException(409,'Write and save the FER before QA')
        if u.role=='manager':raise HTTPException(409,'Manager-authored reports do not require peer QA')
        report.status='Awaiting QA';report.updated=now()
        audit(db,u,'fer_submitted_for_qa','forensic_report',rid,{'case_id':case.id,'version_id':version.id,'sha256':version.sha256})
        db.commit();return redirect('/reports/fer/'+rid)


@app.post('/reports/fer/{rid}/review')
async def review_fer(request:Request,rid:str):
    with DB() as db:
        u,s=auth(db,request,manager=True);fields=await form(request,s);report,case=target(db,rid)
        if report.author_id==u.id:raise HTTPException(403,'The author cannot review their own FER')
        if report.status!='Awaiting QA':raise HTTPException(409,'No FER is awaiting QA')
        version=latest(db,rid)
        if not version or fields.get('version_id')!=version.id:raise HTTPException(409,'Draft changed; reload before review')
        decision=str(fields.get('decision',''))
        comments=str(fields.get('comments','')).strip()
        if decision not in ('Approved','Corrections Required') or len(comments)>5000 or decision=='Corrections Required' and not comments:
            raise HTTPException(400,'Select a decision and document required corrections')
        review=ForensicReportReview(report_id=rid,version_id=version.id,reviewer_id=u.id,decision=decision,comments=comments or None)
        db.add(review);report.status=decision;report.updated=now()
        audit(db,u,'fer_qa_decided','forensic_report',rid,{'case_id':case.id,'version_id':version.id,'sha256':version.sha256,'decision':decision,'comments':comments})
        db.commit();return redirect('/reports/fer/'+rid)
