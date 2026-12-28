"""Phase 2B.1: manual evidence registration and receipt metadata (test only)."""
from datetime import datetime, timezone
from sqlalchemy import select, or_, func
from sqlalchemy.exc import IntegrityError
from fastapi import Request, HTTPException
from app.models import Evidence, EvidenceIntake, Lookup, User, Audit, Case, Agency, SubmissionItem, IntakeAttachment, now
from app.main import (app, DB, auth, audit, render, redirect, required, optional, get_case,
                      local_time, utc, EASTERN, LAB, audit_view, person_name, audit_value)

# Explicitly exclude passwords, passcodes, unlocking secrets and binary attachments.
COMMON=[('owner','Owner / associated party'),('manufacturer','Manufacturer / brand'),('model','Model'),('color','Color'),('serial','Serial number'),('damage','Existing damage description'),('accessories','Accessories')]
MOBILE=[('model_number','Model number'),('device_name','Device name'),('capacity_gb','Storage capacity (GB)'),('os','Operating system'),('os_version','OS version'),('build','Build number'),('setup_date','Device setup date'),('imei1','IMEI 1'),('imei2','IMEI 2'),('meid','MEID'),('iccid','ICCID'),('imsi','IMSI'),('msisdn','MSISDN / phone number'),('eid','EID'),('wifi_mac','Wi-Fi MAC'),('bluetooth_mac','Bluetooth MAC'),('apple_id','Apple Account / Apple ID'),('dsid','Apple DSID'),('google_account','Google account'),('other_accounts','Other associated accounts'),('icloud','iCloud enabled'),('last_backup','Last known cloud backup'),('device_timezone','Device time zone'),('afu_bfu','AFU / BFU state'),('lock_mechanism','Lock mechanism (not passcode)')]
COMPUTER=[('hostname','Computer / host name'),('os','Operating system'),('os_version','OS version'),('capacity_gb','Storage capacity (GB)'),('media_type','Storage media type'),('interface','Storage interface'),('drive_manufacturer','Drive manufacturer'),('drive_model','Drive model'),('drive_serial','Drive serial number'),('filesystem','File system'),('partitions','Partition information'),('encryption','Encryption status / type (not key)'),('other_accounts','Associated user accounts'),('device_timezone','Device time zone')]
PROVIDER=[('provider','Service provider'),('account_identifier','Account identifier'),('msisdn','Telephone number'),('email','Email'),('provider_reference','Provider reference number'),('records_received','Records received date'),('date_range','Records date range'),('filename','Production filename'),('production_size','Production size (include unit)'),('record_type','Record type'),('delivery_method','Delivery method')]
SIM=[('iccid','ICCID'),('imsi','IMSI'),('msisdn','MSISDN / phone number'),('provider','Service provider')]
CHOICES={'power':['Powered On','Powered Off','Unknown','Not Applicable'],'condition':['No Visible Damage','Light Damage','Moderate Damage','Severe Damage'],'photographed':['Photographed Externally','Not Photographed'],'screen_lock':['Locked','Unlocked','Unknown','Not Applicable'],'protective_case':['Present','Not Present','Unknown','Not Applicable'],'external_media':['Present','Not Present','Unknown','Not Applicable'],'physical_sim':['Physical SIM present','Physical SIM not present','Unknown','Not Applicable'],'icloud':['Yes','No','Unknown','Not Applicable'],'afu_bfu':['AFU','BFU','Unknown','Not Applicable']}
CHOICES['lock_mechanism']=['Unknown / Not Determined','No Lock Mechanism','Alphanumeric Passcode','4-Digit PIN','6-Digit PIN','Other Length PIN','Pattern','Biometric Only','Other']
LEGACY_CONDITIONS={'Good':'No Visible Damage','Fair':'Light Damage','Poor':'Moderate Damage','Damaged':'Moderate Damage','Severely Damaged':'Severe Damage'}
PHYSICAL_ONLY=[('screen_lock','Screen lock'),('protective_case','Protective case'),('physical_sim','Physical SIM'),('external_media','External media')]
LEGAL=['Search Warrant','Consent','Other Authority','Pending / Not Yet Verified','Not Applicable']
DIGITAL={'Cloud Data','Communication / Provider Records'}
FLEXIBLE={'Video / Audio Evidence','Other Digital Evidence'}
CORE_PHYSICAL={'Mobile Phone','Tablet','Desktop Computer','Laptop Computer','Hard Disk Drive (HDD)','Solid State Drive (SSD)','USB Flash Drive','Memory Card','SIM Card','Smartwatch / Wearable','IoT Device','DVR / NVR','Vehicle Infotainment System'}
MOBILE_TYPES={'Mobile Phone','Tablet','Smartwatch / Wearable'}
COMPUTER_TYPES={'Desktop Computer','Laptop Computer','Hard Disk Drive (HDD)','Solid State Drive (SSD)','USB Flash Drive','Memory Card'}
GENERAL=['item_number','type_id','description','examiner_id','received','receiver_id','service_id','physical','storage_id','rack_slot','power','condition','photographed','packaging_id','legal_process','legal_reference','special_instructions','intake_notes','reason']
TECH_FIELDS=dict(COMMON+MOBILE+COMPUTER+PROVIDER+SIM+PHYSICAL_ONLY+[('technical_notes','Additional technical notes')])

