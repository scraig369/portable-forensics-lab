"""A selected finding binds one note revision, one text range and ordered source images."""
from hashlib import sha256
import json

from sqlalchemy import select

from app.models import Audit, BenchNote, Edition, Illustration, Publication

ISSUE='Selected content could not be verified. Review the original note and the report.'


def require(condition):
    if not condition:
        raise RuntimeError(ISSUE)


def digest(data):
    return sha256(json.dumps(data,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode('ascii')).hexdigest()


def normalized(text):
    # Match a browser textarea's value. No trimming or Unicode normalization.
    return text.replace('\r\n','\n').replace('\r','\n')


def source_token(note,version,images):
    return digest(['note-source-v1',note.id,note.author_id,note.case_id,note.evidence_id,
                   version.number,version.text,[[p.id,p.position,p.filename,p.media_type,p.sha256] for p in images]])


def selected(db,report,nid,revision,choice,*,latest):
    """Derive the excerpt from the server's original, never a client text field."""
    from app.bench_notes import _note_state,_note_details
    require(report.kind=='FER' and type(revision) is int and revision>0
            and isinstance(nid,str) and isinstance(choice,dict)
            and choice.keys()=={'start','end','images','source'})
    note=db.get(BenchNote,nid)
    require(note and note.case_id==report.case_id and note.evidence_id in report.scope)
    versions,images=_note_details(db,note)
    _note_state(db,note,versions,images)
    require(revision<=len(versions) and (not latest or revision==versions[0].number))
    version=versions[-revision]
    require(version.number==revision and choice['source']==source_token(note,version,images))
    text=normalized(version.text)
    start,end,ids=choice['start'],choice['end'],choice['images']
    require(type(start) is int and type(end) is int and 0<=start<=end<=len(text)
            and isinstance(ids,list) and len(ids)<=6 and all(isinstance(x,str) for x in ids))
    chosen=[p for p in images if p.id in ids]
    require([p.id for p in chosen]==ids)
    excerpt=text[start:end]
    require(excerpt.strip() or (start==end==0 and chosen))
    for image in chosen:
        require(image.content and sha256(image.content).hexdigest()==image.sha256)
    return note,excerpt,chosen


def binding(report,block):
    return digest(['fer-selection-v1',report.id,block['id'],block['eid'],block['note'],
                   block['revision'],block['selection'],block['text'],
                   [[p['id'],p['sha256']] for p in block['images']]])


def validate_snapshot(db,report,snapshot):
    """Saved older excerpts may survive a correction, never a silent substitution."""
    count=0
    try:
        for block in snapshot.get('blocks',[]):
            if 'selection' not in block and 'selection_digest' not in block:
                continue
            require(block['kind']=='note' and block['selection_digest']==binding(report,block))
            note,text,originals=selected(db,report,block['note'],block['revision'],block['selection'],latest=False)
            require(block['eid']==note.evidence_id and text==block['text']
                    and len(originals)==len(block['images']))
            for src,pic in zip(originals,block['images'],strict=True):
                im=db.get(Illustration,pic['id'])
                require(im and im.report_id==report.id and im.evidence_id==note.evidence_id
                        and src.sha256==pic['sha256']==im.digest and src.content==im.content)
            count+=1
    except (TypeError,ValueError,AttributeError,IndexError,KeyError):
        raise RuntimeError(ISSUE) from None
    return count


def saved_sources(db,report,snapshot,revision,events=None):
    """A save records the *previous* draft revision. A later edit may remove a selection."""
    expected=[dict(note=b['note'],revision=b['revision'],selection_digest=b['selection_digest'])
              for b in snapshot.get('blocks',[]) if 'selection_digest' in b]
    if events is None:
        events=db.scalars(select(Audit).filter_by(object_id=report.id,action='publication_save'))
    candidates={}
    had_selection=False
    for row in events:
        detail=row.detail
        if not isinstance(detail,dict):
            continue
        previous=detail.get('revision')
        values=detail.get('sources',[])
        if not isinstance(values,list):
            continue
        actual=[v for v in values if isinstance(v,dict) and 'selection_digest' in v]
        if actual:
            require(type(previous) is int and 0<previous<report.revision
                    and row.object_type=='publication' and row.actor_id==report.author_id)
            had_selection=True
        if type(previous) is int and previous<revision:
            candidates.setdefault(previous,[]).append(actual)
    if expected or had_selection:
        if not candidates:
            require(not expected)
            return
        latest=candidates[max(candidates)]
        require(len(latest)==1 and latest[0]==expected)
        require(all(type(d['revision']) is int for d in latest[0]))


def verify_stored(db,report,events=None):
    count=validate_snapshot(db,report,report.data)
    saved_sources(db,report,report.data,report.revision,events)
    return count


def validate_selections(db,report_id=None):
    totals={'drafts':0,'editions':0}
    drafts=select(Publication)
    editions=select(Edition)
    saves=select(Audit).filter_by(action='publication_save')
    if report_id is not None:
        saves=saves.where(Audit.object_id==report_id)
        drafts=drafts.where(Publication.id==report_id)
        editions=editions.where(Edition.report_id==report_id)
    # One scan of the save journal per recovery. Keep only revision metadata
    # for selected reports, without retaining other notes or picture content.
    from collections import defaultdict
    from types import SimpleNamespace
    events=defaultdict(list)
    selected_reports=set()
    for event in db.scalars(saves.execution_options(yield_per=128)):
        if not isinstance(event.detail,dict):
            continue
        items=event.detail.get('sources')
        if not isinstance(items,list):
            continue
        sources=[d for d in items if isinstance(d,dict) and 'selection_digest' in d]
        if sources:
            selected_reports.add(event.object_id)
        reduced=dict(revision=event.detail.get('revision'),sources=sources)
        events[event.object_id].append(SimpleNamespace(detail=reduced,object_type=event.object_type,
                                                      actor_id=event.actor_id))
    for rid in events.keys()-selected_reports:
        del events[rid]
    for report in db.scalars(drafts.execution_options(yield_per=16)):
        selected_reports.discard(report.id)
        totals['drafts']+=verify_stored(db,report,events.get(report.id,()))
    require(not selected_reports)
    for edition in db.scalars(editions.execution_options(yield_per=16)):
        report=db.get(Publication,edition.report_id)
        require(report)
        totals['editions']+=validate_snapshot(db,report,edition.snapshot)
        saved_sources(db,report,edition.snapshot,edition.revision,events.get(report.id,()))
    return totals
