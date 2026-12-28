from app.site_config import SITE
"""Lab administration registers. No changes to evidence, custody or frozen reports."""
import csv
import io
import re
from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo
from fastapi import HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from app.main import app, auth, form, render, redirect, audit, digest, NAV
from app.db import DB
from app.lab_documents import accessible,writable,LabDocument
from app.models import LabEntry, LabHistory, User, now

TITLES = dict(training='Training', certifications='Certifications', testimony='Testimony',
              equipment='Equipment', licenses='Software licenses', maintenance='Maintenance',
              validation='Validation', expenses='Expenditures')
PERSONAL = ('training','certifications','testimony')
MANAGED = ('equipment','licenses','maintenance','expenses')
FINANCE = {'Purchase cost','Annual renewal cost','Funding','PO or invoice','Vendor contact'}
FIELDS = {
 'training':'Course title|Provider|Start date|Completion date|Hours|Training category|Course description?',
 'certifications':'Certification|Abbreviation?|Issuer|Certificate number?|Earned date|Expiration date?|No expiration|Credential status|Continuing education?|Notes?',
 'testimony':'Subject|Court or jurisdiction|Hearing date|Docket?|Lab case reference?|Case type?|Proceeding|Witness|Qualified as expert|Qualification area?|Notes?',
 'equipment':'Equipment name|Equipment category|Manufacturer?|Model?|Serial number?|Asset number?|Purchase date?|Vendor?|Warranty expiration?|Location|Equipment status|Firmware?|Specifications?|Notes?',
 'licenses':'Software|Vendor|Category?|Current version?|License type|Seats?|Start date?|Renewal date?|License status|Notes?',
 'maintenance':'Service|Service date|Next service date?|Notes?',
 'validation':'Test description|Test date|Version tested|Expected result|Actual result|Outcome|Limitations?|Notes?',
 'expenses':'Description|Transaction date|Expense category|Amount|Funding|Reference|Notes?'}
OPTIONS = {
 'Training category':'Mobile Device Forensics;Computer Forensics;Cloud Forensics;Digital Evidence;Advanced Data Recovery;Hardware Forensics;Vehicle Forensics;Video / Audio Forensics;Forensic Software Training;Cybercrime Investigations;Legal / Courtroom Training;Conference / Workshop;Other',
 'Equipment category':'Forensic Workstation;Laptop;Server / NAS;Evidence Storage;Forensic Acquisition Device;Write Blocker;Mobile Device Forensics;Advanced Hardware Recovery;RF Isolation / Faraday Equipment;Photography Equipment;Vehicle Forensics;Networking Equipment;Accessories / Adapters;Other',
 'Expense category':'Software licensing;Equipment purchases;Equipment maintenance;Training expenses;Certification expenses;Travel expenses;Forensic consumables;Storage media;Other laboratory expenditures',
 'License type':'Annual;Multi-year;Perpetual;Per-use;Free or open source;Trial;Other',
 'Equipment status':'Active;Out of Service;Under Repair;Retired;Disposed',
 'Credential status':'Active;Suspended;Expired;Revoked;Retired',
 'License status':'Active;Expired;Pending;Retired',
 'Witness':'Fact;Expert;Fact and expert',
 'Proceeding':'Preliminary hearing;Suppression hearing;Criminal trial;Grand jury;Federal court proceeding;Civil proceeding;Administrative proceeding;Deposition;Other',
 'Funding':'Department;Grant;Externally provided',
 'Outcome':'Pass;Fail;Conditional','Qualified as expert':'Yes;No','No expiration':'Yes;No'}
DATES = dict(training='Completion date',testimony='Hearing date',expenses='Transaction date',
             validation='Test date',maintenance='Service date',certifications='Earned date')
DUE = dict(certifications='Expiration date',licenses='Renewal date',equipment='Warranty expiration',maintenance='Next service date')

def fields(kind, manager):
    spec = FIELDS[kind]
    if manager and kind in ('equipment','licenses'):
        spec += '|Purchase cost?|Funding?|PO or invoice?|Vendor contact?'
        if kind=='licenses':
            spec += '|Annual renewal cost?'
    return {x.rstrip('?'):not x.endswith('?') for x in spec.split('|')}

def is_date(k):
    return k.endswith(' date') or k=='Warranty expiration'

