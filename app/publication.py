from app.site_config import SITE, LOGO
"""In-app reports. Legacy drafts remain available with their original history."""
from copy import deepcopy
from hashlib import sha256
from html import escape
from hmac import compare_digest
from io import BytesIO
from pathlib import Path
from datetime import datetime
import json
import os
import time
from uuid import uuid4
from fastapi import Request, HTTPException
from fastapi.responses import Response, JSONResponse
from sqlalchemy import select, func
from sqlalchemy.orm.exc import StaleDataError
from PIL import Image, ImageOps
import pypdfium2
from app.main import app, auth, DB, render, form, redirect, get_case, audit, person_name, EASTERN, utc
from app.models import (Case, Publication, Edition, ProfileRevision, Illustration, User, CaseProfile, Agency, Evidence,
    EvidenceIntake, Lookup, Acquisition, AcquisitionActivity, Examination, Component, BenchNote, BenchNoteRevision,
    BenchNoteImage, BenchNoteFerMark, IntakeAttachment, SubmissionItem, CaseStorage, ForensicReport, ForensicReportContent,
    ForensicReportItem, ForensicReportFinding, ForensicReportFindingImage, ForensicReportImage, Audit, uid, now)
from app import storage, report_equipment, report_artifacts, fer_selection
from app.fer_markup import clean_html
from app.fer_composition import plain_text
from app.publication_output import generate, custom_methods, ARIAL, exam_dates

GLOSSARY='2_Admin_Documents/3_Glossary/Glossary - Forensic Reports.pdf'
CV='2_Admin_Documents/4_Examiner_CV/'
DESIGNATIONS=['Evidence Located','No Relevant Evidence Located','Not Examined','Unable to Process','Inconclusive']
PROFILE=['credentials','affiliation','address','city_state_zip','signature_identification']
FLAGS=['Tool supplied a hash','Extraction transferred to evidence storage','Separate working copy created',
       'Initial verification performed','Hashbro used','Computed SHA-256 matched the tool hash',
       'Evidentiary and working copy hashes matched','Hash report included in acquisitions folder',
       'Post-examination verification performed','Post-examination hash matched the initial hash']
LAB_INTRO = (f"The forensic examination was conducted at {SITE['name']}. "
             'The tools, techniques, and verification procedures employed during this examination are documented in the applicable sections of this report.')


def prepare_intro(data):
    if 'lab_intro' in data:
        return data
    draft = dict(data)
    # Reuse the introduction previously entered manually or by the old button.
    for key in ('methods', 'summary'):
        value = draft.get(key, '')
        text = plain_text(value).strip()
        for intro in (LAB_INTRO, LAB_INTRO.replace('employed during', 'used during')):
            paragraph = '<p>'+intro+'</p>'
            if text == intro or value.endswith(paragraph):
                draft['lab_intro'] = value if text == intro else paragraph
                draft[key] = '' if text == intro else value[:-len(paragraph)]
                return draft
    draft['lab_intro'] = '<p>'+LAB_INTRO+'</p>'
    return draft


SECTIONS=['summary','methods','conclusions','limitations','references']
def check(ok,message='Report changed. Reload before continuing.',code=409):
    if not ok: raise HTTPException(code,message)

def digest(blob): return sha256(blob).hexdigest()

def verified(blob,expected):
    check(blob and digest(blob)==expected,'File integrity check failed')
    return blob


def verify_history(db, report, versions=()):
    """Check this locked report before using a frozen revision or advancing it."""
    from app.readiness import check_reports
    try:
        check_reports(db, report_id=report.id)
        fer_selection.validate_selections(db,report.id)
    except RuntimeError:
        raise HTTPException(409, 'Report history could not be verified. Preserve the records for review.') from None
    for version in versions:
        verified(version.pdf, version.digest)
        if version.word_digest is not None or version.word is not None:
            verified(version.word, version.word_digest)


def date(t): return utc(t).astimezone(EASTERN).strftime('%m/%d/%Y %H:%M '+SITE['timezone_label']) if t else ''

def latest_profile(db,user):
    return db.scalar(select(ProfileRevision).where(ProfileRevision.user_id==user.id).order_by(ProfileRevision.at.desc()).limit(1))

def identity(user,profile):
    return dict(profile.fields if profile else {},name=(user.rank+' '+person_name(user)).strip(),
                department=user.department,email=user.email,badge=user.badge,version=profile.id if profile else None,
                cv_sha256=profile.digest if profile else None)

@app.get('/report-profile')
def profile_page(request:Request, account:str=''):
    with DB() as db:
        u,s=auth(db,request)
        user=db.get(User,account) if account and u.role=='manager' else u
        check(user,'Account unavailable',404)
        return profile_form(db,u,s,user)


def profile_form(db,u,s,user,values=None,error='',previous=None,status=200):
    history=db.scalars(select(ProfileRevision).where(ProfileRevision.user_id==user.id).order_by(ProfileRevision.at.desc())).all()
    info=identity(user,history[0] if history else None)
    if values is not None:
        info.update(values)
        info['version']=previous
    response=render('report_profile.html',u=u,s=s,active='Examiner profile',author=user,
        accounts=db.scalars(select(User)).all() if u.role=='manager' else [],history=history,keys=PROFILE,
        info=info,error=error)
    response.status_code=status
    response.headers['Cache-Control']='no-store'
    return response


