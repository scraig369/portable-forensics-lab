from app.site_config import SITE, LOGO
from urllib.parse import urlencode
from app import notices
import hashlib, hmac, os, secrets, time, csv, io, json
from datetime import timedelta, timezone
from pathlib import Path
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import RedirectResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select, delete, func, cast, Text
from sqlalchemy.exc import IntegrityError
from app.db import DB, SEEDS
from app.models import User, Session, LoginThrottle, Audit, Lookup, GrantCategory, GrantCaseType, ForensicReport, ForensicReportItem, ForensicReportVersion, ForensicReportReview, ForensicReportContent, ForensicReportImage, ForensicReportFinding, ForensicReportFindingImage, Agency, Case, Evidence, EvidenceIntake, EvidenceSubmission, SubmissionItem, IntakeAttachment, CaseStorage, CaseProfile, ScopeTemplate, ScopeReview, SchemaVersion, CustodyTransaction, CustodyItem, Component, Acquisition, AcquisitionActivity, AcquisitionAttachment, Examination, BenchNote, BenchNoteRevision, BenchNoteImage, now

ROOT=Path(__file__).parent
app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')
T=Environment(loader=FileSystemLoader(ROOT/'templates'),autoescape=select_autoescape(['html']))
from app.statistics_backlog import ReportingPeriod
from app.workflow import status_badge, statistics_status_rows
T.globals['status_badge']=status_badge
T.filters['legal_label']=lambda v: 'Not Yet Documented' if v=='Pending / Not Yet Verified' else v
PH=PasswordHasher(); DUMMY=PH.hash(secrets.token_urlsafe(32))
SECURE=SITE['mode']=='shared'
NAV=['Dashboard','Digital Whiteboard','Cases','Examination Log','Bench Notes','My Assignments','Reports & Release','Statistics','Personnel & Training','Assets & Licensing','Administration']
COOKIE, PRE = ('__Host-pfl', '__Host-pfl_start') if SECURE else ('pfl_local','pfl_start')
def digest(s): return hashlib.sha256(s.encode()).hexdigest()
def utc(d): return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)
def audit(db,u,action,typ,obj=None,detail=None): db.add(Audit(actor_id=u.id if u else None,action=action,object_type=typ,object_id=obj,detail=detail or {}))
def render(name,**ctx):
    # Navigation count is informational, never proof of physical receipt.
    if ctx.get('u') and 'pending_count' not in ctx:
        with DB() as nd: ctx['pending_count']=nd.scalar(select(func.count()).select_from(EvidenceSubmission).where(EvidenceSubmission.state=='Draft'))
    if ctx.get('u') and not ctx['u'].must_change:
        with DB() as nd:
            N=notices.InboxNotice
            ctx['unread']=nd.scalar(select(func.count()).select_from(N).where(notices.visible(ctx['u']),N.read_at.is_(None)))
    return HTMLResponse(T.get_template(name).render(nav=NAV,page_name=name,**ctx))
def redirect(path='/'): return RedirectResponse(path,status_code=303)
def cookie(res,key,value,age=None): res.set_cookie(key,value,httponly=True,secure=SECURE,samesite='strict',max_age=age,path='/')
@app.middleware('http')
async def headers(request,call_next):
    r=await call_next(request)
    handoff=request.method=='POST' and request.query_params.get('handoff')=='review'
    if (r.status_code>=400 and (handoff or getattr(request.state,'signer_view',False))) or (
            handoff and 300<=r.status_code<400 and r.headers.get('location') in ('/login','/password')):
        # A rejected signature must not open a privileged intake or pickup page.
        code=r.status_code if r.status_code>=400 else 401
        r=render('transfer_cancelled.html',rejected=True)
        r.status_code=code
    r.headers['Cache-Control']='no-store';r.headers['X-Content-Type-Options']='nosniff';r.headers['X-Frame-Options']='DENY';r.headers['Referrer-Policy']='same-origin'
    r.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; media-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    return r

def auth(db,request,manager=False,allow_change=False,*,touch=True):
    raw=request.cookies.get(COOKIE,''); s=db.get(Session,digest(raw)) if raw else None
    u=db.get(User,s.user_id) if s else None
    if not s or not u or not u.active or now()-utc(s.last_seen)>=timedelta(minutes=60):
        if s: db.delete(s);db.commit()
        raise HTTPException(401,'Sign in again')
    if manager and u.role!='manager': raise HTTPException(403,'Lab Manager access required')
    if u.must_change and not allow_change: raise HTTPException(428,'Change temporary password first')
    if touch:
        s.last_seen=now(); db.commit()
    return u,s
async def form(request,s):
    f=await request.form(max_fields=40,max_files=0)
    if not hmac.compare_digest(str(f.get('csrf','')),s.csrf): raise HTTPException(403,'Invalid request token')
    return f
@app.exception_handler(HTTPException)
async def error(request,exc):
    if request.url.path.startswith('/workspace/') and request.url.path.endswith(('/save','/freeze','/scan','/update')) and request.headers.get('accept')=='application/json':
        from fastapi.responses import JSONResponse
        return JSONResponse({'detail':exc.detail},status_code=exc.status_code)
    if exc.status_code==401: return redirect('/login')
    if exc.status_code==428: return redirect('/password')
    back=None
    if request.url.path.startswith('/workspace/') and request.method=='POST':
        from uuid import UUID
        try:back='/workspace/'+str(UUID(request.path_params['rid']))
        except (ValueError,KeyError,TypeError):pass
    r=render('error.html',message=exc.detail,back=back)
    r.status_code=exc.status_code
    if (exc.headers or {}).get('X-DFL-Storage')=='check' and request.method=='POST' and request.url.path.endswith(('/photos','/documents')):
        r.headers['X-DFL-Storage']='check'
    return r
@app.get('/health')
def health():
    with DB() as db:
        db.execute(select(func.count()).select_from(User)).scalar()
        db.execute(select(EvidenceIntake.evidence_id).limit(1)).first()
        db.execute(select(EvidenceSubmission.id).limit(1)).first()
        db.execute(select(SubmissionItem.id).limit(1)).first()
        db.execute(select(IntakeAttachment.id).limit(1)).first()
        db.execute(select(CaseStorage.case_id).limit(1)).first()
        db.execute(select(CaseProfile.case_id).limit(1)).first()
        db.execute(select(ScopeTemplate.id).limit(1)).first()
        db.execute(select(ScopeReview.id).limit(1)).first()
        db.execute(select(CustodyTransaction.id).limit(1)).first()
        db.execute(select(CustodyItem.id).limit(1)).first()
        for model in (Acquisition, AcquisitionActivity, AcquisitionAttachment, Examination, BenchNote, BenchNoteRevision, BenchNoteImage):
            db.execute(select(model).limit(0)).all()
        for model in (GrantCategory,GrantCaseType): db.execute(select(model).limit(0)).all()
        for model in (ForensicReport,ForensicReportItem,ForensicReportVersion,ForensicReportReview,ForensicReportContent,ForensicReportImage,ForensicReportFinding,ForensicReportFindingImage):db.execute(select(model).limit(0)).all()
        from app.models import Publication, Edition, ProfileRevision, Illustration
        for model in (Publication, Edition, ProfileRevision, Illustration): db.execute(select(model).limit(0)).all()
        if db.scalar(select(SchemaVersion.version))!=17: raise HTTPException(503,'Database schema not ready')
    return {'status':'ok','phase':'3','version':'0.1.0-beta.3','schema':17}
@app.get('/login')
def login_page():
    token=secrets.token_urlsafe(32);r=render('login.html',csrf=token);cookie(r,PRE,token,600);return r
