"""Reconcile intake and retained Bench Notes without editing storage or history."""
from datetime import datetime, timezone
from uuid import UUID
from pathlib import PurePosixPath
from hashlib import sha256
import re
import json
from sqlalchemy import select

from app import models as m, storage
from app.upload_identity import attachment_id
from app.report_artifacts import UnsafeArtifact, hash_file, describe


def require(ok, reason):
    if not ok:
        raise UnsafeArtifact(reason)


def within(path, folder):
    require(isinstance(path, str) and isinstance(folder, str), 'Missing retained file path')
    p, base = PurePosixPath(path), PurePosixPath(folder)
    require(not p.is_absolute() and p.as_posix()==path and base.as_posix()==folder
            and p.is_relative_to(base) and p!=base and '..' not in p.parts,
            'Invalid retained file path')
    return p.relative_to(base)


def _events(action, case_id):
    stmt=select(m.Audit).where(m.Audit.action.in_(action))
    if case_id is not None:
        stmt=stmt.where(m.Audit.detail['case_id'].as_string()==case_id)
    return stmt


def _optional_binding(detail, expected):
    # Legacy events have none of these keys. Partial new records must fail.
    if detail.keys() & expected.keys():
        require(expected.items() <= detail.items(), 'Incomplete or mismatched attachment audit binding')


def _utc(value):
    require(isinstance(value,datetime),'Missing intake timestamp')
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _check_upload(row, event):
    # Legacy server-assigned IDs are v4. A v5 name is meaningful only with
    # the corresponding client selection, even if an audit field disappears.
    try:
        key=UUID(row.id)
        if 'upload_id' in event.detail or key.version==5:
            require(attachment_id(event.detail.get('upload_id'))==row.id and
                    {'item_id','media_type'} <= event.detail.keys(),
                    'Mismatched upload receipt')
        else:
            require(key.version==4 and str(key)==row.id, 'Invalid attachment identity')
    except (AttributeError,TypeError,ValueError):
        raise UnsafeArtifact('Invalid upload receipt') from None
    require(_utc(row.created)<=_utc(event.at),'Intake event precedes its attachment')


def _check_annotations(db, photos, case_id):
    # Same ordering as photo_annotations(), replayed from oldest to newest.
    stmt=_events(('intake_photo_annotated',), case_id).order_by(m.Audit.at,m.Audit.id)
    latest={}
    count=0
    for event in db.scalars(stmt):
        d=event.detail
        require(isinstance(d,dict) and isinstance(d.get('attachment_id'),str)
                and d['attachment_id'] in photos,'Orphan photo correction')
        aid=d['attachment_id']
        photo,cid,uploaded=photos[aid]
        require(_utc(event.at)>=uploaded, 'Correction predates its photograph')
        previous_id,previous_description,previous_replacement=latest.get(
            aid,(None,photo.description,None))
        require(event.object_type=='submission' and event.object_id==photo.submission_id
                and event.actor_id and db.get(m.User,event.actor_id)
                and d.get('case_id')==cid and d.get('original_description')==photo.description
                and d.get('previous_description')==previous_description
                and 'previous_superseded_by' in d and d['previous_superseded_by']==previous_replacement
                and 'superseded_by' in d and all(isinstance(d.get(k),str)
                    and d[k].strip() and len(d[k])<=n for k,n in (('description',200),('reason',1000))),
                'Invalid photo correction history')
        replacement=d['superseded_by']
        target_hash=None
        if replacement is not None:
            require(isinstance(replacement,str) and replacement in photos and replacement!=aid,
                    'Invalid replacement photograph')
            target,_,replaced_at=photos[replacement]
            require(_utc(event.at)>=replaced_at, 'Correction predates its replacement')
            require(target.submission_id==photo.submission_id and target.item_id==photo.item_id
                    and not (replacement in latest and latest[replacement][2]),
                    'Inactive or unrelated replacement photograph')
            target_hash=target.sha256
        _optional_binding(d,dict(item_id=photo.item_id,sha256=photo.sha256,
                                 previous_event_id=previous_id,replacement_sha256=target_hash))
        latest[aid]=(event.id,d['description'],replacement)
        count+=1
    return count