@app.post('/report-profile')
async def update_profile(request:Request):
    with DB() as db:
        u,s=auth(db,request)
        f=await request.form(max_files=1,max_fields=10)
        check(compare_digest(f.get('csrf',''),s.csrf),'Invalid request token',403)
        user=db.get(User,f.get('account'),with_for_update=True)
        check(user and (user.id==u.id or u.role=='manager'),'Profile access denied',403)
        prior=latest_profile(db,user)
        previous=f.get('previous','')
        fields={k:f.get(k,'').strip() for k in PROFILE}
        badge=f.get('badge',user.badge or '').strip()
        def invalid(message,status=400):
            return profile_form(db,u,s,user,dict(fields,badge=badge),message,previous,status)
        if previous!=(prior.id if prior else ''):
            return invalid('A newer version exists. Copy your edits before reloading the latest profile.',409)
        if len(badge)>40:return invalid('Use up to 40 characters for the badge number.')
        if any(len(v)>150 for v in fields.values()):return invalid('Use up to 150 characters per field.')
        cv=prior.cv if prior else None
        if getattr(f.get('cv'),'filename',None):
            cv=await f['cv'].read(10485761)
            if not cv.startswith(b'%PDF-'):
                return invalid('The CV must be a PDF. In Word, choose File → Save As → PDF, then select the PDF here.')
            if len(cv)>10485760:return invalid('The PDF exceeds 10 MiB. Select a smaller PDF.')
            try:
                with pypdfium2.PdfDocument(cv) as doc:
                    if not len(doc):return invalid('The PDF has no pages. Select another PDF.')
            except pypdfium2.PdfiumError:
                return invalid('Cannot read this PDF. Select a valid PDF without password protection.')
        elif cv: verified(cv,prior.digest)
        user.badge=badge or None
        p=ProfileRevision(user_id=user.id,fields=dict(fields,badge=user.badge),cv=cv,digest=digest(cv) if cv else None)
        db.add(p);db.flush()
        audit(db,u,'report_profile_saved','user',user.id,{'version':p.id,'cv':p.digest})
        db.commit()
        return redirect('/report-profile?account='+user.id)

@app.get('/report-profile/{pid}/cv')
def get_cv(request:Request,pid:str):
    with DB() as db:
        u,s=auth(db,request)
        p=db.get(ProfileRevision,pid)
        check(p and (p.user_id==u.id or u.role=='manager') and p.digest,'CV unavailable',404)
        return Response(verified(p.cv,p.digest),media_type='application/pdf')

def photo(db,r,eid,blob,expected,caption):
    check(eid in r.scope,'Image out of scope')
    image=Illustration(id=uid(),report_id=r.id,evidence_id=eid,content=verified(blob,expected),digest=expected)
    db.add(image)
    return dict(id=image.id,caption=caption,sha256=expected,classification='ordinary',omit=False)

def records(db,r,c):
    from app.intake import technical_keys,MOBILE_TYPES,COMPUTER_TYPES,DIGITAL
    label={x.id:x.label for x in db.scalars(select(Lookup))}
    agency=db.get(Agency,c.agency_id)
    cp=db.get(CaseProfile,c.id)
    out=dict(incident=c.incident_number,case_name=c.name,aoj=c.aoj,agency=agency.name,fpr=c.fpr,
        requested=(cp.data or {}).get('investigator') if cp else '',items=[],attempts=[],software=[],hardware=[])
    for eid in r.scope:
        e=db.get(Evidence,eid)
        check(e and e.case_id==c.id,'Item outside case')
        kind=label[e.type_id]
        i=db.get(EvidenceIntake,eid)
        facts={'Type':kind,'Received':date(e.received)}
        if i:
            facts.update({'Service':label.get(i.service_id),'Authority':i.legal_process,'Power':i.power,
                'Condition':i.condition,'Photographed':i.photographed})
            for k,v in technical_keys(kind,i.physical).items():
                if kind in MOBILE_TYPES and k in ('wifi_mac','bluetooth_mac'):continue
                if i.technical.get(k) and k!='technical_notes':facts[v]=i.technical[k]
        extras=(['SIM type','Aliases'] if kind in MOBILE_TYPES else ['MAC addresses','Hardware'] if kind in COMPUTER_TYPES
            else ['Source','Format','Size','Account','Date range','Hashes'] if kind in DIGITAL or 'Video' in kind or (i and not i.physical)
            else ['Firmware','Identifiers','Connectivity','MAC addresses','Storage','Associated accounts'])
        for drive in db.scalars(select(Component).where(Component.evidence_id==eid).order_by(Component.sub_id)):
            facts['Component '+drive.sub_id]=' · '.join(str(x) for x in (drive.kind,drive.designation,drive.capacity,drive.unit) if x is not None)
        for event in db.scalars(select(AcquisitionActivity).where(AcquisitionActivity.evidence_id==eid,
                AcquisitionActivity.acquisition_id.is_(None)).order_by(AcquisitionActivity.at)):
            facts[event.kind+' '+date(event.at)+' '+str(len(facts))]=' · '.join(filter(None,[event.details.get('tool'),event.details.get('technique'),event.details.get('outcome')]))
        photos=db.scalars(select(IntakeAttachment).join(SubmissionItem,SubmissionItem.id==IntakeAttachment.item_id)
            .where(SubmissionItem.evidence_id==eid,IntakeAttachment.kind=='photo').order_by(IntakeAttachment.created)).all()
        out['items'].append(dict(id=eid,number=e.item_number,description=e.description,facts=facts,extras=extras,
            photos=[dict(id=x.id,caption=x.description,sha256=x.sha256) for x in photos]))
        for a in db.scalars(select(Acquisition).where(Acquisition.evidence_id==eid).order_by(Acquisition.started)):
            acts=db.scalars(select(AcquisitionActivity).where(AcquisitionActivity.acquisition_id==a.id,
                AcquisitionActivity.evidence_id==eid).order_by(AcquisitionActivity.at)).all()
            events=[x.kind+' — '+x.details['outcome']+' ('+date(x.at)+')' for x in acts]
            flags=[FLAGS[1]] if any(x.kind=='Storage transfer' and x.details['outcome']=='Completed' for x in acts) else []
            for key,num in [('Initial verification',3),('Post-examination verification',8)]:
                if any(x.kind==key and x.details['outcome'] in ('Match','Mismatch') for x in acts):flags.append(FLAGS[num])
            out['attempts'].append(dict(id=a.id,number=e.item_number,tool=label[a.tool_id],version=a.tool_version,
                type=label[a.type_id],result=a.result,started=date(a.started),completed=date(a.completed),events=events,flags=flags))
            out['software'].append([e.item_number,label[a.tool_id],a.tool_version])
            if a.details.get('write_blocker'):out['hardware'].append([e.item_number,a.details['write_blocker']])
        if r.kind=='FER':
            for exam in db.scalars(select(Examination).where(Examination.evidence_id==eid).order_by(Examination.started)):
                if exam.outcome!='Cancelled':
                    out['items'][-1].setdefault('examinations',[]).append(dict(
                        start=utc(exam.started).astimezone(EASTERN).date().isoformat(),
                        end=utc(exam.completed).astimezone(EASTERN).date().isoformat() if exam.completed and exam.outcome=='Completed' else '',
                        outcome=exam.outcome))
                out['software'].append([e.item_number,exam.tool,exam.tool_version])
                if exam.additional_tools:out['software'].append([e.item_number,exam.additional_tools,''])
    return out

