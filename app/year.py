"""Prepare and exercise annual evidence trees on this installation's marked mount."""
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
from threading import Lock
from uuid import uuid4

from app import storage as store

_lock = Lock()
_TEMPLATE = "a_1_template"
_PENDING = ".pfl-year-incomplete"


def _annual(root, year):
    if type(year) is not int or not 1900 <= year <= 9999:
        store.fail("Choose an evidence year from 1900 to 9999.")
    return store.safe_path(root, f"{year} Evidence Files")


@store.guarded
def available_years():
    """List annual directories only. Viewing the settings page never creates files."""
    root = store.root()
    with store._directory(root) as base:
        years = [int(name[:4]) for name in os.listdir(base)
                 if re.fullmatch(r"[0-9]{4} Evidence Files", name)
                 and int(name[:4]) >= 1900 and stat.S_ISDIR(store._entry(base, name).st_mode)]
    store.verify_identity(root)
    return sorted(years)


def _check_complete(parent):
    if _PENDING in os.listdir(parent):
        store.fail("This year's template setup was interrupted. Preserve its contents for review.")


def _standard_layout(parent, required=None):
    # Create each level once, without following links or adopting existing entries.
    levels = {}
    for path in required or [Path(name) for name in store.REQUIRED]:
        levels.setdefault(path.parts[0], [])
        if len(path.parts) > 1:
            levels[path.parts[0]].append(Path(*path.parts[1:]))
    for name, children in levels.items():
        os.mkdir(name, 0o750, dir_fd=parent)
        with store._child_directory(parent, name, store._entry(parent, name)) as directory:
            if children:
                _standard_layout(directory, children)
            store.sync_directory(directory)


def _initialize(annual, parent, template, source):
    # A failed copy must never be mistaken for a usable template after a restart.
    if os.listdir(parent):
        store.fail("Creating a template needs a new or empty year. Existing contents were preserved.")
    with store._exclusive(parent, _PENDING) as flag:
        identity = os.fstat(flag.fileno())
        os.fsync(flag.fileno())
    store.sync_directory(parent)
    os.mkdir(_TEMPLATE, 0o750, dir_fd=parent)
    with store._child_directory(parent, _TEMPLATE, store._entry(parent, _TEMPLATE)) as target:
        if source is None:
            _standard_layout(target)
        else:
            with store._directory(source) as original:
                store._template_pair(original, target, copy=True, marked=False)
                store._template_pair(original, target, copy=False, marked=False)
        store.sync_directory(target)
        store.verify_template(template)
        store._same_directory(target, template)
    store._same_directory(parent, annual)
    if store.artifacts.fingerprint(identity) != store.artifacts.fingerprint(store._entry(parent, _PENDING)):
        store.fail("Year setup marker changed. Preserve the folder for review.")
    os.unlink(_PENDING, dir_fd=parent)
    store.sync_directory(parent)


def _probe(annual, template):
    """Exercise the actual case copy, recovery and intake paths under the service identity."""
    check = annual / (".pfl-check-" + uuid4().hex)
    identifier = str(uuid4())
    created = []

    def remember(relative, info, digest):
        created.append((check / relative, info, digest))

    try:
        store._prepare_folder(annual, template, check, identifier, record=remember)
        store._prepare_folder(annual, template, check, identifier)
        for location in (store.PHOTO, store.LEGAL, store.REPORT, store.OTHER):
            data = os.urandom(64)
            file = store.publish_new(store.safe_path(check, location),
                                     [".pfl-write-" + uuid4().hex], data, "intake")
            remember(file.relative_to(check), file.lstat(), sha256(data).hexdigest())
            if store.read_exact(file, len(data)) != data:
                store.fail("Annual folder readback failed.")
    finally:
        # Never recursively remove a tree. Stop on an unexpected, changed or replaced entry.
        for path, info, digest in reversed(created):
            with store._directory(path.parent) as parent:
                current = store._entry(parent, path.name)
                if not os.path.samestat(current, info):
                    store.fail("Storage check changed. Preserve the check folder for review.")
                if digest is None:
                    os.rmdir(path.name, dir_fd=parent)
                else:
                    if (store.artifacts.fingerprint(current) != store.artifacts.fingerprint(info)
                            or store.artifacts.hash_file(path.name, parent=parent, observed=current) != digest):
                        store.fail("Storage check file changed. Preserve it for review.")
                    os.unlink(path.name, dir_fd=parent)
                store.sync_directory(parent)


@store.guarded
def prepare_year(root, year, *, copy_from=None):
    """Only a new or completely empty year may receive a template. Never merge cases."""
    with _lock:
        if root != store.root():
            store.fail("Select this installation's evidence storage.")
        annual = _annual(root, year)
        template = store.safe_path(annual, _TEMPLATE)
        source = None
        if copy_from is not None:
            if copy_from == year:
                store.fail("Select a different source year.")
            previous = _annual(root, copy_from)
            source = store.safe_path(previous, _TEMPLATE)
            with store._directory(previous) as directory:
                _check_complete(directory)
                store.verify_template(source)
        with store._directory(root) as base:
            try:
                os.mkdir(annual.name, 0o750, dir_fd=base)
            except FileExistsError:
                pass
            else:
                store.sync_directory(base)
            with store._child_directory(base, annual.name, store._entry(base, annual.name)) as parent:
                _check_complete(parent)
                if source is not None or _TEMPLATE not in os.listdir(parent):
                    _initialize(annual, parent, template, source)
                store.verify_template(template)
                _probe(annual, template)
                store.verify_template(template)
        store.verify_identity(root)
        return template
