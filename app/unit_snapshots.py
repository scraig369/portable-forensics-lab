"""Append-only manager review copies. No grant submission or transmission."""
from hashlib import sha256
import time
import json
import re
from uuid import UUID, uuid4

from fastapi import HTTPException, Request, Response
from sqlalchemy import or_, select, text
from sqlalchemy.exc import IntegrityError
from starlette.datastructures import QueryParams

from app import unit_statistics as units
from app.db import DB
from app.main import app, auth, form, redirect, render
from app.models import Audit, GrantCategory, GrantCaseType, Lookup, User, now
from app.statistics_backlog import EASTERN, utc

VERSION='first-completion-v2'
BASE='/statistics/units/snapshots'
EVENT='statistics_snapshot_saved'
KIND='statistics_snapshot'
ERROR='Saved statistics could not be verified.'
KEYS={'units','parents','cases','unlock_events','successful_devices','advanced','assisted'}
RULES=[
    'A unit counts once at its first qualifying completion in lab time.',
    'A physical drive counts separately. Its computer chassis contributes no unit.',
    'Actual SIM work and the legacy physical presence comparison are separate.',
    'Unlocks and performed advanced actions use event dates. Assistance uses acquisition start.',
    'Item overrides take precedence. Only active grants count. Combined values use distinct keys.',
]


def consistent(db):
    # auth() has committed the session touch. Start a single read view for all report queries.
    if db.get_bind().dialect.name=='postgresql':
        db.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ'))


def digest(value):
    encoded=json.dumps(value,ensure_ascii=True,separators=(',',':'),sort_keys=True,allow_nan=False)
    return sha256(encoded.encode()).hexdigest()


def current(db,span):
    try:
        return units.summary(db,span)
    except ValueError:
        raise HTTPException(409,'Grant history requires review.') from None


def payload(db,span,report):
    # Capture actual labels and current classification rules. Retain no evidence IDs in this record.
    rows=db.execute(select(GrantCategory.name,Lookup.label).select_from(GrantCategory)
        .outerjoin(GrantCaseType,GrantCaseType.category_id==GrantCategory.id)
        .outerjoin(Lookup,GrantCaseType.case_type_id==Lookup.id).where(GrantCategory.active.is_(True)))
    mapping={}
    for name,label in rows:
        mapping.setdefault(name,[])
        if label is not None:mapping[name].append(label)
    from app.evidence_grants import overrides
    items=overrides(db)
    return dict(version=VERSION,query=span.query,period=span.label,slug=span.slug,rules=RULES,
                defaults={k:sorted(v) for k,v in mapping.items()},
                item_rule_digest=digest({k:sorted(v) for k,v in items.items()}),report=report)


def preview(db,span,report):
    return dict(token=str(uuid4()),digest=digest(payload(db,span,report)))


def valid_token(value):
    try:
        key=UUID(value)
        return key.version==4 and str(key)==value
    except (ValueError,TypeError,AttributeError):
        return False


def require(valid):
    if not valid:raise ValueError(ERROR)


def binding(row,detail):
    return digest([row.id,row.actor_id,utc(row.at).isoformat(),detail])


def verify(row):
    try:
        require(row.action==EVENT and row.object_type==KIND and row.object_id==row.id and
                valid_token(row.id) and row.actor_id and row.at)
        d=row.detail
        require(type(d) is dict and set(d)=={'author','value','digest','csv','sha256','binding'})
        require(isinstance(d['author'],str) and d['author'].strip())
        require(binding(row,{k:v for k,v in d.items() if k!='binding'})==d['binding'])
        data=d['value']
        require(digest(data)==d['digest'] and data['version']==VERSION and data['rules']==RULES)
        require(set(data)=={'version','query','period','slug','rules','defaults','item_rule_digest','report'})
        require(re.fullmatch('[a-f0-9]{64}',data['item_rule_digest']))
        span=units.stats_period(QueryParams(data['query']),utc(row.at).date())
        require((span.query,span.slug,span.label)==(data['query'],data['slug'],data['period']))
        report=data['report']
        require(set(report)=={'totals','grants','combined'})
        t=report['totals']
        require(set(t)=={k for k,_ in units.COLUMNS})
        for k,v in t.items():
            if k=='capacity_gb':require(v is None or isinstance(v,str) and re.fullmatch(r'[0-9]+\.[0-9]{3}',v))
            else:require(type(v) is int and v>=0)
        require(t['units']+t['repeats']+t['unresolved']==t['sessions'])
        require(t['unlock_events']==t['unlock_success']+t['unlock_failed']+t['unlock_unknown'])
        require(t['cases']<=t['parents']<=t['units'] and t['unknown_capacity']<=t['drives']<=t['units'])
        require(type(report['grants']) is list and set(report['combined'])==KEYS)
        names=[]
        for r in report['grants']:
            require(set(r)==KEYS|{'name'} and isinstance(r['name'],str))
            names.append(r['name'])
        require(len(set(names))==len(names) and set(names)==set(data['defaults']))
        for labels in data['defaults'].values():
            require(isinstance(labels,list) and all(type(v) is str for v in labels) and labels==sorted(labels))
        for r in [report['combined'],*report['grants']]:
            require(all(type(r[k]) is int and 0<=r[k]<=report['combined'][k]<=t[k] for k in KEYS))
            require(r['cases']<=r['parents']<=r['units'] and r['successful_devices']<=r['unlock_events'])
        for k in KEYS:require(report['combined'][k]<=sum(g[k] for g in report['grants']))
        content=d['csv'].encode('utf-8')
        require(sha256(content).hexdigest()==d['sha256'] and content==units.export(report,span))
        return d
    except (KeyError,AttributeError,ValueError,TypeError,HTTPException,IndexError,OverflowError):
        raise ValueError(ERROR) from None