def validate(data, spec, today):
    for k, required in spec.items():
        v=data[k]
        if not v:
            if required:
                raise ValueError(f'Enter {k.lower()}.')
            continue
        if len(v)>3000 or '\x00' in v:
            raise ValueError(f'Check {k}. Maximum 3,000 characters.')
        if k in OPTIONS and v not in OPTIONS[k].split(';'):
            raise ValueError(f'Choose a valid {k.lower()}.')
        if is_date(k):
            if not re.fullmatch(r'\d{4}-\d\d-\d\d',v) or not date.fromisoformat(v):
                raise ValueError(f'Check {k}.')
            if k in DATES.values() and date.fromisoformat(v)>today:
                raise ValueError(f'{k} cannot be in the future.')
        if k in ('Hours','Amount','Purchase cost','Annual renewal cost'):
            if not re.fullmatch(r'[0-9]{1,10}(\.[0-9]{1,2})?',v) or (k in ('Hours','Amount') and Decimal(v)<=0):
                raise ValueError(f'Check {k}. Use up to two decimal places.')
            data[k]=format(Decimal(v),'.2f')
        if k=='Seats' and not re.fullmatch('[1-9][0-9]{0,6}',v):
            raise ValueError('Seats must be a positive whole number.')
    for start,end in [('Start date','Completion date'),('Earned date','Expiration date'),('Start date','Renewal date'),('Purchase date','Warranty expiration'),('Service date','Next service date')]:
        if data.get(start) and data.get(end) and data[end]<data[start]:
            raise ValueError(f'{end} precedes {start}.')
    if 'No expiration' in data and (data['No expiration']=='Yes')==bool(data['Expiration date']):
        raise ValueError('Enter an expiration date or select No expiration, but not both.')
    if data.get('Qualified as expert')=='Yes' and not data['Qualification area']:
        raise ValueError('Enter the qualification area.')

def fingerprint(kind,owner,parent,data):
    keys={'training':['Course title','Provider','Completion date'],
          'expenses':['Reference','Transaction date','Amount']}.get(kind,list(data))
    if kind=='equipment' and data['Asset number']:
        keys=['Asset number']
    parts=[kind,owner if kind in PERSONAL else '',parent if kind!='expenses' else '']
    import json
    return digest(json.dumps(parts+[' '.join(data[k].casefold().split()) for k in keys]))

def deadline(data,kind,today):
    value=data.get(DUE.get(kind))
    if not value or any(data.get(k) in ('Retired','Disposed','Revoked') for k in ('Equipment status','License status','Credential status')):
        return ''
    days=(date.fromisoformat(value)-today).days
    if days<0: return 'Past due'
    if days==0: return 'Due today'
    for threshold in (7,14,60,90):
        if days<=threshold: return f'Within {threshold} days'
    return ''

def safe_cell(value):
    return "'"+value if value.lstrip().startswith(('=','+','-','@')) or value.startswith(('\t','\r','\n')) else value