@app.post('/login')
async def login(request:Request):
    f=await request.form(max_fields=10,max_files=0); pre=request.cookies.get(PRE,'')
    if not pre or not hmac.compare_digest(pre,str(f.get('csrf',''))): raise HTTPException(403,'Invalid request token')
    username=str(f.get('username','')).strip().lower()[:80];pw=str(f.get('password',''))
    if len(pw)>128: raise HTTPException(400,'Invalid credentials')
    key=digest((request.client.host if request.client else 'unknown')+'|'+username)
    with DB.begin() as db:
        t=db.get(LoginThrottle,key,with_for_update=True)
        if t and now()-utc(t.window)<timedelta(minutes=15) and t.count>=5: raise HTTPException(429,'Too many attempts. Try again after 15 minutes.')
        u=db.scalar(select(User).where(User.username==username));valid=False
        try: valid=PH.verify(u.password_hash if u else DUMMY,pw)
        except (VerificationError,InvalidHashError): pass
        if not valid or not u or not u.active:
            if not t: db.add(LoginThrottle(key=key,count=1,window=now()))
            elif now()-utc(t.window)>=timedelta(minutes=15): t.count=1;t.window=now()
            else: t.count+=1
            audit(db,None,'login_failed','authentication')
            r=render('login.html',csrf=pre,message='Invalid username or password.');r.status_code=401;return r
        if t: db.delete(t)
        if PH.check_needs_rehash(u.password_hash): u.password_hash=PH.hash(pw)
        old=request.cookies.get(COOKIE,'')
        if old: db.execute(delete(Session).where(Session.token_hash==digest(old)))
        token=secrets.token_urlsafe(48);db.add(Session(token_hash=digest(token),user_id=u.id,csrf=secrets.token_hex(32),last_seen=now()));audit(db,u,'login','authentication',u.id)
        r=redirect('/password' if u.must_change else '/');cookie(r,COOKIE,token);r.delete_cookie(PRE,path='/',secure=SECURE);return r
@app.post('/logout')
async def logout(request:Request):
    with DB() as db:
        u,s=auth(db,request,allow_change=True);await form(request,s);audit(db,u,'logout','authentication',u.id);db.delete(s);db.commit()
    r=redirect('/login');r.delete_cookie(COOKIE,path='/',secure=SECURE);return r
@app.get('/')
def dashboard(request:Request):
    with DB() as db:
        u,s=auth(db,request)
        from app.custody import inventory,RACK
        inv=inventory(db)
        rack_map={r['state']['rack_slot']:r for r in inv if r['state']['rack_slot']}
        backup=None
        return render('dashboard.html',backup=backup,u=u,s=s,active='Dashboard',deadlines=inbox.deadlines(db,u,now()),reminders=lab_admin.reminders(db,u) if SITE['resources'] else [],case_count=db.scalar(select(func.count()).select_from(Case).where(Case.status=='Active')),evidence_count=db.scalar(select(func.count()).select_from(Evidence)),my_count=db.scalar(select(func.count()).select_from(Evidence).where(Evidence.examiner_id==u.id)),rack_slots=db.scalars(select(Evidence.rack_slot).where(Evidence.rack_slot.is_not(None))).all(),rack_map=rack_map,custody_unconfirmed=sum(r['state']['sequence']==0 for r in inv),custody_pending=sum(r['state']['ack_pending'] for r in inv),unnumbered_rack=sum(r['state']['location']==RACK and not r['state']['rack_slot'] for r in inv))
def current_workload(db):
    from app.statistics_backlog import TERMINAL
    from app.workflow import current_status
    from collections import Counter
    assigned=Counter(eid for eid,status in db.execute(select(Evidence.examiner_id,Evidence.status))
                     if current_status(status) not in TERMINAL)
    examiner_rows=[(u.first_name,u.last_name,assigned[u.id]) for u in db.scalars(
        select(User).order_by(User.last_name,User.first_name)) if assigned[u.id]]
    return examiner_rows


def component_volume(components, ids):
    sizes=[float(c.capacity)*(1024 if str(c.unit).upper()=='TB' else 1)
           for c in components if c.evidence_id in ids and c.capacity is not None]
    return round(sum(sizes),2) if sizes else None


@app.get('/module/{index}')
def module(index:int,request:Request):
    if (index==7 and not SITE['statistics']) or (index in (8,9) and not SITE['resources']):
        raise HTTPException(404, 'Module disabled by this lab')
    if index in (8,9): return redirect('/lab/training' if index==8 else '/lab/equipment')
    if index==1: return redirect('/whiteboard')
    if index==5: return redirect('/whiteboard?view=mine')
    if index==2: return redirect('/cases')
    if index==3: return redirect('/examinations')
    if index==4: return redirect('/bench-notes')
    if index==6: return redirect('/reports')
    if index==7:
        with DB() as db:
            u,s=auth(db,request)
            status_rows=db.execute(select(Evidence.status, func.count()).group_by(Evidence.status).order_by(Evidence.status)).all()
            type_rows=db.execute(select(Lookup.label, func.count(Evidence.id)).join(Evidence, Evidence.type_id==Lookup.id).where(Lookup.domain=='Evidence types').group_by(Lookup.label).order_by(Lookup.label)).all()
            examiner_rows=current_workload(db)
            case_rows=db.execute(select(Case.status, func.count()).group_by(Case.status).order_by(Case.status)).all()
            # The legacy case log's Statistics sheet is an annual operational
            # summary.  Build it from the normalized records without changing
            # any evidence, custody, or audit data.
            cases=db.scalars(select(Case)).all(); evidence=db.scalars(select(Evidence)).all()
            agencies={a.id:a for a in db.scalars(select(Agency)).all()}
            lookups={x.id:x for x in db.scalars(select(Lookup)).all()}
            intakes={x.evidence_id:x for x in db.scalars(select(EvidenceIntake)).all()}
            acquisitions=db.scalars(select(Acquisition)).all(); examinations=db.scalars(select(Examination)).all()
            activities=db.scalars(select(AcquisitionActivity)).all(); components=db.scalars(select(Component)).all()
            case_by_id={x.id:x for x in cases}; evidence_by_id={x.id:x for x in evidence}
            span=ReportingPeriod(request.query_params,utc(now()).astimezone(EASTERN))
            dates=[x.received for x in cases+evidence]+[x.started for x in acquisitions+examinations]+[x.at for x in activities if x.kind=='Unlock']
            years=sorted({utc(t).astimezone(EASTERN).year for t in dates if t},reverse=True)
            year_ok=span.includes
            def label(obj_id): return lookups.get(obj_id).label if obj_id in lookups else ''
            selected_evidence=[e for e in evidence if year_ok(e.received)]
            selected_ids={e.id for e in selected_evidence}
            selected_acq=[a for a in acquisitions if year_ok(a.started)]
            selected_exams=[x for x in examinations if year_ok(x.started)]
            case_for={e.id:case_by_id.get(e.case_id) for e in evidence}
            cats=(('Phones',('mobile phone','cell phone')),('Tablets',('tablet',)),('Laptop',('laptop',)),('Desktop',('desktop',)),('Ext. Drive',('hard disk','solid state','external','ext. hard')),('Thumbdrive',('usb flash','thumb','usb drive')),('Media Card',('memory card','sd card')),('SIM Card',('sim card','sim only')),('IoT Device',('iot','smartwatch','wearable')),('Social Media',('social media',)),('Cloud Data',('cloud',)),('Phone Records',('phone records','tower dump')),('Video Exam',('video','audio')))
            def category_count(keys): return sum(any(k in label(e.type_id).lower() for k in keys) for e in selected_evidence)
            volume=component_volume(components,selected_ids)
            def contains_passware(x): return 'passware' in ' '.join(str(v or '') for v in (x.tool,x.additional_tools)).lower()
            def tool_count(name): return sum(name in label(a.tool_id).lower() for a in selected_acq)
            unlocks=sum(1 for x in activities if year_ok(x.at) and x.kind.lower()=='unlock')
            warrants=sum(1 for e in selected_evidence if 'search warrant' in str(intakes.get(e.id).legal_process if intakes.get(e.id) else '').lower())
            annual_summary={'total_exams':len(selected_exams),'total_volume':volume,'graykey':tool_count('graykey'),'inseyets':tool_count('inseyets'),'unlocks':unlocks,'warrants':warrants,'passware':sum(contains_passware(x) for x in selected_exams)}
            annual_rows=[]
            if span.start:
                years=list(range(int(span.end[:4]),int(span.start[:4])-1,-1))
            elif span.year!='all':
                years=[int(span.year)]
            for y in years:
                ye=[e for e in selected_evidence if e.received and utc(e.received).astimezone(EASTERN).year==y]; yi={e.id for e in ye}
                ya=[a for a in selected_acq if a.started and utc(a.started).astimezone(EASTERN).year==y]; yx=[x for x in selected_exams if x.started and utc(x.started).astimezone(EASTERN).year==y]
                annual_rows.append({'year':y,'exams':len(yx),'volume':component_volume(components,yi),'graykey':sum('graykey' in label(a.tool_id).lower() for a in ya),'inseyets':sum('inseyets' in label(a.tool_id).lower() for a in ya),'unlocks':sum(1 for z in activities if span.includes(z.at) and utc(z.at).astimezone(EASTERN).year==y and z.kind.lower()=='unlock'),'warrants':sum(1 for e in ye if 'search warrant' in str(intakes.get(e.id).legal_process if intakes.get(e.id) else '').lower())})
            mix_rows=[(name,category_count(keys)) for name,keys in cats]
            agency_map={}
            for e in selected_evidence:
                c=case_for.get(e.id); a=agencies.get(c.agency_id) if c else None
                if a: agency_map[a.name]=agency_map.get(a.name,0)+1
            agency_rows=sorted(agency_map.items(),key=lambda x:(-x[1],x[0].lower()))
            extraction_rows={}
            for a in selected_acq:
                name=label(a.tool_id) or 'Unspecified'
                extraction_rows[name]=extraction_rows.get(name,0)+1
            extraction_rows=sorted(extraction_rows.items(),key=lambda x:(-x[1],x[0].lower()))
            legal_rows={}
            for e in selected_evidence:
                name=intakes.get(e.id).legal_process if intakes.get(e.id) else 'Not recorded'; legal_rows[name]=legal_rows.get(name,0)+1
            legal_rows=sorted(legal_rows.items(),key=lambda x:(-x[1],x[0].lower()))
            from app.statistics_backlog import summarize
            backlog=summarize(evidence,db.scalars(select(Audit).where(Audit.action=='whiteboard_updated')).all(),span,now())
            return render('statistics.html',u=u,s=s,active='Statistics',status_rows=statistics_status_rows(status_rows),type_rows=type_rows,examiner_rows=examiner_rows,case_rows=case_rows,span=span,annual_summary=annual_summary,annual_rows=annual_rows,mix_rows=mix_rows,agency_rows=agency_rows,extraction_rows=extraction_rows,legal_rows=legal_rows,**backlog)
    if index<1 or index>=len(NAV)-1: raise HTTPException(404,'Module not found')
    with DB() as db:
        u,s=auth(db,request);return render('module.html',u=u,s=s,active=NAV[index])

