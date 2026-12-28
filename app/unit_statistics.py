"""Completed work by first qualifying completion, separate from the session-start reports."""
from collections import defaultdict
import csv
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import re

from fastapi import Request, HTTPException, Response
from sqlalchemy import select

from app.db import DB
from app.main import app, audit, auth, render
from app.models import (Acquisition, AcquisitionActivity, Case, Component, Evidence, EvidenceIntake, Examination,
                        GrantCaseType, GrantCategory, Lookup, now)
from app.statistics_backlog import ReportingPeriod, EASTERN, utc

DRIVES={'HDD','SSD','Other drive'}
COMPUTERS={'Desktop Computer','Laptop Computer'}
PORTABLE={'Mobile Phone','Tablet'}
COLUMNS=(('units','Completed units'),('drives','Examined drives'),('parents','Distinct parent items'),
         ('cases','Distinct cases'),('sessions','Completed sessions'),('repeats','Repeat sessions'),
         ('unresolved','Sessions requiring review'),('computers','Computers with examined drives'),
         ('sim','Completed physical SIM units'),('cards','Completed memory card units'),
         ('supplement','Legacy physical SIM additions'),('legacy','Legacy SIM-inclusive units'),
         ('capacity_gb','Known examined drive capacity (GB)'),('unknown_capacity','Drives missing capacity'),
         ('unlock_events','Unlock events'),('unlock_success','Successful attempts'),
         ('unlock_failed','Unsuccessful attempts'),('unlock_unknown','Other or unknown unlock outcomes'),
         ('successful_devices','Distinct successfully unlocked items'),('advanced','Distinct item and advanced technique pairs'),
         ('assisted','Distinct items with external laboratory assistance'))


def stats_period(query,today):
    if hasattr(query,'getlist') and any(len(query.getlist(k))>1 for k in query):
        raise HTTPException(400,'Choose one value per filter.')
    if query.get('quarter'):
        year=query.get('year','')
        if (not re.fullmatch('[0-9]{4}',year) or year=='0000' or query.get('month') or query.get('end_month')
                or query['quarter'] not in ('1','2','3','4')):
            raise HTTPException(400,'Choose one year and one calendar quarter.')
        last=3*int(query['quarter'])
        query=dict(month=f'{year}-{last-2:02}',end_month=f'{year}-{last:02}')
    return ReportingPeriod(query,today)


def summary(db,span):
    # Project only the references and fields used by this calculation.
    parents={eid:(cid,typ,label) for eid,cid,typ,label in db.execute(
        select(Evidence.id,Evidence.case_id,Case.case_type_id,Lookup.label)
        .join(Case,Case.id==Evidence.case_id).join(Lookup,Lookup.id==Evidence.type_id))}
    components={row.id:row for row in db.execute(select(Component.id,Component.evidence_id,Component.kind,
                                                        Component.capacity,Component.unit))}
    sims={eid for eid,flag in db.execute(select(EvidenceIntake.evidence_id,
        EvidenceIntake.technical['physical_sim'].as_string())) if flag=='Physical SIM present'}
    sims.update(row.evidence_id for row in components.values() if row.kind=='Physical SIM')
    grants={g.id:g.name for g in db.scalars(select(GrantCategory).where(GrantCategory.active.is_(True)))}
    mapping=defaultdict(set)
    for tid,gid in db.execute(select(GrantCaseType.case_type_id,GrantCaseType.category_id)):
        if gid in grants:mapping[tid].add(gid)
    from app.evidence_grants import overrides
    explicit=overrides(db)
    def categories(eid):
        if eid in explicit:
            return explicit[eid].intersection(grants)
        return mapping[parents[eid][1]]
    first={}
    sessions=unresolved=0
    stmt=select(Examination.evidence_id,Examination.component_id,Examination.started,
                Examination.completed).where(Examination.outcome=='Completed',Examination.completed.is_not(None))
    for eid,part,start,end in db.execute(stmt):
        inside=span.includes(end)
        sessions+=int(inside)
        component=components.get(part)
        invalid=(not start or utc(end)<utc(start) or eid not in parents
                 or (part is not None and (not component or component.evidence_id!=eid
                     or component.kind not in DRIVES|{'Physical SIM','Memory card'})))
        if invalid or (part is None and parents[eid][2] in COMPUTERS):
            unresolved+=int(inside)
            continue
        key=(eid,part)
        stamp=utc(end)
        if key not in first or stamp<first[key]:first[key]=stamp
    all_units={unit for unit,stamp in first.items() if span.includes(stamp)}
    grouped=defaultdict(set)
    for unit in all_units:
        for gid in categories(unit[0]):grouped[gid].add(unit)
    related=set().union(*grouped.values())
    buckets={gid:dict(unlocks=set(),advanced=set(),success=set(),assisted=set()) for gid in grants}
    overall=dict(unlocks=set(),advanced=set(),success=set(),assisted=set())
    combined_events=dict(unlocks=set(),advanced=set(),success=set(),assisted=set())
    for eid,stamp,flag in db.execute(select(Acquisition.evidence_id,Acquisition.started,
            Acquisition.details['external_assistance'].as_boolean())):
        if flag is not True or eid not in parents or not span.includes(stamp):continue
        ids=categories(eid)
        overall['assisted'].add(eid)
        if ids:combined_events['assisted'].add(eid)
        for gid in ids:buckets[gid]['assisted'].add(eid)
    success=failed=unknown=0
    events=select(AcquisitionActivity.id,AcquisitionActivity.evidence_id,AcquisitionActivity.at,
                  AcquisitionActivity.kind,AcquisitionActivity.details['outcome'].as_string(),
                  AcquisitionActivity.details['technique'].as_string()).where(
                      AcquisitionActivity.kind.in_(('Unlock','Advanced action')))
    for activity,eid,at,kind,outcome,technique in db.execute(events):
        if not span.includes(at) or eid not in parents:continue
        ids=categories(eid)
        groups=[overall]+([combined_events] if ids else [])+[buckets[i] for i in ids]
        if kind=='Unlock':
            success+=int(outcome=='Successful')
            failed+=int(outcome=='Unsuccessful')
            unknown+=int(outcome not in ('Successful','Unsuccessful'))
            for group in groups:
                group['unlocks'].add(activity)
                if outcome=='Successful':group['success'].add(eid)
        elif isinstance(technique,str) and technique.strip() and outcome=='Performed':
            for group in groups:group['advanced'].add((eid,' '.join(technique.casefold().split())))
    def counts(units,events):
        ids={e for e,_ in units}
        return dict(units=len(units),parents=len(ids),cases=len({parents[e][0] for e in ids}),
                    unlock_events=len(events['unlocks']),successful_devices=len(events['success']),
                    advanced=len(events['advanced']),assisted=len(events['assisted']))
    groups=[dict(name=grants[gid],**counts(grouped[gid],buckets[gid]))
            for gid in sorted(grants,key=lambda key:(grants[key].casefold(),key))]
    totals=counts(all_units,overall)
    drives=[components[p] for _,p in all_units if p and components[p].kind in DRIVES]
    computers={c.evidence_id for c in drives if parents[c.evidence_id][2] in COMPUTERS}
    sized=[Decimal(str(c.capacity))*(1024 if c.unit=='TB' else 1) for c in drives
           if c.capacity is not None and c.capacity>0 and c.unit in ('GB','TB')]
    actual_sims={p for _,p in all_units if p and components[p].kind=='Physical SIM'}
    legacy={eid for eid,p in all_units if not p and parents[eid][2] in PORTABLE and eid in sims}
    totals.update(sessions=sessions,unresolved=unresolved,repeats=sessions-unresolved-len(all_units),
                  drives=len(drives),computers=len(computers),
                  sim=len(actual_sims)+sum(not p and parents[e][2]=='SIM Card' for e,p in all_units),
                  cards=sum((components[p].kind=='Memory card' if p else parents[e][2]=='Memory Card')
                            for e,p in all_units),
                  supplement=len(legacy),legacy=len(all_units)-len(actual_sims)+len(legacy),
                  capacity_gb=format(sum(sized),'.3f') if sized else None,
                  unknown_capacity=len(drives)-len(sized),unlock_success=success,
                  unlock_failed=failed,unlock_unknown=unknown)
    return dict(totals=totals,grants=groups,combined=counts(related,combined_events))


