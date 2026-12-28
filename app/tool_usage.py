"""Acquisition attempts, distinct parents and recorded extraction bytes by local start."""
import csv
from hashlib import sha256
from io import StringIO
from urllib.parse import urlencode

from fastapi import Request, Response, HTTPException
from sqlalchemy import select, func
from sqlalchemy.engine import Connection

from app.db import DB
from app.main import app, auth, audit, render
from app.models import Acquisition, Agency, Case, Evidence, Lookup, now
from app.statistics_backlog import EASTERN, utc
from app.unit_statistics import stats_period
from app.unit_snapshots import consistent

BASE='/statistics/tools'
RESULTS={'Successful':'successful','Partial':'partial','Failed':'failed','In progress':'pending'}
FIELDS=(('attempts','Attempts'),('parents','Distinct parent items'),('successful','Successful'),
        ('partial','Partial'),('failed','Failed'),('pending','In progress'),('assisted','Assisted items'),
        ('known_bytes','Known acquisition bytes'),('unknown','Unknown sizes'))
FILTERS={'tool_id':None,'type_id':None,'result':tuple(RESULTS),'agency':('internal','outside'),
         'examiner':('mine',),'assisted':('yes','no','unknown')}
GROUPS=(('tools','Acquisition tool'),('types','Extraction type'),('trends','local start period'))
TYPES={'csv':'text/csv','pdf':'application/pdf','png':'image/png',
       'xlsx':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}


class Bucket:
    def __init__(self):
        self.items=set()
        self.assisted=set()
        self.n=dict.fromkeys(RESULTS.values(),0)
        self.known_bytes=None
        self.unknown=0

    def observe(self,eid,result,size,assisted):
        self.items.add(eid)
        if assisted=='yes':self.assisted.add(eid)
        self.n[RESULTS[result]]+=1
        if result in ('Successful','Partial'):
            if type(size) is int and 0<=size<=2**63-1:
                self.known_bytes=(self.known_bytes or 0)+size
            else:
                self.unknown+=1

    def counts(self):
        return dict(self.n,attempts=sum(self.n.values()),parents=len(self.items),
                    assisted=len(self.assisted),known_bytes=self.known_bytes,unknown=self.unknown)


def options(db):
    out={'tool_id':{},'type_id':{}}
    domains={'Acquisition tools':'tool_id','Extraction types':'type_id'}
    stmt=select(Lookup.id,Lookup.domain,Lookup.label).where(Lookup.domain.in_(domains)).order_by(Lookup.label,Lookup.id)
    for key,domain,label in db.execute(stmt):
        out[domains[domain]][key]=label
    return out


def filters(query,choices):
    if set(query)-set(FILTERS)-{'year','quarter','month','end_month','format'}:
        raise HTTPException(400,'Unknown tool report option.')
    active={}
    for key,values in FILTERS.items():
        value=query.get(key)
        if not value or value=='any':continue
        if value not in (values if values is not None else choices[key]):
            raise HTTPException(400,'Choose an available report filter.')
        active[key]=value
    return active


def selection(active,choices):
    labels={'tool_id':'Tool','type_id':'Extraction type','result':'Result','agency':'Agency',
            'examiner':'Examiner','assisted':'External assistance'}
    return ' / '.join(labels[k]+' · '+(choices[k][v] if k in choices else v) for k,v in active.items()) or 'All attempts'


def values(db,active,actor):
    a=Acquisition
    # Read the two aggregate indicators only. Preserve JSON type information.
    # In SQLite JSON booleans and integer 0/1 otherwise share the same scalar representation.
    sqlite=db.get_bind().dialect.name=='sqlite'
    if sqlite:
        size=func.json_extract(a.details,'$.size_bytes')
        kind=func.json_type(a.details,'$.size_bytes')
        flag=func.json_type(a.details,'$.external_assistance')
    else:
        size=a.details['size_bytes']
        kind=func.json_typeof(a.details['size_bytes'])
        flag=a.details['external_assistance']
    stmt=select(a.evidence_id,a.tool_id,a.type_id,a.started,a.result,size,kind,flag)
    if active.get('agency'):
        stmt=(stmt.join(Evidence,Evidence.id==a.evidence_id).join(Case,Case.id==Evidence.case_id)
              .join(Agency,Agency.id==Case.agency_id).where(Agency.internal.is_(active['agency']=='internal')))
    for key in ('tool_id','type_id','result'):
        if key in active:stmt=stmt.where(getattr(a,key)==active[key])
    if active.get('examiner')=='mine':stmt=stmt.where(a.examiner_id==actor)
    for eid,tool,typ,stamp,result,amount,tag,flag in db.execute(stmt.execution_options(yield_per=512)):
        if sqlite:
            flag={'true':True,'false':False}.get(flag)
        assisted='yes' if flag is True else 'no' if flag is False else 'unknown'
        if 'assisted' in active and active['assisted']!=assisted:continue
        yield eid,tool,typ,stamp,result,amount if tag in ('number','integer') else None,assisted


