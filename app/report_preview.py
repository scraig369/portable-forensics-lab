from app.site_config import SITE
"""Read-only DEPR draft preview. Finalization and release remain explicit later steps."""
from hashlib import sha256
from hmac import compare_digest
from urllib.parse import quote

from fastapi import HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select,func
from app.fer_composition import plain_text

from app import storage
from app.depr_pdf import build
from app.main import app, DB, auth, form, render, get_case, person_name, EASTERN, utc, audit
from app.models import Publication, Audit, User, Agency, Case, CaseProfile, Evidence, EvidenceIntake, Acquisition, IntakeAttachment, SubmissionItem, Lookup, ForensicReport, now


def display(value):
    return utc(value).astimezone(EASTERN).strftime('%m/%d/%Y %H:%M '+SITE['timezone_label']) if value else 'Not recorded'


@app.get('/reports')
def reports(request:Request):
    with DB() as db:
        u,s=auth(db,request)
        cases=db.scalars(select(Case).order_by(Case.received.desc()).limit(100)).all()
        return render('reports.html',u=u,s=s,active='Reports & Release',cases=cases)


@app.get('/cases/{cid}/reports')
def case_reports(request:Request,cid:str):
    with DB() as db:
        u,s=auth(db,request);case=get_case(db,cid)
        items=db.scalars(select(Evidence).where(Evidence.case_id==cid).order_by(Evidence.item_number)).all()
        drafts=db.scalars(select(ForensicReport).where(ForensicReport.case_id==cid).order_by(ForensicReport.created.desc())).all()
        publications=db.scalars(select(Publication).where(Publication.case_id==cid,
            True if u.role=='manager' else Publication.author_id==u.id)).all()
        updates=dict(db.execute(select(Audit.object_id,func.max(Audit.at)).where(
            Audit.object_type=='publication',Audit.object_id.in_([r.id for r in publications]),
            Audit.action.in_(['publication_created','publication_save','publication_scan','publication_update','publication_image','publication_retire'])
        ).group_by(Audit.object_id)).all())
        numbers={e.id:e.item_number for e in items}
        reports=[]
        for r in publications:
            blocks=r.data.get('blocks',[])
            words=sum(len(plain_text(b['html']).split()) for b in blocks if b['kind']=='text')
            words+=sum(len(plain_text(r.data.get(k,'')).split()) for k in ('summary','conclusions','limitations','references'))
            reports.append(dict(report=r,updated=updates.get(r.id),author=person_name(db.get(User,r.author_id)),
                items=', '.join('#'+numbers.get(eid,'?') for eid in r.scope),words=words,
                notes=sum('note' in b for b in blocks),photos=sum(len(b.get('images',[])) for b in blocks)))
        reports.sort(key=lambda x:x['updated'].timestamp() if x['updated'] else 0,reverse=True)
        return render('case_reports.html',u=u,s=s,active='Reports & Release',c=case,items=items,drafts=drafts,reports=reports)


@app.post('/cases/{cid}/reports/depr-preview')
async def depr_preview(request:Request,cid:str):
    with DB() as db:
        u,s=auth(db,request);fields=await form(request,s);case=get_case(db,cid)
        chosen=fields.getlist('evidence_id')
        if not 1<=len(chosen)<=20 or len(chosen)!=len(set(chosen)):
            raise HTTPException(400,'Select 1–20 distinct evidence items')
        items=db.scalars(select(Evidence).where(Evidence.case_id==cid,Evidence.id.in_(chosen))).all()
        if len(items)!=len(chosen):raise HTTPException(400,'Every selected item must belong to this case')
        items.sort(key=lambda item:chosen.index(item.id))
        agency=db.get(Agency,case.agency_id)
        profile=db.get(CaseProfile,cid)
        lookups={x.id:x.label for x in db.scalars(select(Lookup)).all()}
        submissions=db.scalars(select(SubmissionItem).where(SubmissionItem.evidence_id.in_(chosen))).all()
        submitted_ids={row.id:row.evidence_id for row in submissions}
        photos={eid:[] for eid in chosen}
        if submitted_ids:
            attachments=db.scalars(select(IntakeAttachment).where(IntakeAttachment.item_id.in_(submitted_ids),IntakeAttachment.kind=='photo').order_by(IntakeAttachment.created)).all()
            if len(attachments)>60:raise HTTPException(413,'Select fewer items to keep the draft under 60 photos')
            if sum(a.size for a in attachments)>80*1024*1024:raise HTTPException(413,'Select fewer items to keep source photographs under 80 MiB')
            for attachment in attachments:
                original=storage.read(db,case,attachment)
                if not compare_digest(sha256(original).hexdigest(),attachment.sha256):
                    raise HTTPException(409,'Intake photograph integrity check failed')
                photos[submitted_ids[attachment.item_id]].append((original,attachment.description))
        rows=[]
        for item in items:
            intake=db.get(EvidenceIntake,item.id)
            attempts=db.scalars(select(Acquisition).where(Acquisition.evidence_id==item.id).order_by(Acquisition.started)).all()
            rows.append(dict(number=item.item_number,description=item.description,received=display(item.received),
                type=lookups.get(item.type_id,'Not recorded'),service=lookups.get(intake.service_id,'Not recorded') if intake else 'Not recorded',
                legal=intake.legal_process if intake else 'Not recorded',condition=intake.condition if intake else 'Not recorded',
                status=item.status,photos=photos[item.id],acquisitions=[dict(tool=lookups.get(a.tool_id,'Not recorded'),
                    version=a.tool_version,type=lookups.get(a.type_id,'Not recorded'),started=display(a.started),
                    completed=display(a.completed),result=a.result,notes=(a.details or {}).get('notes')) for a in attempts]))
        timestamp=now()
        data=dict(case_name=case.name,agency=agency.name if agency else 'Not recorded',incident=case.incident_number,
                  aoj=case.aoj,fpr=case.fpr,investigator=(profile.data or {}).get('investigator') if profile else None,
                  examiner=person_name(u),generated=display(timestamp),items=rows)
        pdf=build(data)
        audit(db,u,'depr_draft_previewed','case',cid,{'item_ids':chosen,'sha256':sha256(pdf).hexdigest(),'bytes':len(pdf)})
        db.commit()
        filename='DEPR_DRAFT_'+''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in case.incident_number)[:60]+'.pdf'
        return Response(pdf,media_type='application/pdf',headers={'Content-Disposition':"inline; filename*=UTF-8''"+quote(filename,safe='')})