@app.get('/statistics/export')
def statistics_export(request:Request, period:str='yearly', year:str='all'):
    """Export the case-log Statistics measures as a CSV without mutating records."""
    with DB() as db:
        u,s=auth(db,request)
        if period not in ('monthly','yearly'): raise HTTPException(400,'Choose monthly or yearly statistics')
        evidence=db.scalars(select(Evidence)).all(); intakes={x.evidence_id:x for x in db.scalars(select(EvidenceIntake)).all()}
        acquisitions=db.scalars(select(Acquisition)).all(); examinations=db.scalars(select(Examination)).all(); activities=db.scalars(select(AcquisitionActivity)).all()
        lookups={x.id:x for x in db.scalars(select(Lookup)).all()}; components=db.scalars(select(Component)).all()
        def label(i): return lookups[i].label.lower() if i in lookups else ''
        span=ReportingPeriod(request.query_params,utc(now()).astimezone(EASTERN))
        def bucket(dt):
            if not span.includes(dt):return None
            dt=utc(dt).astimezone(EASTERN)
            return f'{dt.year:04d}' if period=='yearly' else f'{dt.year:04d}-{dt.month:02d}'
        dates=[e.received for e in evidence]+[x.started for x in acquisitions+examinations]+[x.at for x in activities if x.kind=='Unlock']
        buckets=sorted({bucket(t) for t in dates if span.includes(t)})
        out=io.StringIO(); w=csv.writer(out); w.writerow(['Period','Total examinations','Storage volume (GB)','Phones','Tablets','Laptop','Desktop','External drives','Thumb drives','Media cards','SIM cards','IoT devices','Social media','Cloud data','Phone records','Video exams','GrayKey','Inseyets','Unlocks','Search warrants','Passware decryptions'])
        cats=(('mobile phone','cell phone'),('tablet',),('laptop',),('desktop',),('hard disk','solid state','external','ext. hard'),('usb flash','thumb','usb drive'),('memory card','sd card'),('sim card','sim only'),('iot','smartwatch','wearable'),('social media',),('cloud',),('phone records','tower dump'),('video','audio'))
        for b in buckets:
            es=[e for e in evidence if bucket(e.received)==b]; ids={e.id for e in es}; ac=[a for a in acquisitions if bucket(a.started)==b]; ex=[x for x in examinations if bucket(x.started)==b]
            def cat(keys):return sum(any(k in label(e.type_id) for k in keys) for e in es)
            vol=component_volume(components,ids)
            warrants=sum('search warrant' in str(intakes.get(e.id).legal_process if intakes.get(e.id) else '').lower() for e in es)
            passware=sum('passware' in (str(x.tool or '')+' '+str(x.additional_tools or '')).lower() for x in ex)
            w.writerow([b,len(ex),vol,*[cat(k) for k in cats],sum('graykey' in label(a.tool_id) for a in ac),sum('inseyets' in label(a.tool_id) for a in ac),sum(bucket(z.at)==b and z.kind.lower()=='unlock' for z in activities),warrants,passware])
        audit(db,u,'statistics_exported','statistics',detail={'period':period,'range':span.slug,'year':year,'buckets':len(buckets)});db.commit()
        return Response(out.getvalue(),media_type='text/csv',headers={'Content-Disposition':f'attachment; filename="dfl-statistics-{period}-{span.slug}.csv"'})