def technical_keys(label,physical):
    fields=list(COMMON if physical else [('owner','Owner / associated party')])
    if label in MOBILE_TYPES: fields+=PHYSICAL_ONLY+MOBILE
    elif label in COMPUTER_TYPES:
        if label in {'Desktop Computer','Laptop Computer'}: fields += [PHYSICAL_ONLY[0],PHYSICAL_ONLY[3]]
        fields+=COMPUTER
    elif label in DIGITAL or not physical: fields+=PROVIDER
    elif label=='SIM Card': fields+=SIM
    elif physical and label in {'IoT Device','DVR / NVR','Vehicle Infotainment System','Other Digital Evidence'}: fields += [PHYSICAL_ONLY[3]]
    return dict(fields+[('technical_notes','Additional technical notes')])

def intake_keys(label,physical):
    if not physical:return {'provider':'Service provider'}
    fields=['manufacturer','model','color','damage']
    if label in MOBILE_TYPES:fields+=['afu_bfu','lock_mechanism','protective_case','physical_sim','external_media']
    elif label in COMPUTER_TYPES:fields+=['external_media']
    return {k:TECH_FIELDS[k] for k in fields}

def lookup(db,id,domain,old=None,optional_value=False):
    if not id and optional_value:return None
    x=db.get(Lookup,id,with_for_update=domain=='Storage locations') if id else None
    if not x or x.domain!=domain or (not x.active and x.id!=old):raise HTTPException(400,'Select a valid '+domain.lower()+' value')
    return x

def person(db,id,old=None):
    x=db.get(User,id) if id else None
    if not x or (not x.active and x.id!=old):raise HTTPException(400,'Select an active receiving person or examiner')
    return x

def choice(f,key,choices,mandatory=False):
    v=optional(f,key,50)
    if (mandatory and not v) or (v and v not in choices):raise HTTPException(400,'Select a valid '+key.replace('_',' '))
    return v

def parse_time(f,old=None):
    try:
        raw=required(f,'received',16); d=datetime.fromisoformat(raw)
        if d.tzinfo or d.strftime('%Y-%m-%dT%H:%M')!=raw:raise ValueError()
        x=d.replace(tzinfo=EASTERN,fold=0);y=d.replace(tzinfo=EASTERN,fold=1)
        if x.utcoffset()!=y.utcoffset():raise ValueError()
        return utc(old) if old and local_time(old)==raw else x.astimezone(timezone.utc)
    except (ValueError,TypeError):raise HTTPException(400,'Invalid or ambiguous receipt date/time')

def allowed_case(db,c):
    if c.status not in ('Active','On Hold'):raise HTTPException(400,'Evidence intake requires an active or on-hold case')
    a=db.get(Agency,c.agency_id)
    if not a.internal and LAB['require_external_reference'] and not c.aoj:raise HTTPException(400,'Outside agency case requires '+LAB['reference_label'])

