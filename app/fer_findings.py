"""Selected bench note snapshots in FER reading order."""
from hashlib import sha256
from hmac import compare_digest
from fastapi import Request, HTTPException
from fastapi.responses import Response
from sqlalchemy import select, func, delete
from app.main import app, DB, auth, form, audit, redirect
from app.models import (BenchNote, BenchNoteRevision, BenchNoteImage, ForensicReportItem,
                        ForensicReportFinding, ForensicReportFindingImage, now)
def target(db,rid):
    from app.fer_drafts import target as lookup
    return lookup(db,rid)

def editable(report,case,user):
    from app.fer_drafts import editable as check
    return check(report,case,user)


def current_revision(db,nid):
    return db.scalar(select(BenchNoteRevision).where(BenchNoteRevision.note_id==nid)
                     .order_by(BenchNoteRevision.number.desc()).limit(1))


def snapshot(db,finding,note):
    revision=current_revision(db,note.id)
    if revision is None:raise HTTPException(409,'Bench note has no recorded revision')
    images=db.scalars(select(BenchNoteImage).where(BenchNoteImage.note_id==note.id)
                      .order_by(BenchNoteImage.position)).all()
    copies=[]
    for image in images:
        if not compare_digest(sha256(image.content).hexdigest(),image.sha256):
            raise HTTPException(409,'Bench note screenshot integrity check failed')
        copies.append(ForensicReportFindingImage(finding_id=finding.id,position=image.position,
            source_image_id=image.id,filename=image.filename,mime=image.media_type,
            sha256=image.sha256,content=image.content))
    db.execute(delete(ForensicReportFindingImage).where(ForensicReportFindingImage.finding_id==finding.id))
    db.add_all(copies)
    finding.source_revision=revision.number;finding.source_text=revision.text;finding.imported_at=now()


@app.post('/reports/fer/{rid}/findings')
async def import_note(request:Request,rid:str):
    with DB() as db:
        u,s=auth(db,request);fields=await form(request,s);report,case=target(db,rid);editable(report,case,u)
        nid=str(fields.get('note_id',''))
        note=db.get(BenchNote,nid)
        if not note or note.case_id!=case.id or not note.evidence_id or not db.get(ForensicReportItem,(rid,note.evidence_id)):
            raise HTTPException(400,'Select a device bench note from the evidence covered by this FER')
        if db.scalar(select(ForensicReportFinding.id).where(ForensicReportFinding.report_id==rid,ForensicReportFinding.source_note_id==nid)):
            raise HTTPException(409,'Bench note already imported into this FER')
        if db.scalar(select(func.count()).select_from(ForensicReportFinding).where(ForensicReportFinding.report_id==rid))>=60:
            raise HTTPException(409,'This FER has reached the 60 finding limit')
        position=(db.scalar(select(func.max(ForensicReportFinding.position)).where(ForensicReportFinding.report_id==rid)) or 0)+1
        finding=ForensicReportFinding(report_id=rid,evidence_id=note.evidence_id,source_note_id=nid,
                                      source_revision=1,source_text='',position=position)
        db.add(finding);db.flush();snapshot(db,finding,note)
        report.status='Draft';report.updated=now()
        audit(db,u,'fer_bench_note_imported','forensic_report',rid,{'finding_id':finding.id,'note_id':nid,'revision':finding.source_revision,'position':position})
        db.commit();return redirect('/reports/fer/'+rid+'#findings')


@app.post('/reports/fer/{rid}/findings/{fid}')
async def edit_finding(request:Request,rid:str,fid:str):
    with DB() as db:
        u,s=auth(db,request);fields=await form(request,s);report,case=target(db,rid);editable(report,case,u)
        finding=db.get(ForensicReportFinding,fid,with_for_update=True)
        if not finding or finding.report_id!=rid:raise HTTPException(404,'FER finding not found')
        action=str(fields.get('action',''))
        if action=='explain':
            explanation=str(fields.get('explanation','')).strip()
            if len(explanation)>20000:raise HTTPException(413,'Explanation exceeds 20,000 characters')
            if not compare_digest(str(fields.get('previous_hash','')),sha256(finding.explanation.encode()).hexdigest()):
                raise HTTPException(409,'Explanation changed; reload before saving')
            finding.explanation=explanation
        elif action in ('up','down'):
            adjacent=finding.position+(-1 if action=='up' else 1)
            other=db.scalar(select(ForensicReportFinding).where(ForensicReportFinding.report_id==rid,ForensicReportFinding.position==adjacent))
            if not other:raise HTTPException(400,'Finding is already at the end')
            temporary=(db.scalar(select(func.max(ForensicReportFinding.position)).where(ForensicReportFinding.report_id==rid)) or 0)+1
            finding.position=temporary;db.flush()
            other.position=adjacent-(-1 if action=='up' else 1);db.flush()
            finding.position=adjacent
        elif action=='refresh':
            note=db.get(BenchNote,finding.source_note_id)
            if not note or note.case_id!=case.id or note.evidence_id!=finding.evidence_id:
                raise HTTPException(409,'Source bench note no longer belongs to this item')
            snapshot(db,finding,note)
        elif action=='remove':
            old_position=finding.position
            db.execute(delete(ForensicReportFindingImage).where(ForensicReportFindingImage.finding_id==fid))
            db.delete(finding);db.flush()
            for remaining in db.scalars(select(ForensicReportFinding).where(ForensicReportFinding.report_id==rid,ForensicReportFinding.position>old_position).order_by(ForensicReportFinding.position)):
                remaining.position-=1;db.flush()
        else:raise HTTPException(400,'Invalid finding action')
        report.status='Draft';report.updated=now()
        audit(db,u,'fer_finding_'+action,'forensic_report',rid,{'finding_id':fid,'source_note_id':finding.source_note_id})
        db.commit();return redirect('/reports/fer/'+rid+'#findings')


@app.get('/reports/fer/{rid}/findings/{fid}/images/{iid}')
def finding_image(request:Request,rid:str,fid:str,iid:str):
    with DB() as db:
        u,s=auth(db,request);report,case=target(db,rid)
        if u.id!=report.author_id and u.role!='manager':raise HTTPException(403,'Report author or Lab Manager required')
        finding=db.get(ForensicReportFinding,fid);image=db.get(ForensicReportFindingImage,iid)
        if not finding or finding.report_id!=rid or not image or image.finding_id!=fid:raise HTTPException(404,'FER screenshot not found')
        if not compare_digest(sha256(image.content).hexdigest(),image.sha256):raise HTTPException(409,'FER screenshot integrity check failed')
        return Response(image.content,media_type=image.mime,headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