@app.get('/statistics/report')
def statistics_report(request:Request, year:str='all', month:str=''):
    """Print-friendly supervisor/stakeholder statistics report."""
    with DB() as db:
        u,s=auth(db,request)
        unit_snapshots.consistent(db)
        if year!='all' and (len(year)!=4 or not year.isdecimal()): raise HTTPException(400,'Choose a valid reporting year')
        evidence=db.scalars(select(Evidence)).all(); cases=db.scalars(select(Case)).all(); agencies={a.id:a for a in db.scalars(select(Agency)).all()}
        lookups={x.id:x for x in db.scalars(select(Lookup)).all()}; intakes={x.evidence_id:x for x in db.scalars(select(EvidenceIntake)).all()}
        acquisitions=db.scalars(select(Acquisition)).all(); examinations=db.scalars(select(Examination)).all(); activities=db.scalars(select(AcquisitionActivity)).all(); components=db.scalars(select(Component)).all()
        case_map={x.id:x for x in cases}; label=lambda i: lookups[i].label if i in lookups else 'Not recorded'
        span=ReportingPeriod(request.query_params,utc(now()).astimezone(EASTERN))
        ok=span.includes
        events=db.execute(select(Audit.action,Audit.at,Audit.object_id).where(
            Audit.object_type=='publication',Audit.action.in_(['publication_finalize','publication_delivery'])))
        activity=[(action,t,rid) for action,t,rid in events if ok(t)]
        operations=[('Cases received',sum(bool(ok(c.received)) for c in cases)),
                    ('Evidence items received',len([e for e in evidence if ok(e.received)])),
                    ('Acquisition attempts',sum(bool(ok(a.started)) for a in acquisitions)),
                    ('Distinct reports finalized',len({rid for action,t,rid in activity if action=='publication_finalize' and rid})),
                    ('Report deliveries recorded',sum(action=='publication_delivery' for action,t,rid in activity))]
        es=[e for e in evidence if ok(e.received)]; ids={e.id for e in es}; ac=[x for x in acquisitions if ok(x.started)]; ex=[x for x in examinations if ok(x.started)]
        def count_type(*keys): return sum(any(k in label(e.type_id).lower() for k in keys) for e in es)
        mix=[('Phones',count_type('mobile phone','cell phone')),('Tablets',count_type('tablet')),('Laptops',count_type('laptop')),('Desktops',count_type('desktop')),('External drives',count_type('hard disk','solid state','external','ext. hard')),('Thumb drives',count_type('usb flash','thumb','usb drive')),('Media cards',count_type('memory card','sd card')),('SIM cards',count_type('sim card','sim only')),('IoT devices',count_type('iot','smartwatch','wearable')),('Social media',count_type('social media')),('Cloud data',count_type('cloud')),('Phone records',count_type('phone records','tower dump')),('Video exams',count_type('video','audio'))]
        agency={}; tools={}; legal={}; status={}
        categories=db.scalars(select(GrantCategory).where(GrantCategory.active==True).order_by(GrantCategory.name)).all()
        links=db.scalars(select(GrantCaseType)).all()
        category_by_id={category.id:category.name for category in categories}
        mapped={}
        for link in links:
            if link.category_id in category_by_id: mapped.setdefault(link.case_type_id,[]).append(category_by_id[link.category_id])
        grants={category.name:0 for category in categories}
        try:explicit=evidence_grants.overrides(db)
        except ValueError:raise HTTPException(409,'Grant history requires review.') from None
        for e in es:
            c=case_map.get(e.case_id); a=agencies.get(c.agency_id) if c else None; agency[a.name if a else 'Not recorded']=agency.get(a.name if a else 'Not recorded',0)+1
            status[e.status]=status.get(e.status,0)+1
            labels=([category_by_id[k] for k in explicit[e.id] if k in category_by_id] if e.id in explicit
                    else mapped.get(c.case_type_id if c else None,[]))
            for grant_name in labels: grants[grant_name]+=1
            i=intakes.get(e.id); lp=i.legal_process if i else 'Not recorded'; legal[lp]=legal.get(lp,0)+1
        for a in ac: tools[label(a.tool_id)]=tools.get(label(a.tool_id),0)+1
        volume=component_volume(components,ids)
        from app.statistics_backlog import summarize
        generated=utc(now()).astimezone(EASTERN)
        backlog=summarize(evidence,db.scalars(select(Audit).where(Audit.action=='whiteboard_updated')).all(),span,generated)
        data=dict(span=span,period_label=span.label,operations=operations,generated=generated,total_exams=len(ex),volume=volume,graykey=sum('graykey' in label(a.tool_id).lower() for a in ac),inseyets=sum('inseyets' in label(a.tool_id).lower() for a in ac),unlocks=sum(ok(z.at) and z.kind.lower()=='unlock' for z in activities),warrants=sum('search warrant' in str(intakes.get(e.id).legal_process if intakes.get(e.id) else '').lower() for e in es),passware=sum('passware' in (str(x.tool or '')+' '+str(x.additional_tools or '')).lower() for x in ex),mix=mix,agency_rows=sorted(agency.items(),key=lambda x:(-x[1],x[0])),tool_rows=sorted(tools.items(),key=lambda x:(-x[1],x[0])),legal_rows=sorted(legal.items(),key=lambda x:(-x[1],x[0])),status_rows=statistics_status_rows(sorted(status.items())),examiner_rows=[(f'{first} {last}',n) for first,last,n in current_workload(db)],grant_rows=list(grants.items()),**backlog)
        if request.query_params.get('format')=='pdf':
            from app.statistics_pdf import make_pdf
            pdf=make_pdf(data)
            audit(db,u,'statistics_pdf_exported','statistics',detail={'year':year,'range':span.slug,'bytes':len(pdf)});db.commit()
            return Response(pdf,media_type='application/pdf',headers={'Content-Disposition':f'attachment; filename="dfl-statistics-{span.slug}.pdf"'})
        return render('statistics_report.html',u=u,s=s,active='Statistics',**data)
@app.get('/profile')
def profile(request:Request):
    with DB() as db:
        u,s=auth(db,request);return render('profile.html',u=u,s=s,active='Profile')
@app.post('/theme')
async def theme(request:Request):
    with DB() as db:
        u,s=auth(db,request);f=await form(request,s);v=f.get('theme');
        if v not in ('light','dark'): raise HTTPException(400,'Invalid theme')
        u.theme=v;db.commit();return redirect('/profile')
@app.get('/password')
def password_page(request:Request):
    with DB() as db:
        u,s=auth(db,request,allow_change=True);return render('password.html',u=u,s=s,active='Password')
def password_hash(pw):
    if not 14<=len(pw)<=128: raise HTTPException(400,'Password must be 14–128 characters')
    return PH.hash(pw)
@app.post('/password')
async def change_password(request:Request):
    with DB() as db:
        u,s=auth(db,request,allow_change=True);f=await form(request,s);old=str(f.get('current',''));new=str(f.get('new',''))
        try: valid=len(old)<=128 and PH.verify(u.password_hash,old)
        except VerificationError: valid=False
        if not valid: raise HTTPException(400,'Incorrect current password')
        if new!=f.get('confirm') or new==old: raise HTTPException(400,'Passwords must match and differ from current password')
        u.password_hash=password_hash(new);u.must_change=False;db.execute(delete(Session).where(Session.user_id==u.id));audit(db,u,'password_changed','user',u.id);db.commit()
    r=redirect('/login');r.delete_cookie(COOKIE,path='/',secure=SECURE);return r
@app.get('/admin')
def admin(request: Request):
    with DB() as db:
        u, s = auth(db, request, manager=True)
        return render('admin.html', u=u, s=s, active='Administration', page='home')


def installation_page(u,s,*,result=None,code=200):
    from app.year import available_years
    try:
        years=available_years()
    except HTTPException:
        years=None
    proposed=now().astimezone(EASTERN).year
    while years and proposed in years and proposed<9999:
        proposed+=1
    response=render('site.html',u=u,s=s,active='Administration',years=years,
                    proposed=proposed,year_result=result,failed=code!=200)
    response.status_code=code
    return response

@app.get('/admin/operations')
def site_details(request: Request):
    with DB() as db:
        u,s=auth(db,request,manager=True)
        return installation_page(u,s)

@app.post('/admin/operations/evidence')
async def prepare_evidence_year(request:Request):
    from app import storage
    from app.year import prepare_year
    from starlette.concurrency import run_in_threadpool
    with DB() as db:
        u,s=auth(db,request,manager=True)
        f=await form(request,s)
        def number(key):
            values=f.getlist(key)
            if key=='copy_from' and values in ([],['']):
                return None
            value=str(values[0]) if len(values)==1 else ''
            if len(value)!=4 or not value.isascii() or not value.isdigit() or int(value)<1900:
                raise HTTPException(400,'Enter one four-digit year from 1900 to 9999.')
            return int(value)
        year,source=number('year'),number('copy_from')
        try:
            await run_in_threadpool(prepare_year,storage.root(),year,copy_from=source)
        except HTTPException as exc:
            audit(db,u,'evidence_year_check_failed','evidence_year',str(year),
                  {'copy_from':source,'status':exc.status_code})
            db.commit()
            return installation_page(u,s,result=f'{year} check failed. {exc.detail}',code=exc.status_code)
        audit(db,u,'evidence_year_checked','evidence_year',str(year),{'copy_from':source})
        db.commit()
        return installation_page(u,s,result=f'{year} Evidence Files passed. The app copied the template into a temporary case, saved and read back files in all four intake locations, then removed the check files.')

@app.get('/brand.webp')
def brand_image():
    return Response(LOGO.read_bytes(), media_type='image/webp')

@app.get('/admin/users')
def personnel_admin(request: Request):
    with DB() as db:
        u, s = auth(db, request, manager=True)
        users = db.scalars(select(User).order_by(User.username)).all()
        return render('admin.html', u=u, s=s, active='Administration', page='users', users=users)

@app.get('/admin/grants')
def grants_admin(request:Request):
    with DB() as db:
        u,s=auth(db,request,manager=True)
        categories=db.scalars(select(GrantCategory).order_by(GrantCategory.name)).all()
        case_types=db.scalars(select(Lookup).where(Lookup.domain=='Case types').order_by(Lookup.label)).all()
        links={(x.category_id,x.case_type_id) for x in db.scalars(select(GrantCaseType))}
        return render('grant_settings.html',u=u,s=s,active='Administration',categories=categories,case_types=case_types,grant_links=links)

