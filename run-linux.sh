#!/bin/sh
# Native Linux or WSL. Local state stays on the Linux filesystem.
set -eu
umask 077
cd "$(dirname "$0")"
export PFL_MODE="${1:-solo}"
action="${2:-serve}"
case "$PFL_MODE" in solo|nas|shared) ;; *) echo 'Use solo, nas or shared.' >&2; exit 2;; esac
case "$action" in setup|check|serve|settings) ;; *) echo 'Use setup, check, serve or settings.' >&2; exit 2;; esac
home="$HOME/.local/share/portable-forensics-beta"
export PFL_PRIVATE="$PWD/private" PFL_STATE="$home/state" PFL_CONTAINER=0
if [ "$PFL_MODE" = solo ]; then
    export PFL_FILES="$home/files"
    if [ "$action" = setup ]; then mkdir -p "$PFL_FILES"; fi
else
    export PFL_FILES="${PFL_NAS_PATH:?Set PFL_NAS_PATH to the dedicated mounted directory}"
fi
if [ "$action" = setup ]; then
    mkdir -p "$PFL_STATE"
    if [ ! -x "$home/env/bin/python" ]; then
        python3 -c 'import sys; assert (3,12) <= sys.version_info[:2] <= (3,13), "Use Python 3.12 or 3.13"'
        python3 -m venv "$home/env"
    fi
    if ! "$home/env/bin/python" -I -B -c '
import importlib.metadata as metadata
from pathlib import Path
packages = (line.split("==") for line in Path("requirements.txt").read_text().splitlines())
try:
    raise SystemExit(int(not all(metadata.version(name) == version for name, version in packages)))
except metadata.PackageNotFoundError:
    raise SystemExit(1)
'; then
        if [ -d wheels ] && "$home/env/bin/python" -I -c '
import platform, sys
sys.exit(0 if sys.version_info[:2] == (3, 13) and platform.machine() == "x86_64" else 1)
'; then
            "$home/env/bin/python" -m pip install --no-index --find-links=wheels --only-binary=:all: --require-hashes -r runtime.lock
        else
            "$home/env/bin/python" -m pip install --only-binary=:all: -r requirements.txt
        fi
        "$home/env/bin/python" -m pip check
    fi
fi
exec "$home/env/bin/python" -I -B -u labhost.py "$action"
