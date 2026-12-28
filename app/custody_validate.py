"""Read-only consistency validation of physical custody; no inferred historical events."""
from collections import defaultdict
import json

from sqlalchemy import select, text

from app.db import DB
from app.models import (Audit, CustodyItem, CustodyTransaction, Evidence, EvidenceIntake,
                        EvidenceSubmission, Lookup, SchemaVersion, SubmissionItem, User)
from app.transfer_attestation import matches_pickup, timestamp, verify


def check(test, reason):
    if not test:
        raise RuntimeError('Custody consistency failure: '+reason)


def same(a, b):
    # bool and int compare equal in Python. They are different ledger values.
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def matches(data, **expected):
    return isinstance(data, dict) and all(k in data and same(data[k], v) for k, v in expected.items())


def item_audits(db):
    result = {}
    for event in db.scalars(select(Audit).where(Audit.action.startswith('custody_', autoescape=True),
                                                Audit.object_type=='evidence')):
        check(isinstance(event.detail, dict), 'Malformed item audit')
        ident = event.detail.get('transaction_id')
        if not ident and event.action not in ('custody_receipt_recorded', 'custody_internal_location',
                                              'custody_boundary_in', 'custody_boundary_out'):
            continue  # Other legacy informational entries need not represent movements.
        check(isinstance(ident, str) and ident, 'Missing item audit transaction')
        key = (ident, event.object_id)
        check(key not in result, 'Duplicate linked audit entry')
        result[key] = event
    return result


def check_event(tx, item, prior, event):
    detail = tx.details
    after = item.after
    direction = detail.get('boundary_direction')
    check(event and event.actor_id == tx.actor_id, 'Missing or misattributed item audit')
    data = event.detail
    if direction is not None:
        check(direction in ('IN','OUT') and tx.kind in ('baseline','transfer'),
              'Invalid boundary transaction')
        check(event.action == 'custody_boundary_'+direction.lower()
              and matches(data, case_id=tx.case_id, direction=direction, reason=detail['reason'],
                          **{'from': detail['transferred_from'], 'to': detail['transferred_to']}),
              'Boundary audit mismatch')
        if direction == 'OUT':
            check(not prior or not prior.after.get('outside'), 'Repeated OUT')
            check(matches(after, outside=True, holder_id=None, location_id=None, rack_slot=None,
                          holder_name=detail['transferred_to']) and after['holder_name'],
                  'Invalid external release')
        else:
            check(prior and prior.after.get('outside') and after.get('outside') is False,
                  'Invalid return')
        return

    # Historical corrections, acknowledgments and internal personnel transfers
    # are not IN/OUT events. A missing return may not become an internal move.
    check(not after.get('outside') and not (prior and prior.after.get('outside')),
          'Missing boundary transfer')
    check(event.action not in ('custody_boundary_in','custody_boundary_out'),
          'Unexpected boundary audit')
    if tx.kind == 'receipt':
        check(item.before == {} and event.action == 'custody_receipt_recorded'
              and matches(data, case_id=tx.case_id, sequence=item.sequence,
                          actual_at=timestamp(item.actual_at), location=after['location'],
                          rack_slot=after['rack_slot'], reported_receiver=after['holder_name'],
                          unsigned='attestation' not in detail), 'Receipt audit mismatch')
    elif detail.get('internal_location_only') or event.action == 'custody_internal_location':
        check(tx.kind in ('baseline','move') and event.action == 'custody_internal_location'
              and matches(data, case_id=tx.case_id, new_location=after['location'],
                          rack_slot=after['rack_slot'])
              and (not prior or data.get('previous_location') == prior.after['location']),
              'Internal location audit mismatch')
    else:
        check(event.action != 'custody_receipt_recorded'
              and data.get('case_id', tx.case_id) == tx.case_id
              and same(data.get('sequence', item.sequence), item.sequence),
              'Historical audit mismatch')


def check_signed_intake(db, tx, rows, intake):
    sid = intake['submission_id']
    sub = db.get(EvidenceSubmission, sid)
    check(sub and sub.state=='Completed' and sub.case_id==tx.case_id
          and type(intake['revision']) is int and sub.revision >= intake['revision']+1,
          'Invalid signed submission')
    items = db.scalars(select(SubmissionItem).filter_by(submission_id=sid)).all()
    pairs = {r.evidence_id:r.id for r in items}
    check(len(pairs) == len(items) and pairs == intake['items'], 'Signed submission items changed')
    completed = db.scalars(select(Audit).filter_by(action='submission_completed',
                                                  object_type='submission', object_id=sid)).all()
    check(len(completed)==1 and completed[0].actor_id == tx.actor_id
          and matches(completed[0].detail, case_id=tx.case_id, item_count=len(rows)),
          'Signed submission completion mismatch')
    # Compare historical snapshots. A subsequent authorized description edit
    # must neither invalidate the original receipt nor alter its display.
    registered = {row.evidence_id:row for row in rows}
    for event in db.scalars(select(Audit).where(Audit.action=='evidence_registered',
                                                Audit.object_type=='evidence',
                                                Audit.object_id.in_(tuple(registered)))):
        row = registered.pop(event.object_id, None)
        check(row and event.actor_id == tx.actor_id
              and matches(event.detail, case_id=tx.case_id, submission_id=sid, physical=True,
                          received=timestamp(row.actual_at), item_number=row.after['item_number'],
                          description=row.after['description'], receiver_id=row.after['holder_id'],
                          storage_id=row.after['location_id'], rack_slot=row.after['rack_slot'],
                          condition=row.after['condition']), 'Signed registration mismatch')
    check(not registered, 'Missing signed registration')


