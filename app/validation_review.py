"""Read-only comparison of inventory versions with linked, recorded tests."""
from collections import defaultdict
from datetime import date

from fastapi import HTTPException, Request
from sqlalchemy import select

from app.db import DB
from app.main import EASTERN, NAV, app, auth, render
from app import lab_admin
from app.models import LabEntry, now


FIELDS = {
    'equipment': ('Equipment name', 'Firmware', 'Equipment status'),
    'licenses': ('Software', 'Current version', 'License status'),
}
VIEWS = {
    'all': 'All assets', 'review': 'Active requiring review', 'active': 'Active',
    'inactive': 'Other inactive', 'retired': 'Retired or disposed', 'unknown': 'Unknown status',
}
UNKNOWN = {'', '-', '—', '?', 'unknown', 'unspecified', 'n/a', 'na', 'not applicable',
           'none', 'not recorded', 'not listed', 'not known', 'not available'}


def _text(entry, field):
    value = entry.data.get(field) if isinstance(entry.data, dict) else None
    return value.strip() if isinstance(value, str) else ''


def _test(entry, today):
    value = _text(entry, 'Test date')
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value or day > today:
            day = None
    except ValueError:
        day = None
    outcome = _text(entry, 'Outcome')
    complete = all(_text(entry,field) for field in ('Test description','Expected result','Actual result'))
    return dict(id=entry.id, day=day, version=_text(entry, 'Version tested'), complete=complete,
                outcome=outcome if outcome in lab_admin.OPTIONS['Outcome'].split(';') else 'Unknown')


def _comparison(version, tests, latest):
    # The validation register records calendar days. Record IDs and edit times
    # cannot establish which of several tests on one day came last.
    if not tests:
        return 'No validation recorded', 'amber'
    if any(not t['complete'] or t['day'] is None or t['outcome']=='Unknown' or t['version'].casefold() in UNKNOWN
           for t in tests):
        return 'Check incomplete history', 'amber'
    if len({(t['version'], t['outcome']) for t in latest}) > 1:
        return 'Conflicting latest tests', 'amber'
    if version.casefold() in UNKNOWN:
        return 'Current version unknown', 'amber'
    if latest[0]['version'] != version:
        if any(t['version']==version for t in tests):
            return 'Latest test on another version', 'amber'
        return 'No test for current version', 'amber'
    outcome = latest[0]['outcome']
    if outcome == 'Pass' and any(t['version']==version and t['outcome']!='Pass' for t in tests):
        return 'Mixed results for this version', 'amber'
    return outcome + ' recorded', {'Pass':'green', 'Fail':'red', 'Conditional':'amber'}[outcome]


def review(entries, today):
    assets = []
    by_asset = defaultdict(list)
    for entry in entries:
        if entry.kind in FIELDS:
            assets.append(entry)
        elif entry.kind == 'validation':
            by_asset[entry.parent].append(_test(entry, today))
    rows = []
    for asset in assets:
        name_key, version_key, status_key = FIELDS[asset.kind]
        version = _text(asset, version_key)
        status = _text(asset, status_key)
        if status not in lab_admin.OPTIONS[status_key].split(';'):
            status, group = 'Unknown', 'unknown'
        elif status in ('Retired','Disposed'):
            group = 'retired'
        else:
            group = 'active' if status=='Active' else 'inactive'
        tests = sorted(by_asset.pop(asset.id, []),
                       key=lambda t: (t['day'] or date.max, t['id']), reverse=True)
        latest = [t for t in tests if t['day']==tests[0]['day']]
        label, color = _comparison(version, tests, latest)
        rows.append(dict(id=asset.id, kind=asset.kind, name=_text(asset,name_key) or 'Unnamed asset',
                         number=_text(asset,'Asset number') if asset.kind=='equipment' else '',
                         status=status, group=group, version=version, latest=latest,
                         earlier=tests[len(latest):], label=label, color=color,
                         attention=group=='active' and color!='green'))
    rows.sort(key=lambda row: (not row['attention'], row['group']!='active',
                               row['name'].casefold(), row['id']))
    unlinked = sorted((t for tests in by_asset.values() for t in tests), key=lambda t:t['id'])
    return rows, unlinked


@app.get('/lab-validation')
def validation_review(request:Request, view:str='all', q:str=''):
    with DB() as db:
        u,s = auth(db,request)
        if view not in VIEWS or len(q)>150:
            raise HTTPException(400,'Check the validation filters.')
        today = now().astimezone(EASTERN).date()
        entries = db.scalars(select(LabEntry).where(LabEntry.kind.in_((*FIELDS,'validation'))))
        rows, unlinked = review(entries,today)
        counts = dict.fromkeys(VIEWS,0)
        counts['all'] = len(rows)
        selected = []
        for row in rows:
            counts[row['group']] += 1
            counts['review'] += int(row['attention'])
            if view not in ('all',row['group']) and not (view=='review' and row['attention']):
                continue
            if q.strip().casefold() in ' '.join([row['name'],row['number'],row['version']]).casefold():
                selected.append(row)
        return render('validation_review.html',u=u,s=s,active=NAV[9],rows=selected,
                      unlinked=unlinked,views=VIEWS,counts=counts,view=view,q=q)