def legacy_data(db,r,old):
    content=db.get(ForensicReportContent,old.id)
    sections=content.sections if content else {}
    data={k:'<p>'+escape(v).replace('\n','<br>')+'</p>' for k,v in sections.items() if k in SECTIONS and v}
    blocks=[dict(kind='text',html=escape(sections.get('findings','')))]
    for f in db.scalars(select(ForensicReportFinding).where(ForensicReportFinding.report_id==old.id).order_by(ForensicReportFinding.position)):
        pictures=[photo(db,r,f.evidence_id,p.content,p.sha256,p.filename) for p in db.scalars(select(ForensicReportFindingImage)
            .where(ForensicReportFindingImage.finding_id==f.id).order_by(ForensicReportFindingImage.position))]
        blocks.append(dict(kind='note',id=uid(),note=f.source_note_id,revision=f.source_revision,text=f.source_text,eid=f.evidence_id,
            images=pictures,classification='ordinary'))
        blocks.append(dict(kind='text',html=escape(f.explanation).replace('\n','<br>')))
    for p in db.scalars(select(ForensicReportImage).where(ForensicReportImage.report_id==old.id)):
        blocks.append(dict(kind='image',id=uid(),eid=p.evidence_id,images=[photo(db,r,p.evidence_id,p.content,p.sha256,p.caption)],classification='ordinary'))
    return dict(data,blocks=blocks,legacy=old.id)

@app.post('/cases/{cid}/workspace')
async def create_publication(request:Request,cid:str):
    with DB() as db:
        u,s=auth(db,request); f=await form(request,s)
        c=get_case(db,cid,lock=True)
        check(c.status in ('Active','On Hold','Awaiting Pickup'),'Case closed')
        kind=f.get('kind')
        scope=f.getlist('evidence_id')
        title=f.get('title','').strip() or f'{kind} · {c.incident_number}'
        old=None
        if f.get('legacy'):
            old=db.get(ForensicReport,f['legacy'],with_for_update=True)
            check(old and old.case_id==cid and old.author_id==u.id and old.status!='Awaiting QA','Draft unavailable')
            scope=list(db.scalars(select(ForensicReportItem.evidence_id).where(ForensicReportItem.report_id==old.id)))
            title=old.title;kind='FER'
        check(kind in ('FER','DEPR') and len(title)<=200 and 1<=len(set(scope))==len(scope)<=20,'Choose 1–20 items and a valid report type',400)
        r=Publication(case_id=cid,author_id=u.id,title=title,kind=kind,scope=scope)
        db.add(r);db.flush()
        facts=records(db,r,c)
        content=legacy_data(db,r,old) if old else {'blocks':[]}
        content.setdefault('methods','')
        if kind=='DEPR':
            content['items']={it['id']:dict(designation='',extras={},photos=[dict(x,classification='ordinary',omit=False) for x in it['photos']]) for it in facts['items']}
        if kind=='FER':content=prepare_intro(content)
        r.data=dict(content,facts=facts)
        audit(db,u,'publication_created','publication',r.id,dict(scope=scope,legacy=content.get('legacy')))
        db.commit();return redirect('/workspace/'+r.id)


def access(db,u,rid):
    r=db.get(Publication,rid,with_for_update=True)
    check(r and (r.author_id==u.id or u.role=='manager'),'Report unavailable',404)
    return r,get_case(db,r.case_id)

def notes(db,r):
    scope=(BenchNote.case_id==r.case_id,BenchNote.evidence_id.in_(r.scope))
    marks=set(db.scalars(select(BenchNoteFerMark.note_id).join(BenchNote,BenchNote.id==BenchNoteFerMark.note_id).where(*scope)))
    media={}
    for image in db.scalars(select(BenchNoteImage).join(BenchNote,BenchNote.id==BenchNoteImage.note_id)
                            .where(*scope).order_by(BenchNoteImage.position)):
        media.setdefault(image.note_id,[]).append(image)
    out=[]
    if r.kind=='FER':
        for n in db.scalars(select(BenchNote).where(BenchNote.case_id==r.case_id,BenchNote.evidence_id.in_(r.scope)).order_by(BenchNote.created.desc())):
            rev=db.scalar(select(BenchNoteRevision).where(BenchNoteRevision.note_id==n.id).order_by(BenchNoteRevision.number.desc()).limit(1))
            if rev:
                shots=media.get(n.id,[])
                screens=[dict(id=p.id,position=p.position,filename=p.filename,
                              href=f'/cases/{n.case_id}/bench-notes/{n.id}/images/{p.id}') for p in shots]
                out.append(dict(id=n.id,eid=n.evidence_id,revision=rev.number,text=rev.text,
                                marked=n.id in marks,at=date(n.created),photos=len(shots),
                                screens=screens,source=fer_selection.source_token(n,rev,shots)))
    return sorted(out,key=lambda x:not x['marked'])

