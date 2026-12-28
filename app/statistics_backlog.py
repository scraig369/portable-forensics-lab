from app.site_config import SITE
"""Current item backlog and documented receipt-to-completion turnaround."""
from collections import defaultdict
from datetime import timezone
from zoneinfo import ZoneInfo

from app.workflow import current_status

TERMINAL = frozenset(('Completed', 'unable to process', 'cancelled'))
EASTERN = ZoneInfo(SITE['timezone'])


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def summarize(evidence, audits, year, as_of):
    """Backlog is current across all years; turnaround follows the report's receipt cohort."""
    completed_events = defaultdict(list)
    for event in audits:
        if event.object_type != 'evidence' or event.action != 'whiteboard_updated':
            continue
        change = (event.detail or {}).get('changes', {}).get('status', {})
        if isinstance(change, dict) and change.get('new') == 'Completed':
            completed_events[event.object_id].append(utc(event.at))

    ages = []
    turnaround = []
    for item in evidence:
        receipt = utc(item.received)
        state = current_status(item.status)
        if state not in TERMINAL:
            ages.append(max(0, (utc(as_of).astimezone(EASTERN).date() - receipt.astimezone(EASTERN).date()).days))
        in_period = year.includes(receipt) if isinstance(year, ReportingPeriod) else (
            year == 'all' or str(receipt.astimezone(EASTERN).year) == year)
        if state == 'Completed' and in_period:
            recorded = [at for at in completed_events[item.id] if at >= receipt and at <= utc(as_of)]
            if recorded:
                turnaround.append((max(recorded) - receipt).total_seconds() / 86400)
    return dict(backlog_count=len(ages), backlog_average=round(sum(ages) / len(ages), 1) if ages else None,
                backlog_oldest=max(ages, default=None), backlog_30=sum(age >= 30 for age in ages),
                backlog_90=sum(age >= 90 for age in ages),
                turnaround_average=round(sum(turnaround) / len(turnaround), 1) if turnaround else None,
                turnaround_count=len(turnaround))


class ReportingPeriod:
    """Inclusive local calendar months, shared by the dashboard and exports."""
    def __init__(self, query, today):
        import re
        from datetime import date
        from fastapi import HTTPException
        from urllib.parse import urlencode

        year = query.get('year', 'all')
        start = query.get('month', '')
        end = query.get('end_month', '') or start
        if year != 'all' and (not re.fullmatch(r'[0-9]{4}', year) or year == '0000'):
            raise HTTPException(400, 'Choose a four-digit reporting year.')
        self.year = year
        self.current = today.strftime('%Y-%m')
        self.start, self.end = start, end
        if start or end:
            if not all(re.fullmatch(r'[0-9]{4}-(0[1-9]|1[0-2])', v) and v[:4]!='0000' for v in (start,end)):
                raise HTTPException(400, 'Select calendar months in YYYY-MM format.')
            if end < start:
                raise HTTPException(400, 'End month must be the same as or later than start month.')
            if year != 'all' and (start[:4]!=year or end[:4]!=year):
                raise HTTPException(400, 'Select a year or a month range separately.')
            labels = [date.fromisoformat(v+'-01').strftime('%B %Y') for v in (start,end)]
            self.label = labels[0] if start==end else ' – '.join(labels)
            self.slug = start if start==end else start+'-to-'+end
            self.query = urlencode(dict(month=start,end_month=end))
        else:
            self.label = year if year!='all' else 'All available years'
            self.slug = year
            self.query = urlencode(dict(year=year))

    def includes(self, stamp):
        if not stamp:
            return False
        key = utc(stamp).astimezone(EASTERN).date().isoformat()[:7]
        if self.start:
            return self.start <= key <= self.end
        return self.year=='all' or key[:4]==self.year