@app.post('/admin/grants')
async def grant_add(request:Request):
    with DB() as db:
        u,s=auth(db,request,manager=True);f=await form(request,s)
        name=required(f,'name',120)
        category=GrantCategory(name=name);db.add(category)
        try:
            db.flush();audit(db,u,'grant_category_created','grant_category',category.id,{'name':name});db.commit()
        except IntegrityError: db.rollback();raise HTTPException(409,'Grant category already exists')
    return redirect('/admin/grants')

@app.post('/admin/grants/{category_id}')
async def grant_change(category_id:str,request:Request):
    with DB() as db:
        u,s=auth(db,request,manager=True);f=await form(request,s)
        category=db.get(GrantCategory,category_id,with_for_update=True)
        if not category: raise HTTPException(404,'Grant category not found')
        action=str(f.get('action',''))
        if action=='toggle':
            category.active=not category.active
            audit(db,u,'grant_category_toggled','grant_category',category.id,{'active':category.active})
        elif action in ('link','unlink'):
            case_type=db.get(Lookup,str(f.get('case_type_id','')))
            if not case_type or case_type.domain!='Case types' or (action=='link' and not case_type.active): raise HTTPException(400,'Select a valid case type')
            key=(category.id,case_type.id);link=db.get(GrantCaseType,key)
            if action=='link' and not link: db.add(GrantCaseType(category_id=category.id,case_type_id=case_type.id))
            if action=='unlink' and link: db.delete(link)
            audit(db,u,'grant_case_type_'+action,'grant_category',category.id,{'case_type_id':case_type.id})
        else: raise HTTPException(400,'Unknown grant action')
        db.commit()
    return redirect('/admin/grants')


def lookup_admin_path(domain):
    return '/admin/lookups?' + urlencode({'domain': domain})


def lookup_can_toggle(obj):
    if obj.domain not in SEEDS or obj.domain in LOCKED:
        return False
    if obj.domain == 'Case types':
        return obj.label not in ('Child Exploitation / CSAM', 'Human Trafficking')
    if obj.domain == 'Storage locations':
        return obj.label not in SEEDS['Storage locations'].split(';')
    return True


@app.get('/admin/lookups')
def workflow_admin(request: Request, domain: str | None = None):
    with DB() as db:
        u, s = auth(db, request, manager=True)
        context = dict(u=u, s=s, active='Administration')
        if domain is None:
            return render('admin.html', **context, page='lookups',
                          editable_domains=sorted(SEEDS.keys() - LOCKED),
                          protected_domains=sorted(SEEDS.keys() & LOCKED))
        if domain not in SEEDS:
            raise HTTPException(404, 'Workflow setting not found')
        selections = db.scalars(select(Lookup).where(Lookup.domain == domain).order_by(Lookup.label)).all()
        return render('admin.html', **context, page='domain', domain=domain,
                      domain_editable=domain not in LOCKED, selections=selections,
                      can_toggle=lookup_can_toggle)


def required(f,key,n):
    v=str(f.get(key,'')).strip()
    if not v or len(v)>n: raise HTTPException(400,'Invalid '+key)
    return v
@app.post('/admin/users')
async def new_user(request:Request):
    with DB() as db:
        u,s=auth(db,request,manager=True);f=await form(request,s);vals={k:required(f,k,n) for k,n in [('username',80),('first_name',100),('last_name',100),('rank',100),('department',200),('email',254)]};vals['username']=vals['username'].lower();role=f.get('role')
        if role not in ('manager','examiner') or '@' not in vals['email']: raise HTTPException(400,'Invalid role or email')
        a=User(**vals,role=role,password_hash=password_hash(str(f.get('password',''))),must_change=True);db.add(a)
        try: db.flush();audit(db,u,'user_created','user',a.id,{'username':a.username,'role':a.role});db.commit()
        except IntegrityError: db.rollback();raise HTTPException(409,'Username already exists')
    return redirect('/admin/users')
@app.post('/admin/users/{id}')
async def user_change(id:str,request:Request):
    with DB() as db:
        u,s=auth(db,request,manager=True);f=await form(request,s);a=db.get(User,id,with_for_update=True)
        if not a: raise HTTPException(404,'Account not found')
        action=f.get('action');detail={}
        if action=='toggle':
            if a.id==u.id: raise HTTPException(400,'Cannot deactivate own account')
            detail={'previous':a.active,'new':not a.active};a.active=not a.active
        elif action=='role':
            role=f.get('role')
            if role not in ('manager','examiner') or a.id==u.id: raise HTTPException(400,'Invalid role change')
            detail={'previous':a.role,'new':role};a.role=role
        elif action=='reset': a.password_hash=password_hash(str(f.get('password','')));a.must_change=True
        else: raise HTTPException(400,'Unknown action')
        db.execute(delete(Session).where(Session.user_id==a.id));audit(db,u,'user_'+action,'user',a.id,detail);db.commit()
    return redirect('/admin/users')
LOCKED={'Case statuses','Evidence statuses','FER statuses','Priorities','Requested services'}
@app.post('/admin/lookups')
async def lookup_add(request:Request):
    with DB() as db:
        u,s=auth(db,request,manager=True);f=await form(request,s);domain=required(f,'domain',80);label=required(f,'label',200)
        if domain not in SEEDS or domain in LOCKED: raise HTTPException(400,'Protected or unknown domain')
        obj=Lookup(domain=domain,label=label);db.add(obj)
        try: db.flush();audit(db,u,'lookup_created','lookup',obj.id,{'domain':domain,'label':label});db.commit()
        except IntegrityError: db.rollback();raise HTTPException(409,'Selection already exists')
    return redirect(lookup_admin_path(domain))
@app.post('/admin/lookups/{id}')
async def lookup_toggle(id:str,request:Request):
    with DB() as db:
        u,s=auth(db,request,manager=True);await form(request,s);obj=db.get(Lookup,id,with_for_update=True)
        if not obj or not lookup_can_toggle(obj): raise HTTPException(400,'Protected or unknown selection')
        if obj.domain=='Storage locations':
            if obj.active:
                from app.custody import latest
                for evidence,intake in db.execute(select(Evidence,EvidenceIntake).join(EvidenceIntake,EvidenceIntake.evidence_id==Evidence.id).where(EvidenceIntake.physical==True)):
                    current=latest(db,evidence.id)
                    if (current.after.get('location_id') if current else intake.storage_id)==obj.id:raise HTTPException(409,'Storage location is in use; move evidence before deactivating it')
        old=obj.active;obj.active=not old;audit(db,u,'lookup_toggled','lookup',obj.id,{'previous':old,'new':obj.active});db.commit()
    return redirect(lookup_admin_path(obj.domain))
def person_name(user):
    return f'{user.first_name} {user.last_name}' if user else None

