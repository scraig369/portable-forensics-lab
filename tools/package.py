"""Build a clean, repeatable source ZIP from a reviewed, committed Git tree."""
from argparse import ArgumentParser
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import subprocess
from tarfile import open as tar_open
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.1.0-beta.3"
TITLE = "Portable-Forensics-Lab-" + VERSION
ROOT_FILES = {
    "LICENSE", "THIRD_PARTY_NOTICES.md", "CONTRIBUTING.md",
    ".github/ISSUE_TEMPLATE/bug.md", ".github/ISSUE_TEMPLATE/feature.md",
    ".dockerignore", ".gitignore", ".gitattributes", "Dockerfile", "Start-Lab.cmd",
    "compose.yaml", "example.env", "labhost.py", "requirements.txt", "runtime.lock",
    "run-linux.sh", "README.md", "BETA.md", "DISTRIBUTION.md", "INSTALL.md",
    "private/README.txt", "tools/package.py", "tests/host.py", "tests/smoke.py",
    "tests/photo_retry.cjs", "MANUAL.md"
}
FONTS = {"app/report_templates/fallback/LiberationSans-" + face + ".ttf"
         for face in ("Regular", "Bold", "Italic", "BoldItalic")}
NOTICE = "app/report_templates/fallback/LICENSE.txt"
SCREENSHOTS = {"docs/cases.png", "docs/dashboard.png"}
APP = re.compile(r"app/(?:[a-z_0-9]+\.py|templates/[a-z_0-9-]+\.html|static/[a-z_0-9-]+\.(?:css|js))")
PRIVATE = re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----|"
                     rb"(?i:\b(?:password|client_secret|access_token)\s*=\s*['" + b'"' + rb"][A-Za-z0-9+/=-]{10,})")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def check(path, data):
    if path in SCREENSHOTS:
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise SystemExit("Unexpected screenshot format")
        return
    if path in FONTS:
        if not data.startswith(b"\x00\x01\x00\x00"):
            raise SystemExit("Unexpected font format")
        return
    if path not in ROOT_FILES and path != NOTICE and not APP.fullmatch(path):
        raise SystemExit("Unexpected release path " + path)
    text = data.decode("utf-8")
    if "\x00" in text or PRIVATE.search(data):
        raise SystemExit("Review potential sensitive data in " + path)
    if path.endswith(".py"):
        compile(text, path, "exec")


def add_wheels(files, directory):
    pins = {}
    for line in files["runtime.lock"].decode().splitlines():
        package, digest = line.split(" --hash=sha256:")
        name, version = package.split("==")
        pins[digest] = name.replace("-", "_") + "-" + version + "-"
    for wheel in sorted(directory.glob("*.whl")):
        data = wheel.read_bytes()
        prefix = pins.pop(sha256(data).hexdigest(), None)
        if not prefix or not wheel.name.startswith(prefix) or not re.fullmatch(r"[a-zA-Z0-9_.-]+", wheel.name):
            raise SystemExit("Unexpected or duplicate wheel " + wheel.name)
        files["wheels/" + wheel.name] = data
    if pins:
        raise SystemExit("Missing locked wheels for " + ", ".join(pins.values()))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=ROOT.parent / "outputs")
    parser.add_argument("--wheels", type=Path, help="Include a complete set of wheels matching runtime.lock")
    args = parser.parse_args()
    if git("status", "--porcelain", "--untracked-files=normal").strip():
        raise SystemExit("Review and commit all changes before packaging.")
    out = args.output.resolve()
    if out.resolve().is_relative_to(ROOT):
        raise SystemExit("Choose a directory outside the source tree.")
    out.mkdir(exist_ok=True, parents=True)
    stamp = datetime.fromtimestamp(int(git("log", "-1", "--format=%ct")), timezone.utc).timetuple()[:6]
    files = {}
    with tar_open(fileobj=BytesIO(git("archive", "--format=tar", "HEAD"))) as tree:
        for member in tree:
            if member.isdir():
                continue
            if not member.isfile() or member.name in files:
                raise SystemExit("Non-file or duplicate entry")
            data = tree.extractfile(member).read()
            if member.name.endswith(".cmd"):
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            check(member.name, data)
            files[member.name] = data
    required = ROOT_FILES | FONTS | SCREENSHOTS | {NOTICE, "app/main.py", "app/site_config.py", "app/templates/base.html"}
    if required - files.keys():
        raise SystemExit("Missing file(s) " + repr(sorted(required - files.keys())))
    if args.wheels:
        add_wheels(files, args.wheels)
    manifest = "".join(sha256(data).hexdigest()+"  "+name+"\n" for name,data in sorted(files.items()))
    files["SHA256SUMS.txt"] = manifest.encode()
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED, compresslevel=9) as package:
        for name,data in sorted(files.items()):
            entry = ZipInfo(TITLE+"/"+name, stamp)
            entry.create_system = 3
            entry.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
            package.writestr(entry, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    payload = stream.getvalue()
    with ZipFile(BytesIO(payload)) as verify:
        if verify.testzip() or any(verify.read(TITLE+"/"+n)!=d for n,d in files.items()):
            raise SystemExit("Release did not verify.")
    target = out / (TITLE + ("-bundled.zip" if args.wheels else ".zip"))
    digest = sha256(payload).hexdigest()
    for path,data in [(target,payload),(target.with_suffix(".zip.sha256"),(digest+"  "+target.name+"\n").encode())]:
        if path.exists():
            if path.read_bytes()!=data:
                raise SystemExit("Existing release differs. Choose a new version or output directory.")
        else:
            with path.open("xb") as f:
                f.write(data)
    print(target, digest, len(files), "verified entries")


if __name__=="__main__":
    main()
