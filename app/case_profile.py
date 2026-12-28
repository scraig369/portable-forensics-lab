"""Explicitly confirmed current case-level investigative metadata."""
from datetime import date
from fastapi import HTTPException
from app.models import CaseProfile, now
PROFILE_FIELDS={
 'investigator':('Case investigator',200),'phone':('Investigator phone',100),'email':('Investigator email',254),
 'agency_address':('Agency address',1000),'municipality':('Incident municipality',200),
 'incident_date':('Incident date',10),'incident_address':('Incident address',1000),
 'involved_parties':('Involved parties / device owners',5000)
}

def current_profile(db,cid):
    row=db.get(CaseProfile,cid)
    return dict(row.data) if row else {}

def parse_profile(form,prefix='case_',old=None):
    data=dict(old or {})
    for key,(_,limit) in PROFILE_FIELDS.items():
        field=prefix+key
        if field not in form: continue # compatibility with existing clients; do not erase absent data
        value=str(form[field]).strip()
        if len(value)>limit:raise HTTPException(400,'Invalid '+PROFILE_FIELDS[key][0])
        if key=='incident_date' and value:
            try:
                if date.fromisoformat(value).isoformat()!=value:raise ValueError()
            except ValueError:raise HTTPException(400,'Invalid incident date')
        data[key]=value
    return {k:v for k,v in data.items() if v}

def save_profile(db,c,u,data):
    from app.main import audit
    row=db.get(CaseProfile,c.id)
    old=dict(row.data) if row else {}
    if data==old:return
    if not row:
        row=CaseProfile(case_id=c.id,data=data,updated_by=u.id);db.add(row)
    else:
        row.data=data;row.revision+=1;row.updated_by=u.id;row.updated=now()
    audit(db,u,'case_investigation_updated','case',c.id,{'changes':{k:{'previous':old.get(k),'new':data.get(k)} for k in PROFILE_FIELDS if old.get(k)!=data.get(k)}})