def audit_view(db,e,username=None):
    actor=db.get(User,e.actor_id) if e.actor_id else None
    action={'evidence_registered':'Evidence Registered','evidence_updated':'Evidence Record Updated','case_created':'Case Created','case_updated':'Case Record Updated','user_created':'User Account Created','user_role':'User Role Changed','user_reset':'Password Reset','login':'Sign In','logout':'Sign Out','login_failed':'Failed Sign In','password_changed':'Password Changed','audit_export':'Audit Exported','lookup_created':'Dropdown Selection Created','bootstrap_manager':'Initial Lab Manager Created'}.get(e.action,e.action.replace('_',' ').title())
    detail=e.detail or {}
    if e.action=='lookup_toggled': action='Dropdown Selection Activated' if detail.get('new') else 'Dropdown Selection Deactivated'
    if e.action=='user_toggle': action='User Account Activated' if detail.get('new') else 'User Account Deactivated'
    if e.action=='case_updated' and 'primary_examiner_id' in detail.get('changes',{}): action='Primary Examiner Reassigned' if len(detail['changes'])==1 else 'Case Updated / Examiner Reassigned'
    labels={'agency_id':'Requesting agency','case_type_id':'Case type','primary_examiner_id':'Primary examiner','incident_number':'Agency case number','aoj':LAB['reference_label'],'fpr':LAB['federal_label'],'admin_notes':'Case administrative notes','nas_folder':'Manual folder reference','received':'Received','expected_completion':'Expected completion','name':'Case name','case_id':'Case','item_number':'Evidence number','type_id':'Evidence type','examiner_id':'Assigned examiner','receiver_id':'Receiving personnel','service_id':'Requested service','storage_id':'Location at receipt','packaging_id':'Packaging','physical':'Physical evidence','legal_process':'Legal process','legal_reference':'Legal process reference'}
    def display(k,v):
        if v is None: return '—'
        if k in ('primary_examiner_id','examiner_id','receiver_id'): return person_name(db.get(User,v)) or v
        if k=='case_id':
            row=db.get(Case,v);return f'{row.incident_number} · {row.name}' if row else v
        if k in ('agency_id','case_type_id','type_id','service_id','storage_id','packaging_id'):
            row=db.get(Agency if k=='agency_id' else Lookup,v);return (row.name if k=='agency_id' else row.label) if row else v
        if k in ('received','expected_completion'):
            try: return T.filters['display_time'](datetime.fromisoformat(v)) if k=='received' else T.filters['display_date'](date.fromisoformat(v))
            except (ValueError,TypeError): pass
        if isinstance(v,bool): return 'Yes' if v else 'No'
        return str(v)
    if e.object_type=='submission':
        from app.submissions import COMMON_TEXT
        labels.update(COMMON_TEXT)
        # Keep verbose draft snapshots in the expandable technical record.
        detail={k:v for k,v in detail.items() if k not in ('shared_information','previous_draft','new_draft')}
    if e.object_type=='evidence':
        from app.intake import TECH_FIELDS
        labels.update({'tech_'+k:v for k,v in TECH_FIELDS.items()})
        if e.action=='evidence_updated' and 'examiner_id' in detail.get('changes',{}): action='Evidence Examiner Reassigned' if len(detail['changes'])==1 else 'Evidence Updated / Examiner Reassigned'
    changes=[]; fields=[]
    if isinstance(detail.get('changes'),dict):
        changes=[(labels.get(k,k.replace('_',' ').title()),display(k,v.get('previous')),display(k,v.get('new'))) for k,v in detail['changes'].items()]
    elif 'previous' in detail and 'new' in detail: changes=[('Value',display('',detail['previous']),display('',detail['new']))]
    else: fields=[(labels.get(k,k.replace('_',' ').title()),display(k,v)) for k,v in detail.items() if k!='reason']
    obj=e.object_id or ''
    if e.object_type=='case' and obj:
        c=db.get(Case,obj);obj=f'{c.incident_number} · {c.name}' if c else obj
    elif e.object_type=='submission' and obj:
        sub=db.get(EvidenceSubmission,obj);c=db.get(Case,sub.case_id) if sub else None;obj=f'{c.incident_number} · Submission {sub.created.strftime("%Y-%m-%d")} · {sub.id[:8]}' if c else obj
    elif e.object_type=='evidence' and obj:
        item=db.get(Evidence,obj);c=db.get(Case,item.case_id) if item else None;obj=f'{c.incident_number} · Item {item.item_number} · {item.description}' if c else obj
    elif e.object_type in ('user','authentication') and obj: obj=person_name(db.get(User,obj)) or obj
    elif e.object_type=='lookup' and obj:
        l=db.get(Lookup,obj);obj=l.label if l else obj
    return dict(event=e,actor=person_name(actor) or username or 'Unauthenticated / system',action=action,record=obj or e.object_type,changes=changes,fields=fields,reason=detail.get('reason'))