def records():
    return select(Audit).where(or_(Audit.action==EVENT,Audit.object_type==KIND))


def validate_snapshots(db):
    users=set(db.scalars(select(User.id)))
    saved={}
    for row in db.scalars(records().execution_options(yield_per=32)):
        require(row.actor_id in users)
        saved[row.id]=(verify(row)['sha256'],utc(row.at))
    downloads=select(Audit).filter_by(action='statistics_snapshot_downloaded')
    for row in db.scalars(downloads.execution_options(yield_per=64)):
        require(row.actor_id in users and row.object_type=='statistics' and row.object_id in saved)
        pin,stamp=saved[row.object_id]
        require(row.detail=={'sha256':pin} and row.at and utc(row.at)>=stamp)
    return {'saved':len(saved)}


def checked(db,row):
    if not row or (row.action!=EVENT and row.object_type!=KIND):raise HTTPException(404,'Review unavailable.')
    if not db.get(User,row.actor_id):raise HTTPException(409,ERROR)
    try:return verify(row)
    except ValueError:raise HTTPException(409,ERROR) from None


def previous(db,existing,u,expected,span):
    if existing.action==EVENT and existing.actor_id==u.id:
        d=checked(db,existing)
        if d['digest']==expected and d['value']['query']==span.query:
            return redirect(BASE+'/'+existing.id)
    raise HTTPException(409,'Review reference conflict. Reload the report.')


@app.post(BASE)
async def save_review(request:Request):
    with DB() as db:
        u,s=auth(db,request,manager=True)
        fields=await form(request,s)
        token=fields.get('token')
        expected=fields.get('digest','')
        query=request.query_params
        if (set(fields)!={'csrf','token','digest'} or len(fields.multi_items())!=3
                or not valid_token(token) or not re.fullmatch('[0-9a-f]{64}',expected)
                or set(query)-{'year','month','end_month','quarter'}):
            raise HTTPException(400,'Review the selected period again.')
        span=units.stats_period(query,utc(now()).astimezone(EASTERN).date())
        consistent(db)
        existing=db.get(Audit,token)
        if existing:return previous(db,existing,u,expected,span)
        report=current(db,span)
        value=payload(db,span,report)
        if digest(value)!=expected:
            raise HTTPException(409,'The figures or classifications changed. Reload and review the current report.')
        content=units.export(report,span)
        detail=dict(author=f'{u.first_name} {u.last_name}',value=value,digest=expected,
                    csv=content.decode(),sha256=sha256(content).hexdigest())
        row=Audit(id=token,actor_id=u.id,at=now(),action=EVENT,object_type=KIND,object_id=token)
        row.detail={**detail,'binding':binding(row,detail)}
        try:verify(row)
        except ValueError:raise HTTPException(409,ERROR) from None
        db.add(row)
        try:db.commit()
        except IntegrityError:
            db.rollback()
            existing=db.get(Audit,token)
            if not existing:raise HTTPException(409,ERROR) from None
            return previous(db,existing,u,expected,span)
        return redirect(BASE+'/'+token)


@app.get(BASE)
def history(request:Request,page:int=1):
    with DB() as db:
        u,s=auth(db,request,manager=True)
        if not 1<=page<=1000000:raise HTTPException(400,'Invalid page.')
        rows=db.scalars(records().order_by(Audit.at.desc(),Audit.id.desc()).offset((page-1)*25).limit(26)).all()
        items=[(row,checked(db,row)) for row in rows[:25]]
        return render('unit_snapshots.html',u=u,s=s,active='Statistics',items=items,page=page,more=len(rows)>25)


@app.get(BASE+'/{token}')
def saved_review(request:Request,token:str):
    with DB() as db:
        u,s=auth(db,request,manager=True)
        row=db.get(Audit,token)
        d=checked(db,row)
        return render('unit_snapshots.html',u=u,s=s,active='Statistics',row=row,d=d,
                      columns=units.COLUMNS,report=d['value']['report'])


@app.get(BASE+'/{token}/csv')
def saved_csv(request:Request,token:str):
    with DB() as db:
        u,_=auth(db,request,manager=True)
        saved=db.get(Audit,token)
        d=checked(db,saved)
        # Never commit a download earlier than its source or invent a timestamp.
        # Allow brief wall clock corrections, then stop before issuing any bytes.
        stamp=now()
        for _ in range(20):
            if utc(stamp)>=utc(saved.at):
                break
            time.sleep(0.05)
            stamp=now()
        if utc(stamp)<utc(saved.at):
            raise HTTPException(409,'Clock precedes the saved review. Check time synchronization and retry.')
        db.add(Audit(actor_id=u.id,at=stamp,action='statistics_snapshot_downloaded',
                     object_type='statistics',object_id=token,detail={'sha256':d['sha256']}))
        db.commit()
        filename=f"saved-units-{d['value']['slug']}-{token}.csv"
        return Response(d['csv'].encode(),media_type='text/csv',
                        headers={'Content-Disposition':f'attachment; filename="{filename}"'})