def export(data,span):
    from app.lab_admin import safe_cell
    text=StringIO()
    w=csv.writer(text)
    w.writerow(['Metric','Count'])
    for key,label in COLUMNS:
        value=data['totals'][key]
        w.writerow([label,'Unknown' if value is None else value])
    w.writerow(['Period (local)',span.label])
    w.writerow(['Unit basis','First qualifying completion across recorded history'])
    w.writerow(['Grant basis','Active case mappings with explicit item classifications'])
    w.writerow(['Assistance basis','Distinct parent items by acquisition start date'])
    w.writerow(['Activity basis','Event date for unlocks and advanced actions'])
    w.writerow([])
    w.writerow(['Current mapping','Cases','Parent items','Units','Unlock events',
                'Successfully unlocked items','Item and advanced technique pairs','Items with external assistance'])
    for row in [*data['grants'],dict(name='All active mappings combined',**data['combined'])]:
        w.writerow([safe_cell(row['name']),row['cases'],row['parents'],row['units'],
                    row['unlock_events'],row['successful_devices'],row['advanced'],row['assisted']])
    return text.getvalue().encode('utf-8')


@app.get('/statistics/units')
def review_units(request:Request):
    with DB() as db:
        u,s=auth(db,request)
        query=request.query_params
        span=stats_period(query,utc(now()).astimezone(EASTERN).date())
        mode=query.get('format','html')
        if mode not in ('html','csv','pdf','xlsx'):
            raise HTTPException(400,'Choose HTML, CSV, Excel or PDF.')
        from app import unit_snapshots as snapshots
        snapshots.consistent(db)
        report=snapshots.current(db,span)
        if mode!='html':
            if mode=='csv':
                content=export(report,span)
                mime='text/csv'
            else:
                from app import unit_outputs
                if mode=='pdf':
                    content=unit_outputs.pdf(report,span)
                    mime='application/pdf'
                else:
                    content=unit_outputs.xlsx(report,span)
                    mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            audit(db,u,'statistics_units_export','statistics',detail=dict(range=span.slug,
                basis=snapshots.VERSION,format=mode,sha256=sha256(content).hexdigest()))
            db.commit()
            return Response(content,media_type=mime,
                            headers={'Content-Disposition':f'attachment; filename="completed-units-{span.slug}.{mode}"'})
        preview=snapshots.preview(db,span,report) if u.role=='manager' else None
        return render('completed_units.html',u=u,s=s,active='Statistics',span=span,preview=preview,**report)