def values(db,f,e=None,i=None):
    t=lookup(db,required(f,'type_id',36),'Evidence types',e.type_id if e else None)
    if e and t.id!=e.type_id:raise HTTPException(400,'Evidence classification cannot be changed in this milestone')
    physical=choice(f,'physical',['Physical','Digital only'],True)=='Physical'
    if (t.label in DIGITAL and physical) or (t.label in CORE_PHYSICAL and not physical):raise HTTPException(400,'Evidence form does not match selected evidence type')
    if i and physical!=i.physical:raise HTTPException(400,'Physical/digital classification cannot be changed in this milestone')
    ev=dict(item_number=required(f,'item_number',100),type_id=t.id,description=required(f,'description',2000),examiner_id=person(db,required(f,'examiner_id',36),e.examiner_id if e else None).id,received=parse_time(f,e.received if e else None))
    service=lookup(db,required(f,'service_id',36),'Requested services',i.service_id if i else None)
    meta=dict(receiver_id=person(db,required(f,'receiver_id',36),i.receiver_id if i else None).id,service_id=service.id,physical=physical,legal_process=choice(f,'legal_process',LEGAL,True),legal_reference=optional(f,'legal_reference',2000),special_instructions=optional(f,'special_instructions',2000),intake_notes=optional(f,'intake_notes',10000))
    if service.label=='Other / Special Request' and not meta['special_instructions']:raise HTTPException(400,'Describe the special request')
    if meta['legal_process']=='Other Authority' and not meta['legal_reference']:raise HTTPException(400,'Describe the other legal authority')
    meta.update(storage_id=None,power=None,condition=None,photographed=None,packaging_id=None)
    ev['rack_slot']=None
    if physical and e and i:
        # Registered physical receipt facts are historical. Custody transactions alone move rack claims.
        if ev['item_number']!=e.item_number or utc(ev['received'])!=utc(e.received) or meta['receiver_id']!=i.receiver_id:
            raise HTTPException(400,'Registered receipt number, time and receiving personnel require an audited intake correction')
        if f.get('storage_id') not in (None,'',i.storage_id) or f.get('rack_slot') not in (None,'',str(e.rack_slot or '')):
            raise HTTPException(400,'Use custody management to move registered physical evidence')
        for key in ('storage_id','power','condition','packaging_id'):
            meta[key]=getattr(i,key)
        ev['rack_slot']=e.rack_slot
        raw_photo=f.get('photographed') or i.photographed or 'Not Photographed'
        raw_photo={'Yes':'Photographed Externally','No':'Not Photographed'}.get(raw_photo,raw_photo)
        meta['photographed']=choice({'photographed':raw_photo},'photographed',CHOICES['photographed'],True)
    elif physical:
        loc=lookup(db,required(f,'storage_id',36),'Storage locations',i.storage_id if i else None)
        if loc.label=='Returned to Requesting Agency':raise HTTPException(400,'Returned evidence is handled by the release workflow, not intake')
        package=lookup(db,optional(f,'packaging_id',36),'Packaging types',i.packaging_id if i else None,True)
        # Preserve historical labels; new forms use the revised classifications.
        raw_condition=f.get('condition',''); raw_photo=f.get('photographed') or 'Not Photographed'
        # Older classifications require explicit re-selection; never infer damage severity.
        if raw_photo=='No':raw_photo='Not Photographed'
        if raw_photo=='Yes':raw_photo='Photographed Externally'
        meta.update(storage_id=loc.id,packaging_id=package.id if package else None,power=choice(f,'power',CHOICES['power'],True),condition=choice({'condition':raw_condition},'condition',CHOICES['condition'],True),photographed=choice({'photographed':raw_photo},'photographed',CHOICES['photographed'],True))
        if loc.label=='Power / Preservation Rack':
            raw=f.get('rack_slot','')
            if len(str(raw))>2 or not str(raw).isdigit() or not 1<=int(raw)<=25:raise HTTPException(400,'Select power rack slot 1–25')
            ev['rack_slot']=int(raw)
            occupied=db.scalar(select(Evidence.id).where(Evidence.rack_slot==ev['rack_slot']))
            if occupied and (not e or occupied!=e.id):raise HTTPException(409,'Power rack slot already occupied')
    technical=dict(i.technical) if i else {}
    for k in technical_keys(t.label,physical):
        if "tech_"+k not in f:continue
        val=choice(f,'tech_'+k,CHOICES[k]) if k in CHOICES else optional(f,'tech_'+k,2000)
        if val is not None:technical[k]=val
        else:technical.pop(k,None)
    meta['technical']=technical
    if 'capacity_gb' in technical:
        from decimal import Decimal, InvalidOperation
        try:
            n=Decimal(technical['capacity_gb'])
            if not n.is_finite() or n<0 or n>10**9 or n.as_tuple().exponent < -3: raise InvalidOperation()
        except (InvalidOperation,ValueError):raise HTTPException(400,'Storage capacity must be a nonnegative number in GB with up to three decimal places')
        technical['capacity_gb']=format(n,'f')
    return ev,meta