def check_pickups(db, txs, grouped, *, case_id=None):
    """Every pickup must consume its exact final OUT group once, including mixed batches."""
    remaining = {t.id for t in txs.values() if t.details.get('final_return')}
    query = select(Audit).where(Audit.action=='pickup_return')
    if case_id is not None:
        query = query.where(Audit.object_id==case_id)
    for event in db.scalars(query):
        data = event.detail
        ids = data.get('transactions')
        check(event.object_type=='case' and isinstance(ids, list) and ids, 'Invalid return linkage')
        expected = {}
        for ident in ids:
            check(ident in remaining, 'Unlinked or repeated return transaction')
            remaining.remove(ident)
            tx = txs[ident]
            d = tx.details
            check(tx.case_id == event.object_id and tx.actor_id == event.actor_id
                  and d['boundary_direction']=='OUT' and d['final_return'] is True,
                  'Return transaction mismatch')
            check(type(data.get('internal')) is bool and
                  data['internal'] == ('attestation' not in d)
                  and ('attestation_digest' in d) == ('attestation' in d),
                  'Return signature requirement mismatch')
            if 'attestation' in d:
                check(len(ids)==1 and data.get('attestation_digest')==d['attestation_digest']
                      and matches_pickup(d['attestation'],data), 'Witnessed pickup mismatch')
            else:
                check('attestation_digest' not in data, 'Unexpected witnessed return linkage')
            check(type(data.get('internal')) is bool
                  and d['reason']==('Returned to Evidence' if data['internal'] else 'Returned to PD')
                  and matches(data, actor=d['transferred_from'], recipient=d['transferred_to'],
                              agency=d['recipient_agency'], reference=d['reference'],
                              acknowledgment=d['acknowledgment'], notes=d['notes']),
                  'Return details mismatch')
            for row in grouped[ident]:
                check(row.evidence_id not in expected and timestamp(row.actual_at)==data['actual']
                      and row.after['holder_agency']==d['recipient_agency'], 'Return item mismatch')
                expected[row.evidence_id] = dict(id=row.evidence_id, number=row.after['item_number'],
                                                  description=row.after['description'], sequence=row.sequence-1)
        entries = data.get('items')
        check(isinstance(entries,list) and len(entries)==len(expected)
              and same({e['id']:e for e in entries}, expected), 'Return inventory mismatch')
    check(not remaining, 'Missing final return audit')


def check_protection(db):
    """Compare the restored trigger definitions with app.db.protect_custody_history.

    Deliberately read catalogs only. Never probe protection by attempting to
    edit a record, and never install or enable anything during validation.
    """
    tables = ('custody_transactions','custody_items')
    dialect = db.get_bind().dialect.name
    if dialect == 'sqlite':
        definitions = db.scalars(text("""
            SELECT sql FROM main.sqlite_master
            WHERE type='trigger' AND tbl_name IN ('custody_items','custody_transactions')
        """))
        observed = {' '.join(sql.lower().split()) for sql in definitions if sql}
        for table in tables:
            for action in ('update','delete'):
                expected = (f"create trigger {table}_protect_{action} before {action} on {table} "
                            "begin select raise(abort, 'custody history is append-only'); end")
                check(expected in observed, 'Missing or changed append-only protection')
    elif dialect == 'postgresql':
        # 27 is a row-level BEFORE DELETE OR UPDATE trigger. Exclude partial
        # UPDATE OF / WHEN rules, disabled and replica-only triggers.
        rows = db.execute(text("""
            SELECT c.relname, p.prosrc
            FROM pg_catalog.pg_trigger t
            JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
            JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
            JOIN pg_catalog.pg_language l ON l.oid=p.prolang
            WHERE t.tgrelid IN (pg_catalog.to_regclass('custody_transactions'),
                                pg_catalog.to_regclass('custody_items'))
              AND t.tgname='dfl_custody_protect' AND NOT t.tgisinternal
              AND t.tgtype=27 AND t.tgqual IS NULL AND t.tgattr::text=''
              AND (t.tgenabled='A' OR (t.tgenabled='O' AND
                   pg_catalog.current_setting('session_replication_role')<>'replica'))
              AND p.proname='dfl_custody_append_only' AND l.lanname='plpgsql'
        """))
        expected = "begin raise exception 'custody history is append-only'; end;"
        protected = {table for table, body in rows if ' '.join(body.lower().split()) == expected}
        check(protected==set(tables), 'Missing or changed append-only protection')
    else:
        raise RuntimeError('Unsupported custody history database')