@app.api_route('/lab/{kind}',methods=['GET','POST'])
async def register(request:Request,kind:str,edit:str='',person:str='',year:str='',q:str='',export:bool=False,download:str=''):
    if kind not in TITLES: raise HTTPException(404)
    with DB() as db:
        u,s=auth(db,request,manager=kind=='expenses')
        if (download not in ('','xlsx','pdf') or (download and export)
                or ((download or export) and (request.method!='GET' or edit))
                or any(len(request.query_params.getlist(key))>1 for key in
                       ('edit','person','year','q','export','download'))):
            raise HTTPException(400,'Choose one download format and one value per filter.')
        manager=u.role=='manager'
        today=now().astimezone(ZoneInfo(SITE['timezone'])).date()
        spec=fields(kind,manager)
        people={p.id:f'{p.last_name}, {p.first_name} ({p.username})' for p in db.scalars(select(User).order_by(User.last_name,User.first_name))}
        assets={a.id:f'{a.data.get("Equipment name" if a.kind=="equipment" else "Software") or "Unnamed asset"} · {a.data.get("Asset number") or a.data.get("Current version") or a.id[:8]}' for a in db.scalars(select(LabEntry).where(LabEntry.kind.in_(['equipment','licenses'])))}
        linked=kind in ('maintenance','validation','expenses')
        record=db.get(LabEntry,edit) if edit else None
        if edit and (not record or record.kind!=kind): raise HTTPException(404)
        def allowed(row):
            return manager or (kind not in MANAGED and (not row or row.owner==u.id))
        if (edit or request.method=='POST') and not allowed(record): raise HTTPException(403)
        data=dict(record.data) if record else {}
        owner=record.owner if record else u.id
        parent=record.parent if record else ''
        error=''
        if request.method=='POST':
            f=await form(request,s)
            if any(len(f.getlist(key))!=1 for key in f.keys()):
                raise HTTPException(400,'Use a single value for each field.')
            data={k:str(f.get(k,'')).strip() for k in spec}
            if not record and manager and kind in PERSONAL: owner=f.get('owner',u.id)
            if linked: parent=f.get('parent') or None
            try:
                if owner not in people: raise ValueError('Select an examiner.')
                if linked and ((parent and parent not in assets) or (not parent and kind!='expenses')):
                    raise ValueError('Select an equipment or software record.')
                if record and str(record.revision)!=f.get('revision'): raise HTTPException(409,'Record changed. Reopen the current revision.')
                validate(data,spec,today)
                row=record or LabEntry(kind=kind,owner=owner)
                if record and data==record.data and parent==record.parent:
                    return redirect('/lab/'+kind)
                # Before this change an unlinked create used '' but editing used
                # None, allowing the same course or asset number to be repeated.
                # Accept both historical digests and use one canonical form on write.
                canonical=fingerprint(kind,owner,parent or None,data)
                if not parent:
                    possible={canonical,fingerprint(kind,owner,'',data)}
                    duplicate=select(LabEntry.id).where(LabEntry.fingerprint.in_(possible))
                    if record:
                        duplicate=duplicate.where(LabEntry.id!=record.id)
                    if db.scalar(duplicate.limit(1)):
                        raise ValueError('Record conflicts with an existing entry. Check for duplicates.')
                row.data=data
                row.parent=parent or None
                row.fingerprint=canonical
                db.add(row)
                db.flush()
                db.add(LabHistory(entry=row.id,revision=row.revision,actor=u.id,snapshot=dict(data=data,owner=owner,parent=parent)))
                audit(db,u,'lab_updated' if edit else 'lab_created',kind,row.id,{'revision':row.revision})
                db.commit()
                return redirect('/lab/'+kind+'?saved=1')
            except ValueError as exc: error=str(exc)
            except StaleDataError:
                db.rollback()
                raise HTTPException(409,'Record changed. Reopen the current revision.')
            except IntegrityError:
                db.rollback()
                error='Record conflicts with an existing entry. Check for duplicates.'
        if year and not re.fullmatch('[0-9]{4}',year): raise HTTPException(400)
        rows=[]
        breakdown={k:{} for k in ('Expense category','Funding')} if kind=='expenses' else {}
        total=Decimal(0)
        annual=Decimal(0)
        for a in db.scalars(select(LabEntry).where(LabEntry.kind==kind)):
            d={k:a.data.get(k,'') for k in spec}
            who=people[a.owner]
            target=assets.get(a.parent,'')
            when=d.get(DATES.get(kind),'')
            if person and a.owner!=person: continue
            if q.casefold() not in ' '.join([who,target,*d.values()]).casefold(): continue
            if year and not when.startswith(year): continue
            amount=Decimal(d.get('Hours',d.get('Amount','0')))
            for key,values in breakdown.items():
                values[d[key]]=values.get(d[key],Decimal(0))+amount
            total+=amount
            if when.startswith(str(today.year)): annual+=amount
            rows.append(dict(id=a.id,who=who,target=target,data=d,editable=allowed(a),attach=writable(u,a),rev=a.revision,
                             due=deadline(d,kind,today),sort=d.get(DUE.get(kind)) or when or '9999'))
        rows.sort(key=lambda r:r['sort'],reverse=kind in ('training','testimony','expenses','validation'))
        if download:
            from app import register_export as output
            try:
                lines=output.rows_for_export(spec,rows)
                if download=='xlsx':
                    content=output.workbook(TITLES[kind],lines)
                    mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
                else:
                    content=output.register_pdf(TITLES[kind],lines,today)
                    mime='application/pdf'
            except ValueError as exc:
                raise HTTPException(422,str(exc)) from None
            audit(db,u,'lab_export',kind,detail=dict(count=len(rows),format=download,
                  sha256=output.sha256(content).hexdigest()))
            db.commit()
            return Response(content,media_type=mime,
                            headers={'Content-Disposition':f'attachment; filename="{kind}.{download}"'})
        if export and request.method=='GET':
            stream=io.StringIO()
            w=csv.writer(stream)
            w.writerow(['Recorded for','Linked asset',*spec])
            for r in rows: w.writerow(map(safe_cell,[r['who'],r['target'],*r['data'].values()]))
            audit(db,u,'lab_export',kind,detail={'count':len(rows)})
            db.commit()
            return Response(stream.getvalue(),media_type='text/csv',headers={'Content-Disposition':f'attachment; filename="{kind}.csv"'})
        docs={}
        visible={r['id'] for r in rows}
        for item in db.scalars(select(LabDocument).join(LabEntry).where(LabEntry.kind==kind).order_by(LabDocument.at.desc())):
            if item.entry in visible and accessible(u,db.get(LabEntry,item.entry)):
                docs.setdefault(item.entry,[]).append(item)
        return render('lab.html',docs=docs,u=u,s=s,active=NAV[8 if kind in PERSONAL else 9],rows=rows,kind=kind,breakdown=breakdown,
            tabs={k:v for k,v in TITLES.items() if manager or k!='expenses'},people=people,personal=kind in PERSONAL,
            spec=spec,options=OPTIONS,linked=linked,assets=assets,owner=owner,parent=parent,record=record,
            data=data,error=error,can_add=allowed(None),total=total,annual=annual,current=today.year,
            dated=kind in DATES,year=year,person=person,q=q,is_date=is_date,saved=request.query_params.get('saved'))