def periods(span):
    """Bound zero-filled month coverage. Long and all-year views show observed years only."""
    if not span.start:
        if span.year=='all':return None
        return [f'{span.year}-{m:02d}' for m in range(1,13)]
    def index(value):return int(value[:4])*12+int(value[5:])-1
    start,end=index(span.start),index(span.end)
    if end-start>=36:return None
    return [f'{n//12:04d}-{n%12+1:02d}' for n in range(start,end+1)]


def summary(db,span,active,choices,actor):
    total=Bucket()
    months=periods(span)
    groups={'tools':{},'types':{},'trends':{k:Bucket() for k in months or ()}}
    for eid,tool,typ,stamp,result,amount,assisted in values(db,active,actor):
        if not span.includes(stamp):continue
        if tool not in choices['tool_id'] or typ not in choices['type_id'] or result not in RESULTS:
            raise HTTPException(409,'Acquisition references require review.')
        period=utc(stamp).astimezone(EASTERN).date().isoformat()[:7 if months else 4]
        total.observe(eid,result,amount,assisted)
        for group,key in [('tools',tool),('types',typ),('trends',period)]:
            if key not in groups[group]:groups[group][key]=Bucket()
            groups[group][key].observe(eid,result,amount,assisted)
    report={'totals':total.counts(),'selection':selection(active,choices)}
    for group,field in [('tools','tool_id'),('types','type_id'),('trends',None)]:
        labels=choices.get(field,{})
        keys=sorted(groups[group],key=lambda k:(labels.get(k,k).casefold(),k))
        report[group]=[dict(name=labels.get(key,key),**groups[group][key].counts()) for key in keys]
    return report


def csv_bytes(report,span):
    from app.lab_admin import safe_cell
    out=StringIO()
    writer=csv.writer(out)
    def cell(value):return 'Unknown' if value is None else value
    writer.writerow(['Measure','Value'])
    for key,title in FIELDS:writer.writerow([title,cell(report['totals'][key])])
    writer.writerow(['Period (local start)',span.label])
    writer.writerow(['Filters',safe_cell(report['selection'])])
    writer.writerow(['Byte basis','Recorded Successful and Partial outputs only. Repeated outputs count again.'])
    writer.writerow(['Parent basis','Distinct within each row. Recount for totals.'])
    for key,title in GROUPS:
        writer.writerow([])
        writer.writerow([title,*[name for _,name in FIELDS]])
        for row in report[key]:
            writer.writerow([safe_cell(row['name']),*[cell(row[field]) for field,_ in FIELDS]])
    return out.getvalue().encode('utf-8')


@app.get(BASE)
def usage(request:Request):
    with DB() as db:
        u,s=auth(db,request)
        if not isinstance(db.get_bind(),Connection):consistent(db)
        q=request.query_params
        if 'quarter' in q and not q['quarter']:raise HTTPException(400,'Choose a calendar quarter.')
        span=stats_period(q,utc(now()).astimezone(EASTERN).date())
        fmt=q.get('format','html')
        if fmt!='html' and fmt not in TYPES:raise HTTPException(400,'Choose a report format.')
        choices=options(db)
        active=filters(q,choices)
        report=summary(db,span,active,choices,u.id)
        if fmt!='html':
            if fmt=='csv':content=csv_bytes(report,span)
            else:
                from app import tool_outputs
                content={'pdf':tool_outputs.pdf,'xlsx':tool_outputs.xlsx,'png':tool_outputs.png}[fmt](report,span)
            audit(db,u,'statistics_tools_export','statistics',detail=dict(range=span.slug,filters=active,
                  basis='acquisition-start-v1',format=fmt,sha256=sha256(content).hexdigest()))
            db.commit()
            return Response(content,media_type=TYPES[fmt],headers={'Content-Disposition':
                    f'attachment; filename="acquisition-tools-{span.slug}.{fmt}"'})
        query=span.query+('&'+urlencode(active) if active else '')
        return render('tool_usage.html',u=u,s=s,active='Statistics',span=span,criteria=active,
                      report=report,choices=choices,groups=GROUPS,fields=FIELDS,results=RESULTS,query=query,
                      monthly=periods(span) is not None)