def _validate(db):
    if db.scalar(select(SchemaVersion.version)) not in range(6,18):
        raise RuntimeError('Custody schema not ready')
    check_protection(db)
    txs = {x.id:x for x in db.scalars(select(CustodyTransaction))}
    audits = item_audits(db)
    users = set(db.scalars(select(User.id)))
    locations = set(db.scalars(select(Lookup.id).filter_by(domain='Storage locations')))
    physical = {e.id:e for e in db.scalars(select(Evidence).join(
        EvidenceIntake,EvidenceIntake.evidence_id==Evidence.id).where(EvidenceIntake.physical.is_(True)))}
    grouped = defaultdict(list)
    last = {}
    for item in db.scalars(select(CustodyItem).order_by(CustodyItem.evidence_id,CustodyItem.sequence)):
        check(item.transaction_id in txs,'Missing transaction')
        check(item.evidence_id in physical,'Missing registered physical item')
        tx = txs[item.transaction_id]
        e = physical[item.evidence_id]
        check(tx.case_id==e.case_id,'Case linkage mismatch')
        check(tx.actor_id in users and ('actor' not in tx.details or tx.details['actor']['id']==tx.actor_id),
              'Transaction actor mismatch')
        prior = last.get(e.id)
        check(type(item.sequence) is int and item.sequence==(prior.sequence+1 if prior else 1),
              'Non-contiguous history')
        check(item.previous_id==(prior.id if prior else None),'Broken predecessor link')
        if prior:
            check(same(item.before,prior.after),'Before snapshot differs from prior event')
            check(item.actual_at>=prior.actual_at,'Event timestamps out of order')
            check(tx.kind not in ('baseline','receipt'),'Repeated initial event')
        else:
            check(tx.kind in ('baseline','receipt'),'Missing initial record')
        check_event(tx,item,prior,audits.pop((tx.id,e.id),None))
        if not item.after.get('outside'):
            check(item.after.get('holder_id') in users,'Missing recorded custodian')
            check(item.after.get('location_id') in locations,'Missing storage reference')
        slot = item.after.get('rack_slot')
        rack = item.after.get('location')=='Power / Preservation Rack'
        check((type(slot) is int and 1<=slot<=25) if rack else slot is None,
              'Invalid rack projection in event')
        if tx.kind=='ack':
            check(prior and prior.after.get('ack_pending') and prior.after.get('holder_id')==tx.actor_id
                  and not item.after.get('ack_pending'),'Invalid acknowledgment')
        grouped[tx.id].append(item)
        last[e.id] = item
    check(not audits,'Item audit lacks linked transaction or item')
    check(set(txs)==set(grouped),'Transaction without linked items')
    receipts = defaultdict(list)
    for event in db.scalars(select(Audit).where(Audit.action=='transfer_attested')):
        check(event.object_type=='case', 'Invalid attestation audit type')
        receipts[event.detail['transaction_id']].append((event.actor_id,event.object_id,event.detail['digest']))
    for tx in txs.values():
        rows = grouped[tx.id]
        verify(tx,rows)
        if 'attestation' in tx.details:
            check(receipts.pop(tx.id,[])==[(tx.actor_id,tx.case_id,tx.details['attestation_digest'])],
                  'Missing or inconsistent attestation audit')
            record = tx.details['attestation']['record']
            if 'intake' in record:
                check_signed_intake(db,tx,rows,record['intake'])
    check(not receipts,'Attestation audit lacks transaction')
    check_pickups(db,txs,grouped)
    for eid,item in last.items():
        check(physical[eid].rack_slot==item.after.get('rack_slot'),'Current rack assignment differs from ledger')
    return {'transactions':len(txs), 'item_events':sum(map(len,grouped.values())),
            'physical_items':len(physical), 'legacy_unconfirmed':len(physical)-len(last),
            'pending_acknowledgments':sum(bool(row.after.get('ack_pending')) for row in last.values())}


def validate(db):
    # Never flush a staged edit while inspecting a recovered view. Avoid
    # including malformed audit data, party names or paths in diagnostics.
    try:
        with db.no_autoflush:
            return _validate(db)
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError, RecursionError):
        raise RuntimeError('Custody consistency failure: malformed history') from None


if __name__=='__main__':
    with DB() as db:
        print(json.dumps(validate(db),sort_keys=True))
