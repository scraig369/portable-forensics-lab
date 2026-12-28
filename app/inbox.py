"""Personal inbox and current deadlines, independent of external delivery."""
from datetime import timedelta
from fastapi import Request, HTTPException
from sqlalchemy import select, or_
from app.main import app, DB, auth, form, render, redirect, audit, EASTERN
from app.models import Case, Evidence, Audit, User, Publication, Agency, now, InboxNotice as Notice
from app.notices import assignment_states, visible

def deadlines(db,user,clock):
    from app.pickup import inventory, OPEN
    today=clock.astimezone(EASTERN).date()
    assigned=select(Evidence.case_id).where(Evidence.examiner_id==user.id)
    scope=or_(Case.primary_examiner_id==user.id,Case.id.in_(assigned))
    upcoming=select(Case).where(Case.status.in_(OPEN),scope,
        Case.expected_completion<=today+timedelta(days=7))
    pending=select(Audit.object_id).where(Audit.action=='pickup_notice',Audit.object_type=='case')
    pickup=select(Case).where(Case.status.in_(OPEN),Case.id.in_(pending))
    if user.role!='manager':
        pickup=pickup.where(scope)
    rows=[]
    for c in db.scalars(upcoming):
        days=(c.expected_completion-today).days
        label='Completion overdue' if days<0 else 'Due today' if not days else f'Due in {days} day'+('s' if days!=1 else '')
        rows.append((c.expected_completion,label,c.incident_number,'/cases/'+c.id,days<=0))
    for c in db.scalars(pickup):
        for row in inventory(db,c,clock)[0]:
            e=row['e']
            if row['overdue'] and (user.role=='manager' or user.id in (e.examiner_id,c.primary_examiner_id)):
                rows.append((row['due'],'Pickup overdue',c.incident_number+' · #'+e.item_number,
                             '/cases/'+c.id+'/pickup',True))
    return sorted(rows)

@app.get('/inbox')
def inbox(request:Request,view:str='unread',page:int=1):
    if view not in ('unread','all') or not 1<=page<=100000:
        raise HTTPException(400,'Unknown inbox view')
    with DB() as db:
        u,s=auth(db,request)
        stmt=(select(Notice,Case.incident_number,User.first_name,User.last_name,Evidence.item_number,
                     Publication.status,Agency.name)
              .join(Case,Case.id==Notice.case_id).join(Agency,Agency.id==Case.agency_id)
              .join(User,User.id==Notice.actor_id).outerjoin(Evidence,Evidence.id==Notice.evidence_id)
              .outerjoin(Publication,Publication.id==Notice.report_id).where(visible(u)))
        if view=='unread':stmt=stmt.where(Notice.read_at.is_(None))
        rows=db.execute(stmt.order_by(Notice.created.desc(),Notice.id.desc()).offset((page-1)*25).limit(26)).all()
        return render('inbox.html',u=u,s=s,active='Inbox',rows=rows[:25],more=len(rows)>25,
                      view=view,page=page,due=deadlines(db,u,now()),
                      assignment_states=assignment_states(db,u,rows[:25]))

@app.post('/inbox/read')
async def read(request:Request):
    with DB() as db:
        u,s=auth(db,request)
        f=await form(request,s)
        ids=set(f.getlist('notice'))
        if not 1<=len(ids)<=25:raise HTTPException(400,'Select notices to mark as read.')
        rows=db.scalars(select(Notice).where(visible(u),Notice.id.in_(ids))
                        .order_by(Notice.id).with_for_update()).all()
        if len(rows)!=len(ids):raise HTTPException(404,'Notice unavailable')
        stamp=now()
        for notice in rows:
            if notice.read_at is None:
                notice.read_at=stamp
                audit(db,u,'notice_read','notice',notice.id)
        db.commit()
        return redirect('/inbox?view=all' if f.get('view')=='all' else '/inbox')