def opts(db,domain,old=None):
    return db.scalars(select(Lookup).where(Lookup.domain==domain,or_(Lookup.active==True,Lookup.id==old) if old else Lookup.active==True).order_by(Lookup.label)).all()

def page(db,u,s,c,e=None,i=None,f=None,message=None,code=200,stale=False,submission=None,draft_item=None):
    v={k:'' for k in GENERAL};v.update({'tech_'+k:'' for k in TECH_FIELDS})
    if e and i:
        for k in GENERAL:
            if hasattr(e,k):v[k]=str(getattr(e,k) or '')
            elif hasattr(i,k):v[k]=str(getattr(i,k) or '')
        v.update(received=local_time(e.received),physical='Physical' if i.physical else 'Digital only')
        v.update({'tech_'+k:x for k,x in i.technical.items()})
    else:v.update(received=local_time(now()),examiner_id=c.primary_examiner_id,receiver_id=u.id,physical='Physical')
    if f is not None:v.update({k:str(f.get(k,'')) for k in v});v.update({k:str(f.get(k,'')) for k in ('override_received','override_receiver_id','override_examiner_id','override_legal_process','override_legal_reference')})
    if v['condition'] in LEGACY_CONDITIONS or v['condition'] in ('Unknown','Not Applicable'):v['condition']=''
    v['photographed']={'Yes':'Photographed Externally','No':'Not Photographed','Not Applicable':''}.get(v['photographed'],v['photographed'])
    if v['physical']=='Physical' and not v['photographed']:v['photographed']='Not Photographed'
    types=opts(db,'Evidence types',e.type_id if e else None)
    current_type=next((x.label for x in types if x.id==v['type_id']),'')
    people=db.scalars(select(User).where(or_(User.active==True,User.id.in_([e.examiner_id,i.receiver_id] if e and i else [c.primary_examiner_id]))).order_by(User.last_name,User.first_name)).all()
    rack_occupied=rack_snapshot(db,c,submission,draft_item,e)
    r=render('evidence_form.html',u=u,s=s,active='Cases',c=c,e=e,i=i,v=v,types=types,people=people,services=opts(db,'Requested services',i.service_id if i else None),locations=[x for x in opts(db,'Storage locations',i.storage_id if i else None) if x.label!='Returned to Requesting Agency'],packages=opts(db,'Packaging types',i.packaging_id if i else None),choices=CHOICES,legal=LEGAL,technical={k:TECH_FIELDS[k] for k in dict.fromkeys(k for x in types for p in (True,False) for k in intake_keys(x.label,p))},field_map={x.id:{p:list(intake_keys(x.label,p=='Physical')) for p in ['Physical','Digital only']} for x in types},digital=list(DIGITAL),flexible=[x.label for x in types if x.label not in CORE_PHYSICAL|DIGITAL],current_type=current_type,message=message,stale=stale,revision=f.get('revision','') if f is not None else i.revision if i else '',submission=submission,draft_item=draft_item,rack_occupied=rack_occupied)
    r.status_code=code;return r

