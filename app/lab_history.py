from app.site_config import SITE
"""Cross-check the eight lab registers on a stationary recovery copy."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import re
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import undefer

from app.models import Audit, LabDocument, LabEntry, LabHistory, User


_ERROR = 'Lab register history is inconsistent'
_EASTERN = ZoneInfo(SITE['timezone'])


def _require(condition):
    if not condition:
        raise RuntimeError(_ERROR)


def _identifier(value):
    return isinstance(value, str) and bool(value.strip())


def _utc(value):
    _require(isinstance(value, datetime))
    # SQLite drops the UTC timezone when reloading timestamps.
    return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None
            else value.astimezone(timezone.utc))


def _revision(value):
    _require(type(value) is int and value > 0)
    return value


def _history(db, entries, users, admin):
    versions = {}
    counts = Counter()
    for item in db.scalars(select(LabHistory)):
        key = (item.entry, _revision(item.revision))
        row = entries[item.entry]
        snapshot = item.snapshot
        _require(key not in versions and item.revision <= row.revision and item.actor in users)
        _require(isinstance(snapshot, dict) and set(snapshot) == {'owner', 'parent', 'data'}
                 and snapshot['owner'] == row.owner)
        if item.revision == 1 and row.kind not in admin.PERSONAL:
            _require(item.actor == row.owner)
        parent = snapshot['parent']
        if parent in ('', None):
            _require(row.kind not in ('maintenance', 'validation'))
            parent = None
        else:
            _require(row.kind in ('maintenance', 'validation', 'expenses') and
                     entries[parent].kind in ('equipment', 'licenses'))
        # Validate a detached copy in original form order, including the
        # financial fields hidden from non-manager views. Never edit stored JSON.
        spec = admin.fields(row.kind, True)
        data = snapshot['data']
        _require(isinstance(data, dict) and data.keys() == spec.keys() and
                 all(isinstance(v, str) and v == v.strip() for v in data.values()))
        ordered = {name: data[name] for name in spec}
        at = _utc(item.at)
        admin.validate(ordered, spec, at.astimezone(_EASTERN).date())
        _require(ordered == data)
        if item.revision == row.revision:
            _require(row.data == data and (row.parent == parent or
                     (row.parent == '' and parent is None)))
            # The original create form supplied '' for an absent asset.
            # Edits reload the SQL NULL. Both fingerprints survive restoration.
            parents = (parent,) if parent else (None, '')
            _require(any(row.fingerprint == admin.fingerprint(row.kind, row.owner, p, ordered)
                         for p in parents))
        versions[key] = (item.actor, at, parent)
        counts[row.id] += 1
    # Bound work by actual history rows, even with a damaged revision counter.
    _require(all(counts[row.id] == row.revision for row in entries.values()))
    for (entry, rev), (_, at, parent) in versions.items():
        if rev > 1:
            _require(versions[entry, rev - 1][1] <= at)
        if parent:
            _require(versions[parent, 1][1] <= at)
    return versions


def _documents(db, versions, users, limit):
    documents = {}
    seen = set()
    # Consume one attachment at a time. Only metadata is retained for audit checks.
    stmt = select(LabDocument).options(undefer(LabDocument.content)).execution_options(yield_per=1)
    for item in db.scalars(stmt):
        _require(_identifier(item.id) and item.id not in documents and item.actor in users)
        at = _utc(item.at)
        rev = _revision(item.revision)
        _require(versions[item.entry, rev][1] <= at)
        following = versions.get((item.entry, rev + 1))
        _require(not following or at <= following[1])
        _require(_identifier(item.title) and item.title == item.title.strip()
                 and len(item.title) <= 120 and '\x00' not in item.title)
        _require(isinstance(item.content, bytes) and len(item.content) <= limit and
                 item.content.startswith(b'%PDF-') and
                 hashlib.sha256(item.content).hexdigest() == item.sha256)
        key = (item.entry, item.sha256)
        _require(key not in seen)
        seen.add(key)
        documents[item.id] = (item.entry, rev, item.actor, at, item.sha256)
    return documents


def _events(db, entries, versions, documents, users, admin):
    changes = set()
    uploads = set()
    exports = downloads = 0
    totals = Counter(row.kind for row in entries.values())
    stmt = select(Audit).where(Audit.action.startswith('lab_', autoescape=True))
    for event in db.scalars(stmt):
        kind, entry, detail = event.object_type, event.object_id, event.detail
        _require(event.actor_id in users and kind in admin.TITLES and isinstance(detail, dict))
        at = _utc(event.at)
        if event.action == 'lab_export':
            _require(entry is None and type(detail['count']) is int
                     and 0 <= detail['count'] <= totals[kind])
            # CSV events retain the original count-only shape. Generated
            # workbooks and PDFs record their digest, but no retained bytes.
            if set(detail) != {'count'}:
                _require(set(detail) == {'count', 'format', 'sha256'} and
                         detail['format'] in ('xlsx', 'pdf') and
                         re.fullmatch('[0-9a-f]{64}', detail['sha256']))
            exports += 1
            continue
        _require(entries[entry].kind == kind)
        if event.action in ('lab_created', 'lab_updated'):
            rev = _revision(detail['revision'])
            key = (entry, rev)
            # Audit and history rows are inserted by a single flush. Their
            # generated timestamps may be tied or assigned in either order.
            _require(set(detail) == {'revision'} and key not in changes and
                     (event.action == 'lab_created') == (rev == 1) and
                     versions[key][0] == event.actor_id)
            changes.add(key)
            continue
        doc = detail['document']
        subject, rev, actor, attached, sha = documents[doc]
        _require(subject == entry and detail['sha256'] == sha and at >= attached)
        if event.action == 'lab_document_added':
            _require(set(detail) == {'document', 'sha256', 'revision'} and
                     _revision(detail['revision']) == rev and actor == event.actor_id
                     and doc not in uploads)
            uploads.add(doc)
        else:
            _require(event.action == 'lab_document_downloaded' and
                     set(detail) == {'document', 'sha256'})
            downloads += 1
    _require(changes == versions.keys() and uploads == documents.keys())
    return downloads, exports


def validate_registers(db):
    """Return aggregate counts only, without autoflush or repairs."""
    from app import lab_admin, lab_documents

    with db.no_autoflush:
        try:
            users = {value for value in db.scalars(select(User.id)) if _identifier(value)}
            entries = {}
            fingerprints = set()
            for row in db.scalars(select(LabEntry)):
                _require(_identifier(row.id) and row.id not in entries and row.kind in lab_admin.TITLES
                         and row.owner in users and row.fingerprint not in fingerprints)
                _revision(row.revision)
                entries[row.id] = row
                fingerprints.add(row.fingerprint)
            versions = _history(db, entries, users, lab_admin)
            documents = _documents(db, versions, users, lab_documents.LIMIT)
            downloads, exports = _events(db, entries, versions, documents, users, lab_admin)
            return dict(entries=len(entries), revisions=len(versions),
                        documents=len(documents), downloads=downloads, exports=exports)
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            # Do not propagate JSON payloads, field names or malformed identifiers.
            raise RuntimeError(_ERROR) from None
