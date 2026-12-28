from app.site_config import SITE
"""S11 read-only projection of the current professional registers."""
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request
from sqlalchemy import select

from app.db import DB
from app.main import NAV, app, auth, render
from app.models import LabEntry, User, now


@dataclass
class Totals:
    courses: int = 0
    hours: Decimal = Decimal('0.00')
    hearings: int = 0
    qualified: int = 0


def _date(value):
    if isinstance(value, str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def _credential(data, today):
    name, issuer = data.get('Certification'), data.get('Issuer')
    status = data.get('Credential status')
    earned = _date(data.get('Earned date'))
    expires = _date(data.get('Expiration date'))
    perpetual = data.get('No expiration') == 'Yes' and data.get('Expiration date', '') == ''
    dated = data.get('No expiration') == 'No' and expires and earned and expires >= earned
    if (not all(isinstance(v, str) and v.strip() for v in (name, issuer))
            or not earned or earned > today or not (dated or perpetual)
            or status not in ('Active', 'Suspended', 'Expired', 'Revoked', 'Retired')):
        return None
    # Preserve the register value, even when an Active entry is past its end date.
    current = status == 'Active' and (perpetual or expires >= today)
    if status != 'Active':
        standing = status
    elif current:
        standing = 'Expires today' if expires == today else 'Current'
    else:
        standing = 'Expired by date'
    return dict(name=name, issuer=issuer, status=status, earned=earned, expires=expires,
                current=current, standing=standing)


def summarize(entries, today):
    """Count each live register row once, excluding revisions and attachments."""
    years = {today.year: Totals()}
    career = Totals()
    credentials = []
    skipped = 0
    for kind, data in entries:
        if not isinstance(data, dict):
            skipped += 1
            continue
        if kind == 'certifications':
            row = _credential(data, today)
            if row:
                credentials.append(row)
            else:
                skipped += 1
            continue
        if kind == 'training':
            when = _date(data.get('Completion date'))
            hours = data.get('Hours')
            if (not isinstance(hours, str) or not re.fullmatch(r'[0-9]{1,10}(\.[0-9]{1,2})?', hours)
                    or Decimal(hours) <= 0):
                skipped += 1
                continue
        elif kind == 'testimony':
            when = _date(data.get('Hearing date'))
            if data.get('Qualified as expert') not in ('Yes', 'No'):
                skipped += 1
                continue
        else:
            continue
        if not when or when > today:
            skipped += 1
            continue
        for total in (career, years.setdefault(when.year, Totals())):
            if kind == 'training':
                total.courses += 1
                total.hours += Decimal(hours)
            else:
                total.hearings += 1
                total.qualified += data['Qualified as expert'] == 'Yes'

    credentials.sort(key=lambda c: (not c['current'], c['expires'] or date.max,
                                    c['name'].casefold(), c['issuer'].casefold()))
    return dict(annual=sorted(years.items(), reverse=True), career=career, skipped=skipped,
                credentials=credentials, current=sum(c['current'] for c in credentials))


@app.get('/lab-summary')
def professional_summary(request: Request, person: str = ''):
    with DB() as db:
        viewer, session = auth(db, request, touch=False)
        if len(request.query_params.getlist('person')) > 1:
            raise HTTPException(400, 'Select one examiner.')
        person = person or viewer.id
        people = {p.id: p for p in db.execute(
            select(User.id, User.first_name, User.last_name, User.active, User.rank, User.department,
                   User.username)
            .order_by(User.last_name, User.first_name, User.id))}
        if person not in people:
            raise HTTPException(404, 'Examiner unavailable.')
        # Distinguish namesakes without adding identifiers to every printed summary.
        names = Counter((p.first_name, p.last_name) for p in people.values())
        namesakes = {p.id for p in people.values() if names[p.first_name, p.last_name] > 1}
        today = now().astimezone(ZoneInfo(SITE['timezone'])).date()
        entries = db.execute(select(LabEntry.kind, LabEntry.data).where(
            LabEntry.owner == person, LabEntry.kind.in_(('training', 'certifications', 'testimony'))
        ).order_by(LabEntry.id))
        return render('professional_summary.html', u=viewer, s=session, active=NAV[8],
                      today=today, people=people, examiner=people[person], namesakes=namesakes,
                      **summarize(entries, today))