async def intake_form(request,s,submission=False,allowed_fields=None):
    # More technical fields than the original case form; only URL-encoded text is allowed.
    if request.headers.get('content-type','').split(';')[0]!='application/x-www-form-urlencoded':raise HTTPException(415,'Text form required; attachments are not enabled')
    from urllib.parse import parse_qsl
    import hmac
    raw=bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw)>131072:raise HTTPException(413,'Intake form too large')
    try: pairs=parse_qsl(raw.decode('utf-8'),keep_blank_values=True,max_num_fields=100,errors='strict')
    except (UnicodeError,ValueError):raise HTTPException(400,'Invalid intake form')
    f=dict(pairs)
    if len(f)!=len(pairs):raise HTTPException(400,'Duplicate intake form fields')
    if not hmac.compare_digest(f.get('csrf',''),s.csrf):raise HTTPException(403,'Invalid request token')
    allowed=set(GENERAL)|{'tech_'+k for k in TECH_FIELDS}|{'csrf','revision'}
    if submission:allowed|={'submission_revision','next'}|{'override_'+k for k in ('received','receiver_id','examiner_id','legal_process','legal_reference')}
    if allowed_fields is not None:allowed=set(allowed_fields)|{'csrf'}
    if set(f)-allowed:raise HTTPException(400,'Unrecognized intake field')
    return f

def get_item(db,cid,eid,lock=False):
    e=db.get(Evidence,eid,with_for_update=lock)
    if not e or e.case_id!=cid:raise HTTPException(404,'Evidence item not found')
    return e,db.get(EvidenceIntake,eid,with_for_update=lock)

def snapshot(e,i):
    return {**{k:audit_value(utc(e.received) if k=='received' else getattr(e,k)) for k in ('item_number','type_id','description','examiner_id','received','rack_slot')},**{k:getattr(i,k) for k in ('receiver_id','service_id','physical','storage_id','power','condition','photographed','packaging_id','legal_process','legal_reference','special_instructions','intake_notes')},**{'tech_'+k:v for k,v in i.technical.items()}}

@app.get('/cases/{cid}/evidence/new')
def evidence_new(cid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid);allowed_case(db,c)
        return redirect(f'/cases/{cid}/submissions/new')

@app.post('/cases/{cid}/evidence/new')
async def evidence_create(cid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);await intake_form(request,s);get_case(db,cid)
        raise HTTPException(409,'Use an evidence submission to register new items')

@app.get('/cases/{cid}/evidence/{eid}')
def evidence_detail(cid:str,eid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid);e,i=get_item(db,cid,eid)
        history=db.scalars(select(Audit).where(Audit.object_type=='evidence',Audit.object_id==eid).order_by(Audit.at.desc(),Audit.id.desc())).all()
        def label(id):
            x=db.get(Lookup,id) if id else None;return x.label if x else '—'
        typ=label(e.type_id)
        from app.scope_review import scope_context
        from app.models import EvidenceSubmission
        si=db.scalar(select(SubmissionItem).where(SubmissionItem.evidence_id==eid))
        scope=scope_context(db,db.get(EvidenceSubmission,si.submission_id),si) if si else dict(review=None,state='Scope review pending',inherited=False,reviewer=None)
        if si:
            reviews=db.scalars(select(Audit).where(Audit.object_type=='submission',
                Audit.object_id==si.submission_id, Audit.action=='examination_scope_reviewed'))
            history.extend(a for a in reviews if a.detail.get('item_number') in (None,'',si.item_number))
            history.sort(key=lambda a:a.at,reverse=True)
        from app.custody import current_state,receipt_slot
        return render('evidence_detail.html',custody=current_state(db,e,i),receipt_slot=receipt_slot(db,e,si),u=u,s=s,active='Cases',c=c,e=e,i=i,typ=typ,examiner=person_name(db.get(User,e.examiner_id)),receiver=person_name(db.get(User,i.receiver_id)) if i else None,service=label(i.service_id) if i else None,location=label(i.storage_id) if i else None,packaging=label(i.packaging_id) if i else None,technical=technical_keys(typ,i.physical) if i else {},submission_item=si,scope=scope,photo_count=db.scalar(select(func.count()).select_from(IntakeAttachment).join(SubmissionItem,SubmissionItem.id==IntakeAttachment.item_id).where(SubmissionItem.evidence_id==eid)),photos=db.scalars(select(IntakeAttachment).where(IntakeAttachment.item_id==si.id,IntakeAttachment.kind=='photo').order_by(IntakeAttachment.created.desc()).limit(8)).all() if si else [],history=[audit_view(db,a) for a in history])

