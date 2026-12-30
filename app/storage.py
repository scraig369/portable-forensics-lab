"""Lab storage. All paths are server-generated, scoped to an explicit mount."""
import os, re, hashlib, uuid, stat
from contextlib import contextmanager
from functools import wraps
from app import report_artifacts as artifacts
from pathlib import Path, PurePosixPath
from fastapi import HTTPException
from app.models import CaseStorage, Agency, Lookup, EvidenceSubmission, IntakeAttachment, Audit, User
from sqlalchemy import select, func
PHOTO='3_Reports/Attachment_C-Case_Media_Exhibits/Device Photos'
LEGAL='2_Admin_Documents/1_Legal_Process'
REPORT='2_Admin_Documents/2_Incident_Reports'
OTHER='2_Admin_Documents'
REQUIRED=['1_Acquisitions',LEGAL,REPORT,'2_Admin_Documents/3_Glossary','2_Admin_Documents/4_Examiner_CV','3_Reports/Attachment_A-Forensic_Findings','3_Reports/Attachment_B-Supplemental_Reports',PHOTO,'4_Tool_Case_Files']
MARKER='.dfl-case-id'
def fail(message): raise HTTPException(409,message,headers={'X-DFL-Storage':'check'})
ROOT_MARKER='.dfl-storage-id'


def verify_identity(p):
    """An offline-provisioned identity guards against accidental mount swaps.

    Existing unmarked Test mounts remain supported. No automatic provisioning.
    """
    expected=os.environ.get('DFL_STORAGE_ID')
    marker=p/ROOT_MARKER
    try:
        try:
            meta=marker.lstat()
        except FileNotFoundError:
            if expected is None:return
            fail('Required evidence storage marker is missing')
        if not expected or str(uuid.UUID(expected))!=expected or uuid.UUID(expected).int==0:
            fail('Evidence storage identity is unconfigured or invalid')
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink!=1 or meta.st_size!=37:
            fail('Invalid evidence storage marker')
        if (read_exact(marker,37)!=(expected+'\n').encode('ascii')
                or artifacts.fingerprint(meta)!=artifacts.fingerprint(marker.lstat())):
            fail('Evidence storage identity mismatch')
    except (OSError,ValueError,AttributeError,artifacts.UnsafeArtifact):
        fail('Evidence storage identity could not be verified')


def root():
    p=Path(os.environ.get('DFL_EVIDENCE_ROOT','/evidence'))
    if not p.is_absolute() or not p.is_dir() or p.resolve()!=p:fail('Evidence storage unavailable or invalid; no files saved')
    verify_identity(p)
    return p

def safe_path(base,relative):
    p=Path(relative)
    if not p.parts or p.is_absolute() or '..' in p.parts or '\x00' in str(p):fail('Invalid evidence path')
    result=base/p
    try:
        if result.resolve()!=result or not result.is_relative_to(base):fail('Unsafe evidence path')
    except RuntimeError:
        fail('Unsafe evidence path')
    return result


def valid_binding_path(raw):
    """Use the original stored year and name even if the case was edited."""
    if not isinstance(raw,str):
        return False
    path=PurePosixPath(raw)
    return (len(path.parts)==2 and path.as_posix()==raw
            and re.fullmatch(r'[0-9]{4} Evidence Files',path.parts[0]) is not None
            and path.name.casefold() not in {'..','a_1_template','@eadir','thumbs.db'}
            and path.name==path.name.strip(' .')
            and not re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]',path.name))


def checked_binding(db,case_id):
    """Missing or redirected history is never authority for a new association."""
    binding=db.get(CaseStorage,case_id)
    rows=db.scalars(select(Audit).filter_by(
        action='case_storage_associated',object_id=case_id).limit(2)).all()
    if not rows and binding is None:
        return None
    if (len(rows)!=1 or not binding or binding.case_id!=case_id
            or not valid_binding_path(binding.relative_path)
            or rows[0].object_type!='case' or rows[0].object_id!=case_id
            or rows[0].action!='case_storage_associated' or not rows[0].actor_id
            or not db.get(User,rows[0].actor_id) or not isinstance(rows[0].detail,dict)
            or rows[0].detail.get('relative_path')!=binding.relative_path):
        fail('Case storage association history needs review. No new folder was assigned.')
    return binding