def check_intake_history(db, *, case_id=None, counts=None):
    """Audit rows may precede registration, so a draft photo can refer to its submission."""
    actions=('intake_photo_added','supporting_document_added')
    recorded={}
    for event in db.scalars(_events(actions,case_id)):
        d=event.detail
        require(isinstance(d,dict) and isinstance(d.get('attachment_id'),str)
                and d['attachment_id'] not in recorded, 'Invalid or duplicate intake file event')
        recorded[d['attachment_id']]=event
    total=legacy=0
    photos={}
    attachments=select(m.IntakeAttachment)
    if case_id is not None:
        attachments=attachments.join(m.EvidenceSubmission).where(m.EvidenceSubmission.case_id==case_id)
    for row in db.scalars(attachments):
        event=recorded.pop(row.id,None)
        sub=db.get(m.EvidenceSubmission,row.submission_id)
        require(event and sub,'Missing intake file history or submission')
        binding=db.get(m.CaseStorage,sub.case_id)
        require(binding,'Missing intake file binding')
        within(row.relative_path,binding.relative_path)
        item=db.get(m.SubmissionItem,row.item_id) if row.item_id else None
        targets={('submission',sub.id)}
        if row.kind=='photo':
            require(item and item.submission_id==sub.id and row.media_type in ('image/jpeg','image/png'),
                    'Invalid photo item association')
            if item.evidence_id:
                evidence=db.get(m.Evidence,item.evidence_id)
                require(evidence and evidence.case_id==sub.case_id, 'Invalid registered photo item')
                targets.add(('evidence',item.evidence_id))
            action='intake_photo_added'
            photos[row.id]=(row,sub.case_id,_utc(event.at))
            if 'item_id' not in event.detail and event.object_type=='submission':
                legacy+=1
        else:
            require(row.kind=='document' and not row.item_id and row.media_type=='application/pdf',
                    'Invalid submission document association')
            action='supporting_document_added'
        # The item number can be corrected after a draft photo was taken.
        expected=dict(case_id=sub.case_id, submission_id=sub.id, description=row.description,
                      source=row.source,original_name=row.original_name,sha256=row.sha256,
                      bytes=row.size,relative_path=row.relative_path)
        _check_upload(row,event)
        _optional_binding(event.detail,dict(item_id=row.item_id,media_type=row.media_type))
        require(event.actor_id==row.actor_id and db.get(m.User,row.actor_id) and event.action==action
                and (event.object_type,event.object_id) in targets
                and type(event.detail.get('bytes')) is int
                and all(event.detail.get(k)==v for k,v in expected.items()),
                'Intake file does not match its audit record')
        total+=1
    require(not recorded, 'Intake file event without attachment')
    annotations=_check_annotations(db,photos,case_id)
    if counts is not None:
        counts.update(photo_annotations=annotations,legacy_submission_photos=legacy)
    return total


def bench_binding(case_id,actor_id,detail):
    fields={key:value for key,value in detail.items() if key!='scope_sha256'}
    try:
        payload=json.dumps(['bench-export-v1',case_id,actor_id,fields],sort_keys=True,
                           separators=(',',':'),allow_nan=False)
    except (ValueError,TypeError,RecursionError):
        raise UnsafeArtifact('Invalid Bench Notes export metadata') from None
    return sha256(payload.encode('ascii')).hexdigest()


def bench_files(db, case_id=None, *, counts=None):
    """Include download-only history in the review without requiring a file for it."""
    stmt=select(m.Audit).filter_by(action='bench_notes_exported')
    if case_id is not None:
        stmt=stmt.filter_by(object_id=case_id)
    seen=set()
    legacy=0
    for event in db.scalars(stmt):
        d=event.detail
        require(event.object_type=='case' and event.object_id and isinstance(d,dict)
                and 'nas_copy' in d and event.actor_id and db.get(m.User,event.actor_id)
                and db.get(m.Case,event.object_id), 'Invalid Bench Notes export history')
        ident=d.get('export_id')
        chosen=d.get('evidence_ids')
        name=d.get('filename')
        require(isinstance(ident,str) and re.fullmatch(
                    r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}',ident)
                and ident not in seen and isinstance(name,str)
                and re.fullmatch(r'Bench_Notes_[a-zA-Z0-9_-]{1,60}_[0-9]{8}_[0-9]{6}_'
                                 +re.escape(ident[:12])+r'[.]pdf',name)
                and isinstance(d.get('sha256'),str) and re.fullmatch('[0-9a-f]{64}',d['sha256']),
                'Invalid Bench Notes export identity')
        seen.add(ident)
        require(d.get('layout') in ('chronological','grouped') and d.get('scope') in ('case','selected')
                and type(d.get('general_notes')) is bool and type(d.get('note_history')) is bool
                and (d['scope']!='case' or d['general_notes'])
                and isinstance(chosen,list) and (chosen or d['general_notes'])
                and all(isinstance(k,str) and k for k in chosen)
                and len(set(chosen))==len(chosen),'Invalid Bench Notes scope')
        # A case can gain evidence after export. Never compare against today's full roster.
        if chosen:
            case_items=set(db.scalars(select(m.Evidence.id).filter_by(case_id=event.object_id)))
            require(set(chosen)<=case_items, 'Bench Notes export contains unrelated evidence')
        if 'scope_sha256' in d:
            require(d['scope_sha256']==bench_binding(event.object_id,event.actor_id,d),
                    'Bench Notes hash or scope mismatch')
        else:
            legacy+=1
        if d['nas_copy'] is None:
            continue
        binding=db.get(m.CaseStorage,event.object_id)
        require(binding,'Invalid retained Bench Notes reference')
        relative=within(d['nas_copy'],binding.relative_path)
        require(relative.parent==PurePosixPath('3_Reports') and relative.name==d.get('filename')
                and relative.suffix=='.pdf','Incorrect retained Bench Notes location')
        yield event.object_id,relative,d['sha256']
    if counts is not None:
        counts.update(bench_exports=len(seen),legacy_bench_exports=legacy)