@app.get('/cases/{cid}/evidence/{eid}/edit')
def evidence_edit(cid:str,eid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid);allowed_case(db,c);e,i=get_item(db,cid,eid)
        if not i:raise HTTPException(409,'Legacy evidence requires an approved metadata backfill')
        return page(db,u,s,c,e,i)

@app.post('/cases/{cid}/evidence/{eid}/edit')
async def evidence_update(cid:str,eid:str,request:Request):
    with DB() as db:
        u,s=auth(db,request);f=await intake_form(request,s);c=get_case(db,cid,True);e,i=get_item(db,cid,eid,True)
        if not i:raise HTTPException(409,'Legacy evidence requires an approved metadata backfill')
        if str(i.revision)!=f.get('revision'):return page(db,u,s,c,e,i,f,'Evidence changed since opening. Reload the current record before saving.',409,True)
        try:
            allowed_case(db,c);ev,meta=values(db,f,e,i);old=snapshot(e,i)
            for k,v in ev.items():setattr(e,k,v)
            for k,v in meta.items():setattr(i,k,v)
            new=snapshot(e,i);changes={k:{'previous':old.get(k),'new':new.get(k)} for k in old.keys()|new.keys() if old.get(k)!=new.get(k)}
            reason=optional(f,'reason',1000)
            if 'examiner_id' in changes and not reason:raise HTTPException(400,'Enter a reason for examiner reassignment')
            if changes:
                if 'examiner_id' in changes:
                    from app.notices import assignment
                    assignment(db,u,cid,changes['examiner_id']['previous'],e.examiner_id,reason,e.id)
                i.revision+=1;i.updated=now();audit(db,u,'evidence_updated','evidence',e.id,{'case_id':cid,'changes':changes,'reason':reason})
            db.commit()
        except HTTPException as exc:
            db.rollback();return page(db,u,s,c,e,i,f,exc.detail,exc.status_code)
        except IntegrityError:
            db.rollback();return page(db,u,s,c,e,i,f,'Duplicate evidence number within this case or invalid reference',409)
        return redirect(f'/cases/{cid}/evidence/{eid}')


def rack_snapshot(db,c,submission=None,draft_item=None,e=None):
    occupied={n:(incident,number,eid) for n,incident,number,eid in db.execute(select(Evidence.rack_slot,Case.incident_number,Evidence.item_number,Evidence.id).join(Case,Case.id==Evidence.case_id).where(Evidence.rack_slot.is_not(None))) if not e or eid!=e.id}
    if submission:
        for row in db.scalars(select(SubmissionItem).where(SubmissionItem.submission_id==submission.id)):
            if (not draft_item or row.id!=draft_item.id) and row.fields.get('rack_slot'):
                n=int(row.fields['rack_slot']);occupied.setdefault(n,(c.incident_number,row.item_number,'draft'))
    return occupied

@app.get('/cases/{cid}/rack-occupancy')
def rack_occupancy(cid:str,request:Request,sid:str='',iid:str='',eid:str=''):
    from app.submissions import get_submission,get_draft_item
    with DB() as db:
        u,s=auth(db,request);c=get_case(db,cid)
        if (iid and not sid) or (sid and eid):raise HTTPException(400,'Invalid rack occupancy context')
        sub=get_submission(db,cid,sid) if sid else None
        item=get_draft_item(db,sub,iid) if iid else None
        e=get_item(db,cid,eid)[0] if eid else None
        rows=rack_snapshot(db,c,sub,item,e)
        return {'slots':[{'number':n,'available':n not in rows,'status':('Proposed in this draft' if rows[n][2]=='draft' else 'Occupied') if n in rows else 'Available','case_number':rows[n][0] if n in rows else None,'item_number':rows[n][1] if n in rows else None} for n in range(1,26)]}
