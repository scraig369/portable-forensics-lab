"""Append-only supporting PDFs, scoped to a lab register and revision."""
import hashlib
import hmac
import pypdfium2
from fastapi import HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.main import app, audit, auth, redirect
from app.db import DB
from app.models import LabDocument, LabEntry

LIMIT=10*1024*1024

def accessible(user,row):
    return user.role=='manager' or row.kind in ('training','certifications','testimony','validation')

def writable(user,row):
    return accessible(user,row) and (user.role=='manager' or user.id==row.owner)

@app.post('/lab-documents/{entry}')
async def upload(entry:str,request:Request):
    with DB() as db:
        u,s=auth(db,request)
        record=db.get(LabEntry,entry)
        if not record or not writable(u,record):
            raise HTTPException(403,'Document access restricted.')
        length=request.headers.get('content-length','')
        if not length.isdecimal() or int(length)>LIMIT+65536:
            raise HTTPException(413,'Choose a PDF up to 10 MiB.')
        async with request.form(max_files=1,max_fields=4) as f:
            if not hmac.compare_digest(str(f.get('csrf','')).encode(),s.csrf.encode()):
                raise HTTPException(403,'Invalid request token')
            title=str(f.get('title','')).strip()
            file=f.get('document')
            if not title or len(title)>120 or '\x00' in title or not getattr(file,'filename',None):
                raise HTTPException(400,'Enter a document title and select a PDF.')
            content=await file.read(LIMIT+1)
            revision=f.get('revision')
        if len(content)>LIMIT or not content.startswith(b'%PDF-'):
            raise HTTPException(400,'Choose a PDF up to 10 MiB.')
        try:
            with pypdfium2.PdfDocument(content) as doc:
                if not len(doc): raise HTTPException(400,'Empty PDF.')
        except pypdfium2.PdfiumError:
            raise HTTPException(400,'Choose a readable PDF without password protection.')
        row=db.scalar(select(LabEntry).where(LabEntry.id==entry).with_for_update().execution_options(populate_existing=True))
        if revision!=str(row.revision):
            raise HTTPException(409,'Record changed. Refresh before attaching.')
        sha=hashlib.sha256(content).hexdigest()
        attachment=LabDocument(entry=entry,actor=u.id,revision=row.revision,title=title,content=content,sha256=sha)
        db.add(attachment)
        try:
            db.flush()
            audit(db,u,'lab_document_added',row.kind,row.id,{'document':attachment.id,'sha256':sha,'revision':row.revision})
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409,'Check for a duplicate attachment.')
        return redirect('/lab/'+row.kind+'?saved=1#entry-'+entry)

@app.get('/lab-documents/{document}')
def download(document:str,request:Request):
    with DB() as db:
        u,s=auth(db,request)
        item=db.get(LabDocument,document)
        if not item: raise HTTPException(404)
        row=db.get(LabEntry,item.entry)
        if not accessible(u,row): raise HTTPException(403,'Document access restricted.')
        data=item.content
        if hashlib.sha256(data).hexdigest()!=item.sha256:
            raise HTTPException(409,'Document integrity check failed.')
        audit(db,u,'lab_document_downloaded',row.kind,row.id,{'document':item.id,'sha256':item.sha256})
        db.commit()
        return Response(data,media_type='application/pdf',headers={'Content-Disposition':f'attachment; filename="lab-{document}.pdf"'})