def imported(db,r,b,prior):
    check(type(b.get('revision')) is int,'Invalid note revision.',400)
    if prior:
        check('selection' not in prior and 'selection_digest' not in prior,
              'Remove the selected entry and choose the new excerpt explicitly.')
    if 'selection' in b:
        check(not prior and set(b)=={'kind','note','revision','selection'},'Review note selection.',400)
        try:
            note,text,shots=fer_selection.selected(db,r,b['note'],b['revision'],b['selection'],latest=True)
        except RuntimeError:
            raise HTTPException(409,fer_selection.ISSUE) from None
        pics=[dict(photo(db,r,note.evidence_id,p.content,p.sha256,p.filename),
                   classification='unreviewed') for p in shots]
        result=dict(kind='note',id=uid(),note=note.id,eid=note.evidence_id,revision=b['revision'],
                    text=text,images=pics,selection=deepcopy(b['selection']))
        result['selection_digest']=fer_selection.binding(r,result)
        return result
    note=next((n for n in notes(db,r) if n['id']==b.get('note')),None)
    check(note and note['revision']==b.get('revision'),'Source changed. Review the latest revision.')
    if prior:check(prior['note']==note['id'] and prior['eid']==note['eid'])
    pics=[]
    for p in db.scalars(select(BenchNoteImage).where(BenchNoteImage.note_id==note['id']).order_by(BenchNoteImage.position)):
        pic=photo(db,r,note['eid'],p.content,p.sha256,p.filename)
        if prior:
            # Match by position and digest. Two source photos can have identical bytes and different labels.
            previous=prior['images'][len(pics)] if len(pics)<len(prior['images']) else None
            if previous and previous['sha256']==pic['sha256']:
                pic.update({k:previous[k] for k in ('caption','classification','omit','width') if k in previous})
            else:
                pic.update(classification='unreviewed')
        pics.append(pic)
    return dict(kind='note',id=uid(),note=note['id'],eid=note['eid'],revision=note['revision'],text=note['text'],
                images=pics)

def short(v,limit=500):
    check(isinstance(v,str) and len(v)<=limit and '\x00' not in v,'Invalid or oversized field',400)
    return v.strip()

def classify(pic,user):
    level=user.get('classification','unreviewed')
    check(level in ('ordinary','sensitive','csam','unreviewed'),'Invalid designation',400)
    width=user.get('width',pic.get('width'))
    if width is not None:
        check(type(width) is int and width in (50,75,100),'Invalid photo width',400)
        pic=dict(pic,width=width)
    return dict(pic,classification=level,omit=bool(user.get('omit')),caption=short(user.get('caption','')))

def tool_rows(rows):
    check(isinstance(rows,list) and len(rows)<=500,'Invalid equipment list',400)
    result=[]
    seen=set()
    for row in rows:
        kind=row['kind']
        check(kind in ('hardware','software'),'Invalid equipment type',400)
        name=short(row['name'],1000)
        version=short(row['version'],4000)
        details=short(row.get('details',''),2000)
        if not any((name,version,details)):continue
        check(name,'Enter a name for each tool.',400)
        key=report_equipment.key(name)
        check(key not in seen,'Combine duplicate tools on one row before saving.',400)
        seen.add(key)
        result.append(dict(kind=kind,name=name,details=details,version=version))
    return result

def uploaded_photo(db,r,f,eid):
    check(eid in r.scope and getattr(f.get('picture'),'filename',None),'Choose an item and image',400)
    blob=f['picture'].file.read(8388609)
    try:
        with Image.open(BytesIO(blob)) as im:
            check(len(blob)<=8388608 and im.format in ('PNG','JPEG') and im.width*im.height<=30000000,'Choose a PNG or JPEG up to 8 MiB and 30 MP',400)
            im.verify()
        with Image.open(BytesIO(blob)) as im:im.load()
    except (OSError,Image.DecompressionBombError,SyntaxError,ValueError):
        raise HTTPException(400,'Invalid image file')
    pic=photo(db,r,eid,blob,digest(blob),short(f.get('caption','')))
    return dict(kind='image',id=uid(),eid=eid,images=[pic])

