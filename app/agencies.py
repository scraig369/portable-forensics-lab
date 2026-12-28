from app.site_config import SITE, LOGO
"""Approved directory and manager-only maintenance."""
import re
from sqlalchemy import Index, func, select
from sqlalchemy.exc import IntegrityError
from fastapi import HTTPException, Request
from app.models import Agency, Audit

DIRECTORY = {SITE['code']: SITE['parent_agency']}
DIRECTORY_INDEXES = (
    Index('uq_agencies_abbreviation', func.upper(Agency.abbreviation), unique=True),
    Index('uq_agencies_name_ci', func.upper(Agency.name), unique=True),
)
ALIASES = {}

def name_key(name):
    return re.sub(r' (?:township|borough)$', '', re.sub(r' police department$', '', name.casefold().strip()))

def seed_directory(db):
    existing = list(db.scalars(select(Agency)))
    for abbreviation, name in DIRECTORY.items():
        approved_keys = {name_key(candidate) for candidate in (name, *ALIASES.get(abbreviation, ()))}
        matches = [a for a in existing if name_key(a.name) in approved_keys]
        if len(matches) > 1 or any(a.abbreviation and a.abbreviation.upper() == abbreviation and a not in matches for a in existing):
            raise RuntimeError(f'Ambiguous existing agency for {abbreviation}; reconcile before upgrading')
        if matches:
            agency = matches[0]
            if agency.abbreviation == abbreviation:
                continue
            previous = agency.abbreviation
            agency.abbreviation = abbreviation
        else:
            agency = Agency(name=name, abbreviation=abbreviation, internal=abbreviation == SITE['code'])
            db.add(agency)
            previous = None
        db.flush()
        db.add(Audit(action='agency_directory_seeded', object_type='agency', object_id=agency.id,
                     detail={'previous_abbreviation': previous, 'abbreviation': abbreviation}))

def register_routes():
    from app.main import app, DB, auth, audit, form, redirect, render, required

    @app.get('/admin/agencies')
    def directory(request: Request):
        with DB() as db:
            user, session = auth(db, request, manager=True)
            return render('agencies.html', u=user, s=session, active='Administration',
                          agencies=db.scalars(select(Agency).order_by(Agency.name)).all())

    @app.post('/admin/agencies')
    @app.post('/admin/agencies/{agency_id}')
    async def save(request: Request, agency_id: str = ''):
        with DB() as db:
            user, session = auth(db, request, manager=True)
            fields = await form(request, session)
            name = required(fields, 'name', 200)
            abbreviation = required(fields, 'abbreviation', 50).upper()
            if not re.fullmatch(r'[A-Z0-9][A-Z0-9-]{0,49}', abbreviation):
                raise HTTPException(400, 'Enter an abbreviation using letters, numbers or hyphens')
            agency = db.get(Agency, agency_id, with_for_update=True) if agency_id else Agency(internal=False)
            if agency is None:
                raise HTTPException(404, 'Agency not found')
            active = fields.get('active') == 'yes'
            if agency.internal and (not active or abbreviation != SITE['code']):
                raise HTTPException(400, 'The internal agency must remain active with its configured abbreviation')
            previous = {'name': agency.name, 'abbreviation': agency.abbreviation, 'active': agency.active} if agency_id else None
            agency.name, agency.abbreviation, agency.active = name, abbreviation, active
            db.add(agency)
            try:
                db.flush()
                audit(db, user, 'agency_updated' if agency_id else 'agency_created', 'agency', agency.id,
                      {'previous': previous, 'name': name, 'abbreviation': abbreviation, 'active': active})
                db.commit()
            except IntegrityError as exc:
                raise HTTPException(409, 'This agency name or abbreviation already exists') from exc
            return redirect('/admin/agencies')