def finalized_files(db,case_id):
    stmt=(select(m.Audit,m.Publication).join(m.Publication,m.Audit.object_id==m.Publication.id)
          .where(m.Publication.case_id==case_id,m.Audit.action=='publication_finalize'))
    for event,report in db.execute(stmt):
        d=event.detail
        require(event.object_type=='publication' and isinstance(d,dict)
                and isinstance(d.get('editions'),dict) and d['editions'],
                'Missing finalization history')
        for ident,digest in d['editions'].items():
            edition=db.get(m.Edition,ident)
            require(edition and edition.report_id==report.id and digest==edition.digest,
                    'Unrelated or altered finalization history')
            stem,manifest=describe(report,edition)
            yield PurePosixPath(stem+'.pdf'),digest
            yield PurePosixPath(stem+'.json'),sha256(manifest).hexdigest()


def managed(path):
    """Recognize only the application's current friendly naming schemes."""
    parent=path.parent.as_posix()
    if parent=='.':
        return re.fullmatch(r'(FER|DEPR)-[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}-v[0-9]+-(original|sanitized)\.(pdf|json)',path.name,re.I)
    if parent==storage.PHOTO:
        return re.fullmatch(r'Item_[\w-]+_Photo_\d{3,}_[\w-]+\.(jpg|png)',path.name,re.I)
    if parent in (storage.LEGAL,storage.REPORT,storage.OTHER):
        return re.fullmatch(r'Submission_\d{3,}_[\w-]+_\d{3,}\.pdf',path.name,re.I)
    if parent=='3_Reports':
        return re.fullmatch(r'Bench_Notes_[\w-]+_\d{8}_\d{6}_[a-f0-9]{8}-[a-f0-9]{3}\.pdf',path.name,re.I)
    return False


def check_inventory(db, case_id, paths):
    """Scan and Freeze must not silently incorporate orphan or altered files."""
    binding=db.get(m.CaseStorage,case_id)
    require(binding, 'Missing case folder binding')
    check_intake_history(db,case_id=case_id)
    expected={}
    stmt=(select(m.IntakeAttachment).join(m.EvidenceSubmission)
          .where(m.EvidenceSubmission.case_id==case_id))
    for row in db.scalars(stmt):
        expected[within(row.relative_path,binding.relative_path)]=row.sha256
    for _,relative,digest in bench_files(db,case_id):
        require(relative not in expected,'Duplicate retained file reference')
        expected[relative]=digest
    for relative,digest in finalized_files(db,case_id):
        require(relative not in expected,'Duplicate report artifact')
        expected[relative]=digest
    for entry in paths:
        path=PurePosixPath(entry['path'])
        if path in expected:
            require(expected.pop(path)==entry['sha256'],'Retained file integrity mismatch')
        else:
            require(not managed(path),'Unregistered intake, report or Bench Notes file. Preserve for review.')
    require(not expected,'Missing registered file in package inventory')


def check_retained(db,folders,observed,verified_reports):
    expected=set(verified_reports)
    count=0
    for case_id,path,digest in bench_files(db):
        require(case_id in folders and (case_id,path) not in expected,'Invalid retained Bench Notes binding')
        try:
            require(hash_file(storage.safe_path(folders[case_id],path))==digest,
                    'Retained Bench Notes hash mismatch')
        except OSError:
            raise UnsafeArtifact('Missing or unreadable retained Bench Notes') from None
        expected.add((case_id,path))
        count+=1
    for row in db.scalars(select(m.IntakeAttachment)):
        sub=db.get(m.EvidenceSubmission,row.submission_id)
        require(sub and sub.case_id in folders, 'Missing attachment parent')
        binding=db.get(m.CaseStorage,sub.case_id)
        path=within(row.relative_path,binding.relative_path)
        expected.add((sub.case_id,path))
    require(not observed-expected, 'Unregistered intake, report or Bench Notes file. Preserve for review.')
    return count


def check_storage_history(db):
    """Verify each recorded case folder against its original association.

    A case's current incident number, receipt date and assigned examiner may
    have changed since binding. Never infer a replacement path or actor from
    those fields. Disabled accounts remain valid historical actors.
    """
    actors=set(db.scalars(select(m.User.id)))
    events={}
    for event in db.scalars(select(m.Audit).filter_by(action='case_storage_associated')):
        require(event.object_type=='case' and event.object_id and event.actor_id in actors
                and isinstance(event.detail,dict) and isinstance(event.detail.get('relative_path'),str),
                'Invalid case storage association history')
        require(event.object_id not in events, 'Duplicate case storage association')
        events[event.object_id]=event.detail['relative_path']

    cases=set(db.scalars(select(m.Case.id).join(m.CaseStorage,m.Case.id==m.CaseStorage.case_id)))
    paths=set()
    for binding in db.scalars(select(m.CaseStorage)):
        raw=binding.relative_path
        require(binding.case_id in cases and isinstance(raw,str) and events.pop(binding.case_id,None)==raw,
                'Missing or inconsistent case storage association')
        require(storage.valid_binding_path(raw) and raw not in paths, 'Invalid or duplicate case storage path')
        paths.add(raw)
    require(not events,'Case storage event without a binding')
    return len(paths)