def normalize(db,r,raw,upload=None):
    d=deepcopy(r.data)
    if r.kind=='FER':
        d=prepare_intro(d)
        d['lab_intro']=clean_html(short(raw.get('lab_intro',d['lab_intro']),40000))
    for k in SECTIONS:d[k]=clean_html(short(raw.get(k,''),40000))
    if r.kind=='FER' and 'methods' not in raw:
        d['methods']=r.data.get('methods','')
    d['confirmed']=bool(raw.get('confirmed'))
    d['hardware']=short(raw.get('hardware',d.get('hardware','')),4000)
    d['signatures']=short(raw.get('signatures',d.get('signatures','')),4000)
    d['equipment']=tool_rows(raw['equipment'] if 'equipment' in raw else report_equipment.equipment(d))
    previous=d.get('items',{})
    d['items']={}
    for item in d['facts']['items']:
        eid=item['id']; incoming=raw['items'][eid]
        designation=incoming.get('designation','')
        check(designation in DESIGNATIONS+[''],'Invalid finding',400)
        photos=[]
        for p in item['photos']:
            x=incoming.get('photos',{}).get(p['id'])
            if not x:continue
            selected=classify(p,x)
            if r.kind=='FER':
                # A client without placement information used the first photo and attached the rest.
                on_page=x.get('inventory',not photos)
                check(type(on_page) is bool,'Invalid inventory placement',400)
                selected['inventory']=on_page
            photos.append(selected)
        if r.kind=='FER':
            check(sum(p['inventory'] for p in photos)<=4,'Choose up to four inventory photos for item #'+item['number'],400)
        d['items'][eid]=dict(designation=designation,photos=photos,extras={k:short(incoming['extras'].get(k,'')) for k in item['extras']})
        if r.kind=='FER':
            stamp=short(incoming.get('authority_date',previous.get(eid,{}).get('authority_date','')),10)
            if stamp:
                try:valid=datetime.strptime(stamp,'%Y-%m-%d').date().isoformat()==stamp
                except ValueError:valid=False
                check(valid,'Check the date of search authority for item #'+item['number'],400)
                d['items'][eid]['authority_date']=stamp
    d['attempts']={}
    for a in d['facts']['attempts']:
        v=raw['attempts'][a['id']]
        d['attempts'][a['id']]=dict(include=bool(v['include']),flags=[x for x in FLAGS if x in v['flags']],
            workstation=short(v['workstation'],10),narrative=short(v['narrative'],10000))
    prior={b['id']:b for b in d['blocks'] if 'id' in b}
    blocks=[];seen=set()
    check(isinstance(raw['blocks'],list) and len(raw['blocks'])<=300,'Too many narrative blocks',400)
    for b in raw['blocks']:
        if b['kind']=='text':
            block=dict(kind='text',html=clean_html(b['html']))
        elif b['kind']=='upload':
            check(upload is not None,'Missing photo',400)
            block=uploaded_photo(db,r,upload,b['eid'])
            upload=None
        elif b['kind']=='insert':
            check(r.kind=='FER')
            block=imported(db,r,b,None)
        else:
            block=prior.pop(b['id'])
            check(b['kind']==block['kind'])
            block.pop('classification',None)
            block['images']=[classify(p,b['images'][p['id']]) for p in block['images']]
            if b.get('refresh') and block['kind']=='note':
                block=imported(db,r,dict(note=block['note'],revision=b['refresh']),block)
        if 'note' in block:
            check(block['note'] not in seen,'Note already included')
            seen.add(block['note'])
        blocks.append(block)
    check(upload is None,'Choose a position for the photo',400)
    d['blocks']=blocks
    if any('selection' in block or 'selection_digest' in block for block in blocks):
        db.flush()
        try:
            fer_selection.validate_snapshot(db,r,d)
        except RuntimeError:
            raise HTTPException(409,fer_selection.ISSUE) from None
    for entry in d.get('files',[]):
        label=raw.get('distribution',{}).get(entry['path'],'Lab only')
        check(label in ('Lab only','Investigator','Discovery','Both'),'Invalid file selection',400)
        entry['audience']=label
    return d