def reminders(db,user):
    today=now().astimezone(ZoneInfo(SITE['timezone'])).date()
    entries=list(db.scalars(select(LabEntry).where(LabEntry.kind.in_(tuple(DUE)))))
    assets={r.id:r for r in entries if r.kind in ('equipment','licenses')}
    latest={}
    for r in entries:
        if r.kind=='maintenance':
            latest[r.parent]=max(r.data['Service date'],latest.get(r.parent,''))
    result=[]
    for r in entries:
        if r.kind=='certifications' and user.role!='manager' and r.owner!=user.id: continue
        title=r.data[next(iter(fields(r.kind,False)))]
        if r.kind=='maintenance':
            if r.data['Service date']!=latest[r.parent]: continue
            a=assets[r.parent]
            if a.data.get('Equipment status') in ('Retired','Disposed') or a.data.get('License status')=='Retired': continue
            title=a.data[next(iter(fields(a.kind,False)))]+' · '+title
        elif r.kind=='certifications':
            p=db.get(User,r.owner)
            title=f'{p.first_name} {p.last_name} · {title}'
        label=deadline(r.data,r.kind,today)
        if label: result.append((r.data[DUE[r.kind]],r.kind,r.id,title,label))
    return sorted(result)


@app.get('/lab-budget')
def lab_budget(request:Request):
    from app import budget
    from hashlib import sha256
    with DB() as db:
        user,session=auth(db,request,manager=True)
        today=now().astimezone(ZoneInfo(SITE['timezone'])).date()
        q=request.query_params
        year=q.get('year',str(today.year))
        fmt=q.get('download','')
        view=q.get('view','category')
        if (set(q)-{'year','download','view'} or any(len(q.getlist(k))!=1 for k in q)
                or not re.fullmatch('[1-9][0-9]{3}',year)
                or view not in ('category','asset') or fmt not in ('','xlsx','csv','pdf')):
            raise HTTPException(400,'Choose one year, view and download format.')
        try:
            lines=budget.summary(db,int(year),today,OPTIONS,view)
        except (ValueError,KeyError,TypeError):
            raise HTTPException(409,'Check expenditure dates, amounts, funding and asset links before using totals.') from None
        if fmt:
            title=year+' spending by '+view
            try:
                content,mime=budget.download(lines,title,fmt,today,safe_cell)
            except ValueError as exc:
                raise HTTPException(422,str(exc)) from None
            audit(db,user,'lab_export','annual_expenditures',detail={
                'year':year,'view':view,'count':int(lines[-1][1]),'format':fmt,
                'sha256':sha256(content).hexdigest()})
            db.commit()
            return Response(content,media_type=mime,headers={
                'Content-Disposition':f'attachment; filename="expenditures-{year}-{view}.{fmt}"'})
        return render('lab_budget.html',u=user,s=session,active='Assets & Licensing',
                      year=year,view=view,lines=lines)