def slug(v):
    # Preserve safe case-number characters including spaces; replace only unsafe characters.
    s=re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', '-',str(v)).strip(' .')
    if not s or len(s.encode('utf8'))>180:fail('Folder name component is empty or too long')
    if s.split('.')[0].upper() in ('CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]):s='_'+s
    return s

def guarded(operation):
    @wraps(operation)
    def run(*args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except artifacts.UnsafeArtifact:
            fail('Storage integrity check failed. Preserve all files for review.')
        except OSError:
            raise HTTPException(503, 'Storage operation interrupted. Check history and preserve partial files for review.',
                                headers={'X-DFL-Storage':'check'}) from None
    return run


@contextmanager
def _directory(folder, *, traverse_only=False):
    """Pin each component without following links. Ancestors need traversal only."""
    if not folder.is_absolute() or '..' in folder.parts:
        fail('Invalid storage directory')
    flags=os.O_DIRECTORY | os.O_NOFOLLOW
    traverse=getattr(os,'O_PATH',os.O_RDONLY)
    parts=folder.parts
    fd=os.open(folder.anchor,flags | (traverse if folder.name else os.O_RDONLY))
    try:
        for index,part in enumerate(parts[1:],start=1):
            access=os.O_RDONLY if not traverse_only and index==len(parts)-1 else traverse
            child=os.open(part,flags | access,dir_fd=fd)
            os.close(fd)
            fd=child
        yield fd
        _same_directory(fd,folder)
    finally:
        os.close(fd)


def _same_directory(fd,folder):
    try:
        if folder.resolve()==folder and os.path.samestat(os.fstat(fd),folder.lstat()):
            return
    except RuntimeError:
        pass
    fail('Storage directory changed. Preserve all files for review.')


def sync_directory(fd):
    os.fsync(fd)


def _entry(parent,name):
    return os.stat(name,dir_fd=parent,follow_symlinks=False)


def read_exact(path, size):
    """Reject links, pipes, changed identity and unexpected lengths before use."""
    with _directory(path.parent,traverse_only=True) as parent:
        before=_entry(parent,path.name)
        artifacts.require_regular(before)
        if before.st_size!=size:
            fail('Missing file or size mismatch')
        fd=os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,dir_fd=parent)
        with os.fdopen(fd,'rb') as stream:
            if artifacts.fingerprint(os.fstat(fd))!=artifacts.fingerprint(before):
                fail('File identity changed')
            data=stream.read(size+1)
            if len(data)!=size or any(artifacts.fingerprint(info)!=artifacts.fingerprint(before)
                                      for info in (os.fstat(fd),_entry(parent,path.name))):
                fail('Stored file changed during read')
    return data


def owned(folder,case_id):
    expected=case_id.encode('utf-8')
    try:
        return (stat.S_ISDIR(folder.lstat().st_mode)
                and read_exact(folder/MARKER,len(expected))==expected)
    except (FileNotFoundError,NotADirectoryError,artifacts.UnsafeArtifact,HTTPException):
        return False


def write_chunk(stream, data):
    if stream.write(data)!=len(data):
        raise OSError('Short write')


def _exclusive(parent,name):
    flags=os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    return os.fdopen(os.open(name,flags,0o640,dir_fd=parent),'wb')


def publish_new(directory, candidates, data, kind):
    """Publish only verified bytes inside the directory opened for staging.

    A concurrent creator wins its own name. Never reuse an existing file,
    even for identical bytes. Discard only our second name after success.
    """
    temp='.'+kind+'-'+uuid.uuid4().hex+'.partial'
    if not artifacts.staging(temp):
        fail('Unknown staging type')
    expected=hashlib.sha256(data).hexdigest()
    with _directory(directory) as parent:
        with _exclusive(parent,temp) as stream:
            info=os.fstat(stream.fileno())
            write_chunk(stream,data)
            stream.flush()
            os.fsync(stream.fileno())
        if (artifacts.hash_file(temp,parent=parent)!=expected
                or not os.path.samestat(info,_entry(parent,temp))):
            fail('Write verification failed. Preserve staging file for review.')
        for name in candidates:
            if Path(name).name!=name or name in ('','.','..'):
                fail('Unsafe destination filename')
            _same_directory(parent,directory)
            try:
                os.link(temp,name,src_dir_fd=parent,dst_dir_fd=parent,follow_symlinks=False)
            except FileExistsError:
                continue
            sync_directory(parent)
            _same_directory(parent,directory)
            for filename in (name,temp):
                linked=_entry(parent,filename)
                if not os.path.samestat(info,linked) or linked.st_nlink!=2:
                    fail('File changed during publication')
            os.unlink(temp,dir_fd=parent)
            sync_directory(parent)
            if (not os.path.samestat(info,_entry(parent,name))
                    or artifacts.hash_file(name,parent=parent)!=expected):
                fail('Final file verification failed. Preserve for review.')
            return directory/name
    fail('Destination already exists. Preserve existing and staged files for review.')


def _copy_file(src,dst,name,meta):
    fd=os.open(name,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,dir_fd=src)
    digest=hashlib.sha256()
    with os.fdopen(fd,'rb') as reader, _exclusive(dst,name) as writer:
        if artifacts.fingerprint(meta)!=artifacts.fingerprint(os.fstat(fd)):
            fail('Template changed before copy')
        while chunk:=reader.read(1024*1024):
            digest.update(chunk)
            write_chunk(writer,chunk)
        writer.flush()
        os.fsync(writer.fileno())
    if artifacts.fingerprint(_entry(src,name))!=artifacts.fingerprint(meta):
        fail('Template file changed during copy')
    return digest.hexdigest()


@contextmanager
def _child_directory(parent,name,observed):
    if not stat.S_ISDIR(observed.st_mode):
        fail('Incomplete case folder. Preserve the folder for review.')
    fd=os.open(name,os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,dir_fd=parent)
    try:
        if not os.path.samestat(observed,os.fstat(fd)):
            fail('Directory changed during case setup')
        yield fd
        if not os.path.samestat(observed,_entry(parent,name)):
            fail('Directory changed during case setup')
    finally:
        os.close(fd)


def _template_pair(src,dst,*,copy,marked,record=None,relative=Path()):
    """Compare the entire unbound tree. Never traverse an unexpected subtree."""
    source_before=artifacts.fingerprint(os.fstat(src))
    dest_before=artifacts.fingerprint(os.fstat(dst))
    names=set(os.listdir(src))-{'@eaDir','Thumbs.db'}
    expected=names | ({MARKER} if marked else set())
    if set(os.listdir(dst))!=(set() if copy else expected):
        fail('Unexpected or missing case folder entries. Preserve the folder for review.')
    for name in sorted(names):
        if name.casefold() in (MARKER,ROOT_MARKER) or artifacts.staging(name):
            fail('Unexpected template marker or staging file')
        meta=_entry(src,name)
        if stat.S_ISDIR(meta.st_mode):
            if copy:
                os.mkdir(name,0o750,dir_fd=dst)
                if record:
                    record(relative/name,_entry(dst,name),None)
            with (_child_directory(src,name,meta) as source,
                  _child_directory(dst,name,_entry(dst,name)) as target):
                _template_pair(source,target,copy=copy,marked=False,record=record,relative=relative/name)
            continue
        artifacts.require_regular(meta)
        digest=(_copy_file(src,dst,name,meta) if copy
                else artifacts.hash_file(name,parent=src,observed=meta))
        target=_entry(dst,name)
        if (target.st_size!=meta.st_size
                or artifacts.hash_file(name,parent=dst,observed=target)!=digest):
            fail('Case template content mismatch. Preserve the folder for review.')
        if copy and record:
            record(relative/name,target,digest)
    if (source_before!=artifacts.fingerprint(os.fstat(src)) or set(os.listdir(dst))!=expected
            or (not copy and dest_before!=artifacts.fingerprint(os.fstat(dst)))):
        fail('Directory changed during case setup')
    if copy:
        sync_directory(dst)


def verify_template(t):
    from app.retained import managed
    if not t.is_dir() or t.is_symlink():fail('Annual case template is missing')
    def unreadable(_):
        fail('Unreadable template directory')
    for base,dirs,files in os.walk(t,onerror=unreadable):
        for name in dirs+files:
            path=Path(base)/name
            if name.casefold() in {MARKER,ROOT_MARKER} or artifacts.staging(name):
                fail('Unexpected ownership marker in template')
            if path.is_symlink() or not (path.is_dir() or path.is_file() and path.stat().st_nlink==1):
                fail('Unsafe template entry')
            if managed(path.relative_to(t)):
                fail('A case-specific filename was found in the template. Review the template before copying.')
    for d in REQUIRED:
        if not safe_path(t,d).is_dir():fail('Case template is missing required directories')

@contextmanager
def _empty_on_failure(parent,folder,created):
    """Leave no blank case after a first-write failure. Preserve every nonempty directory."""
    identity=_entry(parent,folder.name)
    try:
        yield identity
    except Exception:
        if created:
            try:
                _same_directory(parent,folder.parent)
                if os.path.samestat(identity,_entry(parent,folder.name)):
                    os.rmdir(folder.name,dir_fd=parent)  # Only an empty directory can succeed.
                    sync_directory(parent)
            except OSError:
                pass
        raise


def _prepare_folder(annual,template,folder,case_id,*,record=None):
    """Only a complete, otherwise untouched copy may recover a failed binding."""
    with _directory(annual) as parent:
        try:
            os.mkdir(folder.name,0o750,dir_fd=parent)
        except FileExistsError:
            if record or not owned(folder,case_id):
                fail('Case folder already exists. Administrator review required.')
            created=False
        else:
            created=True
            if record:
                record(Path(),_entry(parent,folder.name),None)
        _same_directory(parent,annual)
        with (_empty_on_failure(parent,folder,created and record is None) as identity,
              _child_directory(parent,folder.name,identity) as current,
              _directory(template) as source):
            if created:
                _template_pair(source,current,copy=True,marked=False,record=record)
                sync_directory(parent)
                _same_directory(current,folder)
                publish_new(folder,[MARKER],case_id.encode('utf-8'),'ownership')
                if record:
                    record(Path(MARKER),_entry(current,MARKER),hashlib.sha256(case_id.encode()).hexdigest())
            # Missing records after a first upload may leave a valid marker
            # alongside an unregistered file. Do not reclaim that folder.
            _template_pair(source,current,copy=False,marked=True)
            for d in REQUIRED:
                if not safe_path(folder,d).is_dir():
                    fail('Incomplete case folder. Administrator review required.')
            sync_directory(current)
            sync_directory(parent)
            if not owned(folder,case_id):
                fail('Ownership verification failed after case folder preparation')


@guarded
def case_folder(db,c,u):
    from app.main import LAB,utc,EASTERN,audit
    r=root();binding=checked_binding(db,c.id)
    if binding:
        folder=safe_path(r,binding.relative_path)
        if not owned(folder,c.id):fail('Case storage missing or ownership marker mismatch')
        return folder
    if c.nas_folder:fail('Existing manual folder reference requires administrator association. No automatic merge.')
    a=db.get(Agency,c.agency_id);typ=db.get(Lookup,c.case_type_id)
    prefix=LAB.get('folder_prefixes',{}).get(a.name) or a.abbreviation or re.sub(r'[^A-Za-z0-9]','',a.name)
    suffix=LAB.get('folder_suffixes',{}).get(typ.label) or re.sub(r'[^A-Za-z0-9]','',typ.label)
    year=utc(c.received).astimezone(EASTERN).year
    from app.year import prepare_year
    template=prepare_year(r, year)
    annual=template.parent
    name='_'.join(slug(v) for v in (prefix,c.incident_number,suffix))
    if len(name.encode('utf8'))>143:fail('Case folder name exceeds 143 bytes on encrypted storage. Review the incident number and agency abbreviation.')
    folder=safe_path(annual,name)
    rel=folder.relative_to(r).as_posix()
    if not valid_binding_path(rel):
        fail('Invalid generated case folder name')
    _prepare_folder(annual,template,folder,c.id)
    if root()!=r or not owned(folder,c.id):
        fail('Storage identity changed during case folder preparation')
    db.add(CaseStorage(case_id=c.id,relative_path=rel))
    audit(db,u,'case_storage_associated','case',c.id,{'relative_path':rel})
    db.flush()
    return folder


@guarded
def put(db,c,u,item,description,media,data,submission=None):
    # Caller holds the case lock. Filesystem allocation remains exclusive even if an
    # external process creates a conflicting name. Existing originals are never renamed.
    folder=case_folder(db,c,u)
    category=PHOTO if item else REPORT if description=='Incident Report' else LEGAL if description in ('Search Warrant','Consent','Other Legal Authority') else OTHER
    dest=safe_path(folder,category)
    if not dest.is_dir():fail('Required evidence destination missing')
    ident=str(uuid.uuid4());ext={'image/jpeg':'jpg','image/png':'png','application/pdf':'pdf'}[media]
    def friendly(v):return re.sub(r'[^A-Za-z0-9_-]+','_',str(v)).strip('_')[:60] or 'Record'
    desc=friendly(description)
    if item:
        prefix='Item_'+friendly(item.item_number)+'_Photo_'
        floor=db.scalar(select(func.count()).select_from(IntakeAttachment).where(IntakeAttachment.item_id==item.id)) or 0
    else:
        if not submission:fail('Submission association required')
        ordered=db.scalars(select(EvidenceSubmission.id).where(EvidenceSubmission.case_id==c.id).order_by(EvidenceSubmission.created,EvidenceSubmission.id)).all()
        prefix=f'Submission_{ordered.index(submission.id)+1:03d}_{desc}_'
        floor=db.scalar(select(func.count()).select_from(IntakeAttachment).where(IntakeAttachment.submission_id==submission.id,IntakeAttachment.kind=='document',IntakeAttachment.description==description)) or 0
    # A publish can succeed just before a transaction fails. Do not assign a
    # second friendly name on a retry if the first file lacks a receipt.
    from app.retained import managed
    recorded=set(db.scalars(select(IntakeAttachment.relative_path).join(EvidenceSubmission)
                            .where(EvidenceSubmission.case_id==c.id)))
    base=folder.parent.parent
    pattern=re.compile(r'^'+re.escape(prefix)+r'(\d+)(?:_|\.)',re.IGNORECASE)
    maximum=floor
    with _directory(dest) as parent:
        for name in os.listdir(parent):
            if artifacts.staging(name) or (managed(Path(category)/name)
                    and (dest/name).relative_to(base).as_posix() not in recorded):
                fail('Unconfirmed attachment found. Preserve the file and review its receipt before retrying.')
            if m:=pattern.match(name):
                maximum=max(maximum,int(m.group(1)))
    names=(f'{prefix}{seq:03d}'+(f'_{desc}' if item else '')+'.'+ext
           for seq in range(maximum+1,maximum+1001))
    path=publish_new(dest,names,data,'intake')
    r=root()
    if not owned(folder,c.id) or not path.is_relative_to(r):
        fail('Storage identity changed while accepting attachment')
    return ident,path.relative_to(r).as_posix()


@guarded
def read(db,c,a):
    binding=checked_binding(db,c.id)
    if not binding:fail('Case storage association missing')
    r=root();folder=safe_path(r,binding.relative_path);p=safe_path(r,a.relative_path)
    submission=db.get(EvidenceSubmission,a.submission_id)
    if (not submission or submission.case_id!=c.id or p==folder or not p.is_relative_to(folder)
            or not owned(folder,c.id)):
        fail('Attachment outside associated case folder')
    try:
        if type(a.size) is not int or not 0<a.size<=20*1024*1024:fail('Invalid attachment size')
        data=read_exact(p,a.size)
    except OSError:fail('Attachment unavailable')
    if root()!=r or not owned(folder,c.id) or hashlib.sha256(data).hexdigest()!=a.sha256:
        fail('Attachment integrity check failed')
    return data