@app.get('/admin/audit')
def audit_page(request:Request,q:str='',actor:str='',action:str='',case_id:str='',start:str='',end:str='',page:int=1,export:bool=False):
    with DB() as db:
        u,s=auth(db,request,manager=True);q=q.strip()[:250];page=max(1,min(page,100000));stmt=select(Audit,User.username).outerjoin(User,Audit.actor_id==User.id)
        if q:
            matching_cases=select(Case.id).where(or_(Case.name.icontains(q,autoescape=True),Case.incident_number.icontains(q,autoescape=True)))
            stmt=stmt.where(or_(Audit.action.icontains(q,autoescape=True),Audit.object_id.icontains(q,autoescape=True),((Audit.object_type.not_in(['evidence','submission'])) & cast(Audit.detail,Text).icontains(q,autoescape=True)),User.username.icontains(q,autoescape=True),User.first_name.icontains(q,autoescape=True),User.last_name.icontains(q,autoescape=True),(User.first_name+' '+User.last_name).icontains(q,autoescape=True),Audit.object_id.in_(matching_cases),Audit.object_id.in_(select(Evidence.id).where(Evidence.case_id.in_(matching_cases))),Audit.object_id.in_(select(EvidenceSubmission.id).where(EvidenceSubmission.case_id.in_(matching_cases))),Audit.object_id.in_(select(Evidence.id).where(or_(Evidence.item_number.icontains(q,autoescape=True),Evidence.description.icontains(q,autoescape=True))))))
        if actor: stmt=stmt.where(Audit.actor_id==actor)
        if action: stmt=stmt.where(Audit.action==action)
        if case_id: stmt=stmt.where(or_((Audit.object_type=='case') & (Audit.object_id==case_id),(Audit.object_type=='evidence') & Audit.object_id.in_(select(Evidence.id).where(Evidence.case_id==case_id)),(Audit.object_type=='submission') & Audit.object_id.in_(select(EvidenceSubmission.id).where(EvidenceSubmission.case_id==case_id))))
        try:
            if start: stmt=stmt.where(Audit.at>=datetime.combine(date.fromisoformat(start),datetime.min.time(),EASTERN).astimezone(timezone.utc))
            if end: stmt=stmt.where(Audit.at<datetime.combine(date.fromisoformat(end)+timedelta(days=1),datetime.min.time(),EASTERN).astimezone(timezone.utc))
            if start and end and start>end: raise ValueError()
        except (ValueError,OverflowError): raise HTTPException(400,'Invalid audit date range')
        total=db.scalar(select(func.count()).select_from(stmt.subquery()));stmt=stmt.order_by(Audit.at.desc(),Audit.id.desc())
        if export:
            if total>10000: raise HTTPException(400,'Narrow filters to at most 10,000 events before export')
            output=io.StringIO();w=csv.writer(output);w.writerow(['Timestamp UTC','Actor','Action','Record','Object ID','Raw event','Details JSON'])
            def safe(v):
                v=str(v or '');return "'"+v if v.lstrip().startswith(('=','+','-','@')) or v.startswith(('\t','\r','\n')) else v
            export_rows=db.execute(stmt.limit(10001)).all()
            if len(export_rows)>10000: raise HTTPException(400,'Narrow filters to at most 10,000 events before export')
            for e,username in export_rows:
                v=audit_view(db,e,username);w.writerow([safe(x) for x in (utc(e.at).isoformat(),v['actor'],v['action'],v['record'],e.object_id,e.action,json.dumps(e.detail,ensure_ascii=False))])
            audit(db,u,'audit_export','audit',detail={'q':q,'actor':actor,'action':action,'case_id':case_id,'start':start,'end':end,'matched':len(export_rows)});db.commit()
            return Response(output.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="dfl-audit.csv"'})
        rows=[audit_view(db,e,username) for e,username in db.execute(stmt.offset((page-1)*50).limit(50))]
        return render('audit.html',u=u,s=s,active='Administration',rows=rows,total=total,page=page,q=q,actor=actor,action=action,case_id=case_id,start=start,end=end,actors=db.scalars(select(User).order_by(User.last_name,User.first_name)).all(),actions=db.scalars(select(Audit.action).distinct().order_by(Audit.action)).all(),cases_list=db.scalars(select(Case).order_by(Case.incident_number)).all(),query=request.url.replace(scheme='',netloc=''))

# Case management uses the existing Phase 1 schema.
from datetime import datetime, date
from zoneinfo import ZoneInfo
from sqlalchemy import or_
LAB=SITE
EASTERN=ZoneInfo(LAB['timezone'])
T.globals['lab']=LAB
from app.case_profile import PROFILE_FIELDS,current_profile,parse_profile,save_profile
T.filters['display_time']=lambda d: utc(d).astimezone(EASTERN).strftime('%m/%d/%Y %H:%M:%S') if d else '—'
T.filters['display_date']=lambda d: d.strftime('%m/%d/%Y') if d else '—'
def local_display(v):
    try:return datetime.fromisoformat(v).strftime('%m/%d/%Y %H:%M' if 'T' in v else '%m/%d/%Y')
    except (ValueError,TypeError):return v or '—'
T.filters['local_display']=local_display

PRIORITIES=('Critical','High','Normal','Low')
CASE_STATUSES=('Active','On Hold','Awaiting Pickup','Closed','Cancelled')
def local_time(d): return utc(d).astimezone(EASTERN).strftime('%Y-%m-%dT%H:%M')
T.filters['local_time']=local_time
def optional(f,k,n):
    v=str(f.get(k,'')).strip()
    if len(v)>n: raise HTTPException(400,'Invalid '+k)
    return v or None
def case_options(db,c=None):
    return dict(agencies=db.scalars(select(Agency).where(or_(Agency.active==True,Agency.id==c.agency_id) if c else Agency.active==True).order_by(Agency.name)).all(),types=db.scalars(select(Lookup).where(Lookup.domain=='Case types',or_(Lookup.active==True,Lookup.id==c.case_type_id) if c else Lookup.active==True).order_by(Lookup.label)).all(),examiners=db.scalars(select(User).where(or_(User.active==True,User.id==c.primary_examiner_id) if c else User.active==True).order_by(User.last_name,User.first_name)).all(),priorities=PRIORITIES,statuses=CASE_STATUSES)
def get_case(db,id,lock=False):
    c=db.get(Case,id,with_for_update=lock)
    if not c: raise HTTPException(404,'Case not found')
    return c
def case_values(db,f,c=None):
    v={k:required(f,k,n) for k,n in [('name',250),('agency_id',36),('incident_number',100),('case_type_id',36),('primary_examiner_id',36),('priority',20)]}
    a=db.get(Agency,v['agency_id']); t=db.get(Lookup,v['case_type_id']); e=db.get(User,v['primary_examiner_id'])
    if not a or not (a.active or c and a.id==c.agency_id): raise HTTPException(400,'Select an active agency')
    if not t or t.domain!='Case types' or not (t.active or c and t.id==c.case_type_id): raise HTTPException(400,'Select a valid case type')
    if not e or not (e.active or c and e.id==c.primary_examiner_id): raise HTTPException(400,'Select an active examiner')
    if v['priority'] not in PRIORITIES: raise HTTPException(400,'Invalid priority')
    v.update({k:optional(f,k,n) for k,n in [('aoj',100),('fpr',100),('nas_folder',1000),('admin_notes',10000)]})
    if len(f.getlist('fpr')) > 1:
        raise HTTPException(400,'Submit one FPR field per case.')
    if c and ('fpr' not in f or (not v['fpr'] and not c.fpr)):
        v['fpr']=c.fpr
    if v['fpr'] and (not c or v['fpr']!=c.fpr) and not v['fpr'].isprintable():
        raise HTTPException(400,'Use a single printable FPR number.')
    if not a.internal and LAB['require_external_reference'] and not v['aoj']: raise HTTPException(400,LAB['reference_label']+' is required for outside agency cases')
    if a.internal and not LAB['allow_internal_reference'] and v['aoj']: raise HTTPException(400,LAB['reference_label']+' applies only to outside agency cases')
    try:
        d=datetime.fromisoformat(required(f,'received',16))
        if d.tzinfo or d.strftime('%Y-%m-%dT%H:%M')!=f.get('received'): raise ValueError()
        # Reject ambiguous or nonexistent local times rather than silently choosing an offset.
        x=d.replace(tzinfo=EASTERN,fold=0); y=d.replace(tzinfo=EASTERN,fold=1)
        if x.utcoffset()!=y.utcoffset(): raise ValueError()
        v['received']=utc(c.received) if c and local_time(c.received)==f.get('received') else x.astimezone(timezone.utc)
        v['expected_completion']=date.fromisoformat(f['expected_completion']) if f.get('expected_completion') else None
    except (ValueError,TypeError): raise HTTPException(400,'Invalid date or ambiguous local time')
    return v
def case_revision(c,profile=None):
    return digest(repr(tuple((col.name,audit_value(getattr(c,col.name))) for col in Case.__table__.columns))+json.dumps(profile or {},sort_keys=True))
T.globals['case_revision']=case_revision
def audit_value(v): return v.isoformat() if isinstance(v,(datetime,date)) else v
@app.get('/cases')
def cases(request:Request,q:str='',status:str='',priority:str='',agency:str='',examiner:str='',page:int=1):
    with DB() as db:
        u,s=auth(db,request); q=q.strip()[:250]; page=max(1,min(page,100000)); stmt=select(Case,Agency.name,Lookup.label,User.first_name,User.last_name).join(Agency,Case.agency_id==Agency.id).join(Lookup,Case.case_type_id==Lookup.id).join(User,Case.primary_examiner_id==User.id)
        if q: stmt=stmt.where(or_(*(col.icontains(q,autoescape=True) for col in (Case.name,Case.incident_number,Case.aoj,Case.fpr,Agency.name))))
        if status: stmt=stmt.where(Case.status==status)
        if priority: stmt=stmt.where(Case.priority==priority)
        if agency: stmt=stmt.where(Case.agency_id==agency)
        if examiner: stmt=stmt.where(Case.primary_examiner_id==examiner)
        total=db.scalar(select(func.count()).select_from(stmt.subquery())); rows=db.execute(stmt.order_by(Case.received.desc(),Case.id).offset((page-1)*50).limit(50)).all()
        return render('cases.html',u=u,s=s,active='Cases',rows=rows,total=total,page=page,q=q,status=status,priority=priority,agency=agency,examiner=examiner,query=request.url.replace(scheme="",netloc=""),**case_options(db))
CASE_FIELDS=('name','agency_id','incident_number','aoj','fpr','case_type_id','primary_examiner_id','received','priority','expected_completion','nas_folder','admin_notes','status','reason')
def case_form_page(db,u,s,c=None,f=None,message=None,code=200,stale=False,online=None):
    values={k: '' for k in CASE_FIELDS}
    if c:
        values.update({k: str(getattr(c,k) or '') for k in CASE_FIELDS if k not in ('received','reason')})
        values['received']=local_time(c.received)
    else:
        values.update(received=local_time(now()),priority='Normal',primary_examiner_id=u.id)
    if f is not None: values.update({k:str(f.get(k,'')) for k in CASE_FIELDS})
    profile=current_profile(db,c.id) if c else {}
    values.update({'case_'+k:str(f.get('case_'+k,'')) if f is not None and 'case_'+k in f else profile.get(k,'') for k in PROFILE_FIELDS})
    options=case_options(db,c)
    mismatches=[]
    if online:
        for field, choices, attr in [('Agency',options['agencies'],'name'),('Case type',options['types'],'label')]:
            submitted=online['original'].get(field,'').strip()
            if submitted and not any(getattr(x,attr).casefold()==submitted.casefold() for x in choices):
                mismatches.append((field,submitted))
    r=render('case_form.html',online=online,mismatches=mismatches,u=u,s=s,active='Cases',c=c,v=values,message=message,stale=stale,revision=str(f.get('revision','')) if f is not None else case_revision(c,profile) if c else '',profile_fields=PROFILE_FIELDS,**options);r.status_code=code;return r
@app.get('/cases/new')
def case_new(request:Request):
    with DB() as db:
        u,s=auth(db,request);return case_form_page(db,u,s)

def prepare_saved_case(request,case_id,actor_id):
    """Only create evidence storage for a committed case, in its own transaction."""
    try:
        from app.storage import case_folder
        with DB() as db:
            u,_=auth(db,request,touch=False)
            c=get_case(db,case_id,True)
            if u.id==actor_id and c.status=='Active' and not c.nas_folder:
                case_folder(db,c,u)
                db.commit()
    except Exception as exc:
        # Never redirect a saved case back to the create form or log its contents.
        # The case page reports the missing binding and offers a guarded retry.
        import logging
        logging.getLogger(__name__).warning('Case saved. Evidence folder pending (%s).',type(exc).__name__)

@app.post('/cases/new')
async def case_create(request:Request):
    with DB() as db:
        u,s=auth(db,request);f=await form(request,s)
        try:
            v=case_values(db,f);profile=parse_profile(f);c=Case(**v,status='Active');db.add(c)
            db.flush();notices.assignment(db,u,c.id,None,c.primary_examiner_id,None);audit(db,u,'case_created','case',c.id,{k:audit_value(x) for k,x in v.items()});save_profile(db,c,u,profile);db.commit()
        except HTTPException as exc:
            db.rollback();return case_form_page(db,u,s,f=f,message=exc.detail,code=exc.status_code)
        except IntegrityError:
            db.rollback();return case_form_page(db,u,s,f=f,message='Duplicate agency case number or invalid reference',code=409)
        case_id,actor_id=c.id,u.id
    prepare_saved_case(request,case_id,actor_id)
    return redirect('/cases/'+case_id)

@app.post('/cases/{id}/prepare-folder')
async def retry_case_folder(id:str,request:Request):
    from app.storage import case_folder
    with DB() as db:
        u,s=auth(db,request,manager=True)
        f=await form(request,s)
        c=get_case(db,id,True)
        revision=str(f.get('revision',''))
        if len(f.getlist('revision'))!=1 or not revision.isascii() or not hmac.compare_digest(revision,case_revision(c,current_profile(db,id))):
            raise HTTPException(409,'The case changed. Reopen it and check its details before retrying folder setup.')
        if c.nas_folder or c.status not in ('Active','On Hold'):
            raise HTTPException(409,'Only active or on-hold cases without a manual folder reference can use automatic setup.')
        # Recheck history and ownership even if another request already succeeded.
        case_folder(db,c,u)
        db.commit()
    return redirect('/cases/'+id)

@app.get('/cases/{id}')
def case_detail(id:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,id); history=db.execute(select(Audit,User.username).outerjoin(User,Audit.actor_id==User.id).where(or_((Audit.object_type=='case') & (Audit.object_id==id),(Audit.object_type=='evidence') & Audit.object_id.in_(select(Evidence.id).where(Evidence.case_id==id)),(Audit.object_type=='submission') & Audit.object_id.in_(select(EvidenceSubmission.id).where(EvidenceSubmission.case_id==id)))).order_by(Audit.at.desc())).all()
        submissions=db.scalars(select(EvidenceSubmission).where(EvidenceSubmission.case_id==id).order_by(EvidenceSubmission.created.desc())).all()
        evidence=db.scalars(select(Evidence).where(Evidence.case_id==id).order_by(Evidence.item_number)).all()
        events=[audit_view(db,a,username) for a,username in history]
        def significant(x):
            a=x['event']; keys=set(a.detail.get('changes',{}))
            return a.action not in ('submission_item_added','submission_item_updated','submission_updated','submission_item_removed','intake_photo_added') and (a.action!='case_updated' or bool(keys & {'status','primary_examiner_id','priority'})) and (a.action!='evidence_updated' or bool(keys & {'examiner_id','storage_id','rack_slot','status','legal_process','legal_reference'}))
        def lookup_label(key):
            r=db.get(Lookup,key) if key else None;return r.label if r else '—'
        from app.scope_review import scope_context
        from app.custody import current_state
        ev_rows=[]
        for e in evidence:
            i=db.get(EvidenceIntake,e.id)
            si=db.scalar(select(SubmissionItem).where(SubmissionItem.evidence_id==e.id))
            sc=scope_context(db,db.get(EvidenceSubmission,si.submission_id),si) if si else dict(review=None,state='Scope review pending')
            ev_rows.append(dict(e=e,type=lookup_label(e.type_id),location=lookup_label(i.storage_id) if i else 'Not recorded',custody=current_state(db,e,i),examiner=person_name(db.get(User,e.examiner_id)),scope=sc))
        return render('case_detail.html',case_entries=bench_notes.manual_notes(db,c,case_only=True),note_id=bench_notes.uid,u=u,s=s,active='Cases',c=c,storage=db.get(CaseStorage,c.id),agency=db.get(Agency,c.agency_id),typ=db.get(Lookup,c.case_type_id),examiner=db.get(User,c.primary_examiner_id),history=[x for x in events if significant(x)],audit_history=events,submissions=submissions,evidence=evidence,ev_rows=ev_rows,profile=current_profile(db,id),profile_fields=PROFILE_FIELDS,submission_counts={x.id:db.scalar(select(func.count()).select_from(SubmissionItem).where(SubmissionItem.submission_id==x.id)) for x in submissions})
@app.get('/cases/{id}/edit')
def case_edit(id:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,id);return case_form_page(db,u,s,c)
@app.post('/cases/{id}/edit')
async def case_update(id:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);f=await form(request,s);c=get_case(db,id,True)
        profile=current_profile(db,c.id)
        if not hmac.compare_digest(str(f.get('revision','')),case_revision(c,profile)):
            return case_form_page(db,u,s,c,f,'Case changed since opening. Copy any unsaved text you need, then reload the current record before editing.',409,True)
        try:
            v=case_values(db,f,c);new_profile=parse_profile(f,old=profile);status=f.get('status')
            if v['agency_id']!=c.agency_id and db.scalar(select(func.count()).select_from(EvidenceSubmission).where(EvidenceSubmission.case_id==id)): raise HTTPException(400,'Agency cannot be changed after submission creation')
            if status=='Cancelled' and c.status!='Cancelled' and db.scalar(select(func.count()).select_from(EvidenceSubmission).where(EvidenceSubmission.case_id==id,EvidenceSubmission.state=='Draft')): raise HTTPException(400,'Cancel outstanding draft submissions first')
            if v['agency_id']!=c.agency_id and db.scalar(select(func.count()).select_from(Evidence).where(Evidence.case_id==id)): raise HTTPException(400,'Requesting agency cannot be changed after evidence registration until a correction workflow is approved')
            if status not in CASE_STATUSES: raise HTTPException(400,'Invalid status')
            if status=='Closed' and c.status!='Closed': raise HTTPException(400,'Use Evidence return & closure on the case record to check readiness.')
            if status=='Cancelled' and c.status!='Cancelled' and db.scalar(select(func.count()).select_from(Evidence).where(Evidence.case_id==id)): raise HTTPException(400,'Cannot cancel a case containing evidence until the evidence disposition workflow is implemented')
            v['status']=status;changes={}
            for k,x in v.items():
                old=getattr(c,k)
                if isinstance(old,datetime): old=utc(old)
                if old!=x: changes[k]={'previous':audit_value(old),'new':audit_value(x)}
            if changes:
                reason=optional(f,'reason',1000)
                if 'fpr' in changes:
                    # Evaluate the persisted assignment, never the proposed new examiner.
                    from app.examinations import _may_fpr
                    if not _may_fpr(u,c):
                        raise HTTPException(403,'Only a manager or the primary examiner may change an open case FPR.')
                    if not reason:
                        raise HTTPException(400,'Enter a reason for the FPR change.')
                consequential=('primary_examiner_id' in changes or ('status' in changes and (status=='Cancelled' or c.status in ('Cancelled','Closed'))))
                if consequential and not reason: raise HTTPException(400,'Enter a reason for examiner reassignment, cancellation or reopening')
                for k in changes: setattr(c,k,v[k])
                if 'primary_examiner_id' in changes:
                    notices.assignment(db,u,c.id,changes['primary_examiner_id']['previous'],c.primary_examiner_id,reason)
                audit(db,u,'case_updated','case',c.id,{'changes':changes,'reason':reason})
            save_profile(db,c,u,new_profile);db.commit()
        except HTTPException as exc:
            db.rollback();return case_form_page(db,u,s,c,f,exc.detail,exc.status_code)
        except IntegrityError:
            db.rollback();return case_form_page(db,u,s,c,f,'Duplicate agency case number or invalid reference',409)
        return redirect('/cases/'+id)

# Register Phase 2B.1 routes after shared application helpers are defined.
from app import intake

from app import submissions

from app import attachments
from app import scope_review

from app import custody

from app import whiteboard

from app import agencies, acquisitions
agencies.register_routes()

from app import examinations, bench_notes, report_preview, fer_drafts, fer_findings

from app import bench_export

from app import publication, pickup
from app import lab_admin
from app import inbox
from app.forms_excel import paper_inventory
T.globals["paper_inventory"]=paper_inventory

from app import professional_summary, validation_review

from app import unit_statistics, unit_snapshots, evidence_grants

from app import components
from app import tool_usage