def sync_folder(folder):
    fd=os.open(folder,os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify_artifact(path,expected):
    # Concurrent exclusive publishers can briefly have two names for the
    # winning inode. Allow the writer to finish unlinking its temporary name.
    for delay in (0, .005, .02, .05):
        if delay:
            time.sleep(delay)
        if path.lstat().st_nlink == 1:
            break
    try:
        actual=report_artifacts.hash_file(path)
    except report_artifacts.UnsafeArtifact as exc:
        raise HTTPException(409,str(exc)) from None
    check(actual==expected,'Report file integrity check failed. Preserve the existing file for review.')


def publish_artifact(target,blob):
    """Publish a verified file exclusively. Matching prior output is safe to retry."""
    expected=digest(blob)
    try:
        verify_artifact(target,expected)
    except FileNotFoundError:
        temp=target.with_name('.report-'+uuid4().hex+'.partial')
        stream=temp.open('xb')
        try:
            with stream:
                if stream.write(blob)!=len(blob):
                    raise OSError('Incomplete report write')
                stream.flush()
                os.fsync(stream.fileno())
            verify_artifact(temp,expected)
            try:
                os.link(temp,target)
            except FileExistsError:
                # Another writer may have won. Never replace their file.
                pass
        finally:
            temp.unlink(missing_ok=True)
    sync_folder(target.parent)
    verify_artifact(target,expected)


def storage_operation(fn):
    from functools import wraps
    @wraps(fn)
    def guarded(*args,**kwargs):
        try:
            return fn(*args,**kwargs)
        except OSError:
            raise HTTPException(503,'Report storage unavailable. Check storage and retry the same revision. Existing files are preserved.') from None
    return guarded


@storage_operation
def package(db,r,c,u,d):
    folder=storage.case_folder(db,c,u)
    check('a_1_template' not in folder.parts,'Master template is excluded')
    user=db.get(User,r.author_id);prof=latest_profile(db,user)
    d['author']=identity(user,prof)
    if r.kind=='FER' and prof and prof.digest:
        path=CV+'CV-'+prof.digest+'.pdf'
        target=storage.safe_path(folder,path)
        publish_artifact(target,verified(prof.cv,prof.digest))
        d['cv']=path
    try:
        from app.retained import check_inventory
        paths=report_artifacts.scan(folder,inventory=True)
        check_inventory(db,c.id,paths)
    except report_artifacts.UnsafeArtifact as exc:
        raise HTTPException(409,str(exc)) from None
    d['files']=paths
    d['glossary']=GLOSSARY if any(x['path']==GLOSSARY for x in paths) else None

@storage_operation
def publish_group(db,c,u,r,current,group):
    folder=storage.case_folder(db,c,u)
    check('a_1_template' not in folder.parts,'Master template excluded')
    outputs=[]
    for v in current:
        if v.id not in group:
            continue
        stem,manifest=report_artifacts.describe(r,v)
        for suffix,blob in [('pdf',v.pdf),('json',manifest)]:
            target=storage.safe_path(folder,stem+'.'+suffix)
            publish_artifact(target,blob)
            outputs.append((target,digest(blob)))
    # Recheck the complete group before advancing the database state.
    for target,expected in outputs:
        verify_artifact(target,expected)


def render_files(db,r,c,d,variant,draft=True):
    try:
        fer_selection.validate_snapshot(db,r,d)
    except RuntimeError:
        raise HTTPException(409,fer_selection.ISSUE) from None
    media={}
    pics=[p for b in d['blocks'] for p in b.get('images',[])]
    intake=[p for v in d['items'].values() for p in v['photos']]
    for p in pics+intake:
        if variant=='sanitized' and (p['omit'] or p['classification']!='ordinary'):continue
        if p in pics:
            im=db.get(Illustration,p['id'])
            check(im and im.report_id==r.id and im.evidence_id in r.scope)
            blob=im.content
        else:
            im=db.get(IntakeAttachment,p['id'])
            check(im and db.get(SubmissionItem,im.item_id).evidence_id in r.scope)
            blob=storage.read(db,c,im)
        media[p['id']]=verified(blob,p['sha256'])
    return generate(d,r.kind,media,variant,draft)

@app.get('/workspace/{rid}')
def workspace(request:Request,rid:str):
    with DB() as db:
        u,s=auth(db,request);r,c=access(db,u,rid)
        return workspace_page(db,u,s,r,c)


def workspace_page(db,u,s,r,c,retry=None,error=''):
    rid=r.id
    editions=db.scalars(select(Edition).where(Edition.report_id==rid).order_by(Edition.revision.desc())).all()
    events=db.scalars(select(Audit).where(Audit.object_id==rid,Audit.object_type=='publication').order_by(Audit.at.desc())).all()
    retire_allowed=u.role=='manager' and r.status=='Draft' and not editions and c.status in ('Active','On Hold','Awaiting Pickup')
    editing=u.id==r.author_id and r.status in ('Draft','Corrections Required')
    view=prepare_intro(r.data) if editing and r.kind=='FER' else r.data
    response=render('publication.html',delivery_time=now().astimezone(EASTERN),retry=retry or {},delivery_error=error,u=u,s=s,r=r,c=c,active='Reports & Release',d=view,equipment=report_equipment.equipment(r.data) if editing else [],
        legacy_methods=custom_methods(view),choices=DESIGNATIONS,flags=FLAGS,editing=editing,retire_allowed=retire_allowed,editions=editions,events=events,
        options=notes(db,r) if editing else [],arial=ARIAL,
        dates=exam_dates(r.data["facts"]["items"]) if editing and r.kind=="FER" else None)

    response.headers['Cache-Control']='no-store'
    if error:response.status_code=400
    return response


def delivery_time(f,clock):
    raw=f.get('delivered') if 'day' not in f else f"{f.get('day')}T{f.get('hour')}:{f.get('minute')}"
    try:
        local=datetime.strptime(raw,'%Y-%m-%dT%H:%M')
        if local.isoformat(timespec='minutes')!=raw:raise ValueError
    except (TypeError,ValueError):
        raise ValueError('Enter a complete date and time in lab time.')
    try:
        choices={}
        for fold in (0,1):
            candidate=local.replace(tzinfo=EASTERN,fold=fold)
            instant=candidate.astimezone(clock.tzinfo)
            if instant.astimezone(EASTERN).replace(tzinfo=None)==local:
                if not fold or candidate.utcoffset()!=local.replace(tzinfo=EASTERN,fold=0).utcoffset():
                    choices['Second' if fold else 'First']=candidate
    except OverflowError:
        raise ValueError('Check the delivery year.')
    if not choices:raise ValueError('This time does not exist in lab time because the clocks moved forward.')
    if len(choices)>1 and f.get('zone') not in choices:
        raise ValueError('This hour occurs twice. Select First or Second to identify the occurrence.')
    at=choices[f.get('zone')] if len(choices)>1 else next(iter(choices.values()))
    if at>clock:
        raise ValueError('Delivery cannot be in the future. Current server time is '+date(clock)+'.')
    return at


@app.get('/workspace/{rid}/intake/{iid}')
def intake_thumbnail(request:Request,rid:str,iid:str):
    with DB() as db:
        u,s=auth(db,request)
        r=db.get(Publication,rid)
        check(r and r.author_id==u.id and r.kind=='FER' and r.status in ('Draft','Corrections Required'),'Image unavailable',404)
        match=next(((it['id'],p) for it in r.data['facts']['items'] if it['id'] in r.scope
                    for p in it['photos'] if p['id']==iid),None)
        check(match,'Image unavailable',404)
        entry=db.get(IntakeAttachment,iid)
        item=db.get(SubmissionItem,entry.item_id) if entry and entry.kind=='photo' else None
        check(item and item.evidence_id==match[0] and db.get(Evidence,item.evidence_id).case_id==r.case_id,'Image unavailable',404)
        data=verified(storage.read(db,get_case(db,r.case_id),entry),match[1]['sha256'])
    out=BytesIO()
    with Image.open(BytesIO(data)) as original:
        original.thumbnail((420,320))
        preview=ImageOps.exif_transpose(original).convert('RGB')
        preview.info.clear()
        preview.save(out,'PNG')
    return Response(out.getvalue(),media_type='image/png',headers={'Cache-Control':'private, no-store'})

@app.get('/workspace/{rid}/image/{iid}')
def display_image(request:Request,rid:str,iid:str):
    with DB() as db:
        u,s=auth(db,request);r,c=access(db,u,rid)
        pic=db.get(Illustration,iid)
        check(pic and pic.report_id==rid,'Image unavailable',404)
        data=verified(pic.content,pic.digest)
        return Response(data,media_type='image/png' if data.startswith(b'\x89PNG') else 'image/jpeg')

@app.get('/workspace/{rid}/edition/{vid}/{fmt}')
def edition_file(request:Request,rid:str,vid:str,fmt:str):
    with DB() as db:
        u,s=auth(db,request);r,c=access(db,u,rid)
        v=db.get(Edition,vid)
        check(v and v.report_id==rid,'Version unavailable',404)
        verify_history(db,r)
        if fmt=='pdf':body=verified(v.pdf,v.digest);mime='application/pdf'
        elif fmt=='docx' and v.word:body=verified(v.word,v.word_digest);mime='application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        elif fmt=='json':
            body=json.dumps(dict(id=v.id,revision=v.revision,variant=v.variant,pdf=v.digest,word=v.word_digest,
                files=v.snapshot.get('files',[]) if v.variant=='original' else []),indent=2).encode()
            mime='application/json'
        else:raise HTTPException(404)
        audit(db,u,'publication_download','publication',rid,dict(edition=v.id,format=fmt,sha256=digest(body)))
        db.commit()
        return Response(body,media_type=mime,headers={'Content-Disposition':f'attachment; filename="{r.kind}-{v.revision}-{v.variant}-{vid}.{fmt}"'})

@app.post('/workspace/{rid}/{action}')
async def change(request:Request,rid:str,action:str):
    with DB() as db:
        u,s=auth(db,request)
        f=await request.form(max_files=1,max_fields=15,max_part_size=4*1024*1024)
        check(compare_digest(str(f.get('csrf','')),s.csrf),'Invalid request token',403)
        r,c=access(db,u,rid)
        c=db.get(Case,c.id,with_for_update=True,populate_existing=True)
        check(str(r.revision)==f.get('revision'))
        owner=u.id==r.author_id
        check(c.status in ('Active','On Hold','Awaiting Pickup') or action=='delivery','Case is closed')
        if r.kind=='FER':
            try:
                fer_selection.verify_stored(db,r)
            except RuntimeError:
                raise HTTPException(409,fer_selection.ISSUE) from None
        detail={'revision':r.revision}
        if action=='retire':
            check(u.role=='manager','Lab Manager access required',403)
            check(r.status=='Draft' and not db.scalar(select(Edition.id).where(Edition.report_id==rid).limit(1)),
                  'Only a draft that has never been frozen can be retired.')
            reason=short(f.get('reason',''),1000)
            check(reason and f.get('confirmed')=='yes','Enter a reason and confirm draft retirement.',400)
            detail.update(comments=reason, previous_status=r.status, case_id=c.id, scope=r.scope,
                          actor=person_name(u))
            r.status='Retired'
        elif action in ('approve','correct','finalize','delivery','reopen'):
            latest=select(func.max(Edition.revision)).where(Edition.report_id==rid).scalar_subquery()
            current=db.scalars(select(Edition).where(Edition.report_id==rid, Edition.revision==latest)).all()
            group={v.id:v.digest for v in current}
            check(f.get('edition') in group)
            detail.update(editions=group,comments=short(f.get('comments',''),4000))
            if action in ('approve','correct'):
                check(not owner and u.role=='manager' and r.status=='Awaiting QA','Manager review required',403)
                check(action=='correct' and detail['comments'] or action=='approve' and f.get('checked'),'Confirm review or enter corrections',400)
                verify_history(db,r,current)
                r.status='Approved' if action=='approve' else 'Corrections Required'
            elif action=='reopen':
                check(owner and r.status in ('Approved','Finalized','Released') and detail['comments'],'Document the revision reason')
                verify_history(db,r,current)
                r.status='Draft'
            elif action=='finalize':
                check(owner and r.status=='Approved' and f.get('checked'),'Review the frozen reports first')
                verify_history(db,r,current)
                publish_group(db,c,u,r,current,group)
                r.status='Finalized'
            else:
                check(r.status in ('Finalized','Released'),'Finalize the report before recording delivery.')
                def invalid(message):
                    return workspace_page(db,u,s,r,c,f,message)
                detail['recipient']=short(f.get('recipient',''))
                detail['method']=short(f.get('method',''))
                detail['media_reference']=short(f.get('media',''))
                detail['items']=r.scope
                if not detail['recipient']:return invalid('Enter a recipient.')
                if not detail['method']:return invalid('Enter the delivery method.')
                if not f.get('checked'):return invalid('Confirm delivery of this PDF.')
                try:at=delivery_time(f,now())
                except ValueError as exc:return invalid(str(exc))
                verify_history(db,r,current)
                detail['delivered_at']=at.isoformat()
                detail['delivered_pdf']=group[f['edition']]
                detail['edition']=f['edition']
                r.status='Released'
        else:
            check(owner and r.status in ('Draft','Corrections Required'),'Report locked',403)
            d=deepcopy(r.data)
            if r.kind=='FER':d=prepare_intro(d)
            if action=='save':
                try:d=normalize(db,r,json.loads(f['data']),f if 'picture' in f else None)
                except (KeyError,TypeError,ValueError,AttributeError,RecursionError):raise HTTPException(400,'Invalid content. Review the report and reload if it changed.')
            elif action=='update':
                fresh=records(db,r,c)
                check([i['id'] for i in fresh['items']]==r.scope)
                d['equipment']=tool_rows(report_equipment.equipment(d,fresh))
                if r.kind=='FER':
                    old={it['id']:it['facts'].get('Authority') for it in d['facts']['items']}
                    for it in fresh['items']:
                        if old[it['id']]!=it['facts'].get('Authority') and d.get('items',{}).get(it['id'],{}).get('authority_date'):
                            raise HTTPException(409,'Search authority changed for item #'+it['number']+'. Clear its authority date, update records and verify the new date.')
                d['facts']=fresh
                d['confirmed']=False
            elif action=='scan':
                package(db,r,c,u,d)
            elif action=='image':
                d['blocks'].append(uploaded_photo(db,r,f,f.get('eid')))
            elif action in ('preview','freeze'):
                check('items' in d and 'attempts' in d,'Save the draft first')
                user=db.get(User,r.author_id)
                d['date']=date(now())
                if 'author' not in d:d['author']=identity(user,latest_profile(db,user))
                pics=[p for b in d['blocks'] for p in b.get('images',[])]+[p for x in d['items'].values() for p in x['photos']]
                if action=='preview':
                    variant=f.get('variant','original')
                    check(variant in ('original','sanitized'),'Unknown preview version',400)
                    pdf,_=render_files(db,r,c,d,variant)
                    audit(db,u,'publication_preview','publication',rid,dict(sha256=digest(pdf),variant=variant))
                    db.commit()
                    return Response(pdf,media_type='application/pdf')
                issues=[]
                def require(condition,section,message):
                    if not condition:issues.append(dict(section=section,message=message))
                require(d['facts']==records(db,r,c),'scope','Update the intake and tool records and review the changes.')
                d['pdf_font']='Arial' if ARIAL else 'Liberation Sans'
                if r.kind!='FER' or custom_methods(d):
                    require(d.get('confirmed'),'intro','Review and confirm the saved methods under Summary.')
                require(f.get('checked'),'review','Complete the final review checkbox.')
                for section,subset in [('analysis',[p for b in d['blocks'] for p in b.get('images',[])]),
                                       ('scope',[p for item in d['items'].values() for p in item['photos']])]:
                    for i,pic in enumerate(subset,1):
                        require(pic['classification']!='unreviewed' and pic['caption'],section,
                            'Check the label and caption for '+('report figure ' if section=='analysis' else 'inventory photo ')+str(i)+'.')
                require('files' in d,'package','Scan the case package and update the examiner profile under Files.')
                if r.kind=='FER':
                    require(d.get('cv'),'profile','Check the examiner CV, then rescan under Files.')
                    require(d.get('glossary'),'package','Check the case glossary and scan the package under Files.')
                    for item in d['facts']['items']:
                        require(d['items'][item['id']]['designation'],'scope','Select a finding for item #'+item['number']+'.')
                    require(plain_text(d['lab_intro']).strip(),'intro','Enter the lab introduction under Summary.')
                    require(plain_text(d['summary']),'intro','Enter a case summary.')
                    require(plain_text(d['conclusions']),'outcome','Enter conclusions.')
                    require(any(b['kind']!='text' or plain_text(b['html']) for b in d['blocks']),'analysis','Enter findings and analysis.')
                if issues:
                    if request.headers.get('accept')=='application/json':
                        return JSONResponse({'detail':'Items to complete before review','issues':issues},status_code=409)
                    raise HTTPException(409,' '.join(v['message'] for v in issues))
                verify_history(db,r)
                fresh={}
                package(db,r,c,u,fresh)
                check(fresh['author']==d['author'] and fresh['files']==[dict(x,audience='Lab only') for x in d['files']],'Profile or package changed. Scan and review again.')
                variants=['original']
                if any(p['classification']!='ordinary' or p['omit'] for p in pics):variants.append('sanitized')
                editions=[]
                for var in variants:
                    pdf,word=render_files(db,r,c,d,var,False)
                    v=Edition(id=uid(),report_id=rid,revision=r.revision,variant=var,snapshot=d,pdf=pdf,
                        digest=digest(pdf),word=word,word_digest=digest(word) if word else None)
                    db.add(v)
                    editions.append(v)
                qa_required=r.kind=='FER' and u.role!='manager'
                try:
                    artifacts=report_artifacts.freeze_artifacts(r,editions,u.role)
                except report_artifacts.UnsafeArtifact:
                    raise HTTPException(409,'Report source could not be verified. Review the saved draft.') from None
                detail.update(freeze_version=1,author_role=u.role,qa_required=qa_required,artifacts=artifacts)
                r.status='Awaiting QA' if qa_required else 'Approved'
            else:raise HTTPException(404)
            if action!='freeze':
                if action=='save':
                    detail['sources']=[dict(note=b['note'],revision=b['revision'],
                        **({'selection_digest':b['selection_digest']} if 'selection_digest' in b else {}))
                        for b in d['blocks'] if 'note' in b]
                r.data=d;r.status='Draft'
                r.revision+=1
        from app.notices import review_event
        review_event(db,u,r,action)
        audit(db,u,'publication_'+action,'publication',r.id,detail)
        try:db.commit()
        except StaleDataError:raise HTTPException(409,'Report changed in another window')
        if action=='save':
            revision=r.revision
            db.refresh(r)
            check(r.revision==revision and r.data==d,'Save could not be verified. Keep this tab open and check the draft.')
            return JSONResponse({'revision':r.revision,'blocks':r.data['blocks'],'report':rid})
        if action in ('freeze','update','scan','retire') and request.headers.get('accept')=='application/json':
            return JSONResponse({'report':rid,'status':r.status})
        return redirect('/workspace/'+rid)

