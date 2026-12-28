"""Stable on-disk names and manifest bytes for finalized publication editions."""
import hashlib
import os
from pathlib import Path
import re
import stat
import json


def freeze_artifacts(report, versions, author_role=None):
    """Return the audit records for one frozen edition group.

    Pre-binding records contain only artifact hashes and the variant label.
    New records bind the exact JSON source, including the evidence order,
    to its report and the author's role at the time of freezing. No source
    text, paths or image bytes are copied into the audit log.
    """
    artifacts = {}
    for edition in versions:
        item = dict(variant=edition.variant, pdf=edition.digest, word=edition.word_digest)
        if author_role is not None:
            source = dict(version=1, report=report.id, case=report.case_id, kind=report.kind,
                          title=report.title, author=report.author_id, author_role=author_role,
                          scope=report.scope, revision=edition.revision, snapshot=edition.snapshot)
            try:
                data = json.dumps(source, sort_keys=True, separators=(',', ':'),
                                  ensure_ascii=True, allow_nan=False)
            except (TypeError, ValueError, RecursionError):
                raise UnsafeArtifact('Invalid frozen report source') from None
            item['source_sha256'] = hashlib.sha256(data.encode('ascii')).hexdigest()
        artifacts[edition.id] = item
    return artifacts


def describe(report,edition):
    stem=f'{report.kind}-{report.id}-v{edition.revision}-{edition.variant}'
    manifest=dict(edition=edition.id,pdf=edition.digest,word=edition.word_digest,
                  files=edition.snapshot.get('files',[]) if edition.variant=='original' else [])
    return stem,json.dumps(manifest,sort_keys=True,indent=2).encode()


class UnsafeArtifact(RuntimeError):
    """Only fixed diagnostics, never include paths or report content."""


def fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def require_regular(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise UnsafeArtifact('Expected a regular package file with no other links')


def hash_file(name, *, parent=None, observed=None):
    """Check the opened file and its name against the same observed entry."""
    before = observed or os.stat(name, dir_fd=parent, follow_symlinks=False)
    require_regular(before)
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, 'rb') as stream:
        if fingerprint(os.fstat(fd)) != fingerprint(before):
            raise UnsafeArtifact('Package file changed before read')
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        after = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if any(fingerprint(info) != fingerprint(before) for info in (os.fstat(fd), after)):
            raise UnsafeArtifact('Package file changed during read')
    return digest


def staging(name):
    return re.fullmatch(r'\.(?:report|intake|ownership|bench)-[0-9a-f]{32}\.partial',name) is not None


def scan(folder, *, inventory=False, observe=None):
    """Inspect a stationary case tree. Never suppress enumeration failures.

    Only inventory mode reads package content. Preserve Path ordering from
    earlier frozen inventories, including the ordering of sibling directories.
    """
    files = []
    def visit(name, parent, relative, observed):
        fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent)
        try:
            if fingerprint(os.fstat(fd)) != fingerprint(observed):
                raise UnsafeArtifact('Package directory changed before scan')
            # A directory mutation can share the same filesystem clock tick.
            # Snapshot before callbacks or hashing. Recheck via the same descriptor.
            def listing():
                with os.scandir(fd) as entries:
                    return {entry.name: entry.inode() for entry in entries}
            initial = listing()
            for child in initial:
                if staging(child):
                    raise UnsafeArtifact('Interrupted staging entry found. Preserve for review.')
                if child.startswith('.') or child in ('@eaDir', 'Thumbs.db'):
                    continue
                info = os.stat(child, dir_fd=fd, follow_symlinks=False)
                path = relative / child
                if stat.S_ISDIR(info.st_mode):
                    visit(child, fd, path, info)
                else:
                    require_regular(info)
                    if observe is not None:
                        observe(path)
                    if inventory:
                        digest = hash_file(child, parent=fd, observed=info)
                        files.append(dict(path=path.as_posix(), size=info.st_size,
                                          sha256=digest, audience='Lab only'))
            if listing() != initial:
                raise UnsafeArtifact('Package directory changed during scan')
            after = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if any(fingerprint(info) != fingerprint(observed) for info in (after, os.fstat(fd))):
                raise UnsafeArtifact('Package directory changed during scan')
        finally:
            os.close(fd)

    visit(folder, None, Path(), folder.lstat())
    return sorted(files, key=lambda item: Path(item['path']))
