"""One Linux host owns the database. All workstations use the same browser app."""
import argparse
import asyncio
import fcntl
import getpass
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import sys
from datetime import datetime, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
PORT = 8843
MODES = ("solo", "nas", "shared")
STATE = Path(os.getenv("PFL_STATE", "/state"))
FILES = Path(os.getenv("PFL_FILES", "/evidence"))
PRIVATE = Path(os.getenv("PFL_PRIVATE", "/custom"))
MODE = os.getenv("PFL_MODE", "solo")
HOST = os.getenv("PFL_HOST", "127.0.0.1").lower().strip() if MODE == "shared" else "127.0.0.1"
ORIGIN = ("https://" if MODE == "shared" else "http://") + HOST + ":" + str(PORT)
DATABASE = STATE / "casework.sqlite3"
CONFIG = STATE / "site.json"
MARKER = FILES / ".dfl-storage-id"


def ensure(ok, message):
    if not ok:
        raise ValueError(message)


def certificate():
    """Check the server key pair, expiry dates and exact name before binding."""
    from cryptography import x509
    bind = ipaddress.ip_address(os.environ["PFL_BIND"])
    ensure(bind.version == 4 and private_ipv4(bind), "Set PFL_BIND to the server's private LAN IPv4 address.")
    cert, key = PRIVATE / "server.crt", PRIVATE / "server.key"
    for path in (cert, key):
        ensure(path.is_file() and not path.is_symlink(), f"Missing {path.name} in the private folder.")
    x = x509.load_pem_x509_certificate(cert.read_bytes())
    ensure(x.not_valid_before_utc <= datetime.now(timezone.utc) < x.not_valid_after_utc,
           "The supplied server certificate is outside its validity period.")
    san = x.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    try:
        ip = ipaddress.ip_address(HOST)
    except ValueError:
        ensure(re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*", HOST)
               and HOST in {n.lower() for n in san.get_values_for_type(x509.DNSName)},
               "Set an exact DNS name covered by server.crt.")
    else:
        ensure(ip.version == 4 and private_ipv4(ip) and ip in san.get_values_for_type(x509.IPAddress),
               "Use a private IPv4 address covered by server.crt.")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key, password=lambda: b"")
    return {"ssl_certfile": str(cert), "ssl_keyfile": str(key)}


def private_ipv4(ip):
    return any(ip in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def lock_host():
    ensure(MODE in MODES, "Select solo, nas or shared.")
    for path in (STATE, FILES):
        ensure(path.is_absolute() and path.resolve() == path and path.is_dir() and path != Path("/"),
               f"Missing or invalid storage directory {path}.")
    ensure(not STATE.is_relative_to(FILES) and not FILES.is_relative_to(STATE), "Separate the database and evidence.")
    handle = (STATE / "host.lock").open("a+b")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ValueError("An app host is already running. Stop it before changing settings.") from None
    return handle


def setting(label, default="", length=80, pattern=None):
    while True:
        answer = input(label + (f" [{default}]" if default else "") + " > ").strip() or default
        if (0 < len(answer) <= length and answer.isprintable() and not any(c in answer for c in '<>&"')
                and (pattern is None or re.fullmatch(pattern, answer))):
            return answer
        print("Check the value and length. Use plain text without markup.")


def toggle(label, default):
    return setting(label+" (y/n)", "y" if default else "n", 1, "[yYnN]").lower() == "y"


def locations():
    while True:
        names = [s.strip() for s in setting("Acquisition stations, comma separated", "Station 1", 220).split(",")]
        if (1 <= len(names) <= 20 and len({s.lower() for s in names}) == len(names)
                and all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{0,9}",s)
                        and s.lower() not in ("other","faraday box") for s in names)):
            return names
        print("Use 1 to 20 unique names up to 10 characters each. Use letters, digits, spaces and hyphens.")


def time_zone():
    from zoneinfo import ZoneInfoNotFoundError
    labels = {"America/New_York":"ET", "America/Chicago":"CT", "America/Denver":"MT",
              "America/Los_Angeles":"PT", "UTC":"UTC", "America/Anchorage":"AKT",
              "America/Phoenix":"MST", "Pacific/Honolulu":"HST"}
    while True:
        zone = setting("IANA time zone, e.g. America/Chicago, Europe/London or UTC", "America/New_York")
        try:
            ZoneInfo(zone)
            return zone, labels.get(zone,"local")
        except (ValueError, ZoneInfoNotFoundError):
            print("Use an installed IANA time zone.")


def profile(old=None):
    old = old or {}
    print("\nPortable Forensics Lab   /   Fictional-data beta\n")
    site = dict(old)
    site["name"] = setting("Lab name", old.get("name", "Digital Forensics Lab"), 55)
    if not old:
        site["parent_agency"] = setting("Organization", "Training Department", 80)
        site["code"] = setting("Short code, letters and digits", "LAB", 12, "[a-zA-Z0-9]+").upper()
        site["timezone"], site["timezone_label"] = time_zone()
        site["stations"] = locations()
        site.update(mode=MODE, host=HOST, storage_id=str(uuid4()),
                    reference_label="Agency reference", federal_label="FPR",
                    require_external_reference=False, allow_internal_reference=True, folder_prefixes={},
                    folder_suffixes={})
    site["statistics"] = toggle("Statistics", old.get("statistics", True))
    site["resources"] = toggle("Training, equipment and other lab registers", old.get("resources", True))
    site["signatures"] = toggle("Witnessed typed signature exercise", old.get("signatures", True))
    return site


def manager():
    ensure(sys.stdin.isatty(), "Setup requires an interactive terminal for private password entry.")
    user = dict(username=setting("Manager username", "manager", 60, "[A-Za-z0-9._-]+").lower(),
                first_name=setting("First name"), last_name=setting("Last name"),
                email=setting("Manager email", "manager@example.invalid", 200, r"[^@\s]+@[^@\s]+\.[^@\s]+"))
    while True:
        password = getpass.getpass("Set a unique manager password (14 to 128 characters, hidden) > ")
        if 14 <= len(password) <= 128 and password.strip() and password == getpass.getpass("Repeat password > "):
            return user, password
        print("Use 14 to 128 characters and enter the same password twice.")


def logo_files(code):
    """Re-encode only pixels. No file metadata or uploaded file is served."""
    from PIL import Image, ImageOps, ImageFont, ImageDraw
    upload = PRIVATE / "logo.png"
    if upload.exists():
        ensure(upload.is_file() and not upload.is_symlink() and upload.stat().st_size <= 4_000_000,
               "Use an ordinary logo.png file under 4 MB.")
        with Image.open(upload, formats=["PNG"]) as original:
            ensure(original.width * original.height <= 10_000_000 and not original.is_animated, "Use a smaller, still PNG logo.")
            pixels = ImageOps.exif_transpose(original).convert("RGBA")
            pixels.thumbnail((800, 800))
            logo = Image.new("RGBA", pixels.size, (255, 255, 255, 255))
            logo.alpha_composite(pixels)
            logo = logo.convert("RGB")
    else:
        logo = Image.new("RGB", (400,400), "#123048")
        draw = ImageDraw.Draw(logo)
        font = ImageFont.truetype(str(BASE/"app/report_templates/fallback/LiberationSans-Bold.ttf"), 96)
        draw.rounded_rectangle((20,20,380,380), radius=65, outline="#61ddcb", width=10)
        draw.text((200,190), code[:4], font=font, fill="white", anchor="mm")
    result = {}
    for kind in ("png", "webp"):
        stream = io.BytesIO()
        logo.save(stream, format=kind.upper(), lossless=True)
        result["brand."+kind] = stream.getvalue()
    return result


def atomic(path, value):
    temp = path.with_name("."+str(uuid4())+".tmp")
    with temp.open("xb") as stream:
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def write_settings(site, images):
    for name, data in images.items():
        atomic(STATE / name, data)
    atomic(CONFIG, json.dumps(site, indent=2).encode())


def configure(site):
    os.environ.update(PFL_STATE=str(STATE), DATABASE_URL="sqlite:///" + str(DATABASE),
                      DFL_EVIDENCE_ROOT=str(FILES), DFL_STORAGE_ID=site["storage_id"],
                      DFL_WITNESSED="approved-v1" if site["signatures"] else "off")


def storage(site):
    from app.storage import root
    from app.year import prepare_year
    year = datetime.now(ZoneInfo(site["timezone"])).year
    for y in (year, year + 1):
        prepare_year(root(), y)


def probe_filesystem():
    """Use the same write, link, sync and read checks as the intake route."""
    from app.storage import publish_new, read_exact
    check = FILES / (".check-" + uuid4().hex)
    check.mkdir(mode=0o700)
    payload = os.urandom(96)
    path = publish_new(check, ["sample.bin"], payload, "intake")
    ensure(read_exact(path, len(payload)) == payload, "Storage check failed.")
    path.unlink()
    check.rmdir()


def initialize(site, user, password):
    ensure(not CONFIG.exists() and not DATABASE.exists() and not any(x.name != "host.lock" for x in STATE.iterdir()),
           "State already exists. Start the existing site or use a separate installation.")
    ensure(not any(FILES.iterdir()), "Choose a new, empty evidence directory. Existing contents will not be adopted.")
    ensure(site["mode"] == MODE and site["host"] == HOST, "Wrong profile for this site.")
    images = logo_files(site["code"])
    probe_filesystem()
    # A restart can never initialize a replacement database or take ownership of a different mount.
    with MARKER.open("xb") as stream:
        stream.write((site["storage_id"]+"\n").encode("ascii"))
        stream.flush()
        os.fsync(stream.fileno())
    write_settings(site, images)
    configure(site)
    from app.main import password_hash, health
    from app.db import migrate, DB
    from app.models import User, Audit
    storage(site)
    migrate()
    with DB.begin() as db:
        owner = User(**user, role="manager", department=site["parent_agency"], rank="Manager",
                     password_hash=password_hash(password))
        db.add(owner)
        db.flush()
        db.add(Audit(actor_id=owner.id, action="portable_site_created", object_type="user",
                     object_id=owner.id, detail={"mode": MODE, "storage_id": site["storage_id"]}))
    health()
    atomic(STATE / "ready", site["storage_id"].encode("ascii"))


def load():
    ensure(CONFIG.is_file() and DATABASE.is_file() and not DATABASE.is_symlink() and DATABASE.stat().st_size
           and (STATE / "ready").is_file(), "Setup has not completed. Do not replace any existing files.")
    site = json.loads(CONFIG.read_text())
    ensure((STATE / "ready").read_text() == site["storage_id"], "State identity mismatch.")
    ensure(site["mode"] == MODE and site["host"] == HOST, "Use the original installation mode and host.")
    configure(site)
    from app.main import health
    from app.db import DB
    from app.models import User, Audit
    from sqlalchemy import select
    with DB() as db:
        ensure(db.scalar(select(User.id).filter_by(active=True, role="manager")), "No active manager.")
        created = db.scalar(select(Audit).filter_by(action="portable_site_created"))
        ensure(created and created.detail.get("storage_id") == site["storage_id"], "Database belongs to another site.")
    health()
    storage(site)
    return site


def application(site):
    from app.main import app
    from starlette.responses import PlainTextResponse
    # The beta has one worker and one local database. Serialize requests including body processing.
    gate = asyncio.Lock()

    async def guarded(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        headers = scope["headers"]
        hosts = [value.lower() for name, value in headers if name == b"host"]
        origins = [value.lower() for name, value in headers if name == b"origin"]
        method = scope["method"]
        path = scope["path"]
        error = None
        if hosts != [f"{HOST}:{PORT}".encode()] or scope["scheme"] != ORIGIN.split(":")[0]:
            error = (400, "Use the configured app address.")
        elif method not in ("GET", "HEAD", "POST"):
            error = (405, "Method unavailable.")
        elif method == "POST" and origins != [ORIGIN.encode()]:
            error = (403, "Open a fresh page at the configured address.")
        elif (not site["resources"] and (path == "/lab" or path.startswith(("/lab/", "/lab-")))) or (
                not site["statistics"] and path.startswith("/statistics")):
            error = (404, "Module disabled by this lab.")
        if error:
            return await PlainTextResponse(error[1], status_code=error[0])(scope, receive, send)
        if path.startswith("/static/"):
            return await app(scope, receive, send)
        async with gate:
            return await app(scope, receive, send)
    return guarded


def main():
    parser = argparse.ArgumentParser(description="Portable Forensics Lab • Beta 2")
    parser.add_argument("action", choices=("setup", "settings", "serve", "check"))
    args = parser.parse_args()
    os.umask(0o077)
    with lock_host():
        tls = certificate() if MODE == "shared" else {}
        if args.action == "setup":
            if CONFIG.is_file():
                load()
                print("Verified the existing installation at", ORIGIN)
                return
            ensure(not any(FILES.iterdir()), "Choose an empty evidence directory for this beta.")
            print("Mode", MODE, "  •  Web address", ORIGIN)
            site = profile()
            user, pw = manager()
            initialize(site, user, pw)
            print("Setup complete. Start the host, then open", ORIGIN)
            return
        site = load()
        if args.action == "settings":
            updated = profile(site)
            print("The private logo file is read again when saving settings.")
            images = logo_files(updated["code"])
            write_settings(updated, images)
            print("Updated site settings. Restart the host.")
        elif args.action == "check":
            print("Host, database and storage checks passed for", ORIGIN)
        else:
            import uvicorn
            listen = "127.0.0.1"
            if os.getenv("PFL_CONTAINER") == "1":
                listen = "0.0.0.0"
            elif MODE == "shared":
                listen = os.environ["PFL_BIND"]
                ensure(private_ipv4(ipaddress.ip_address(listen)), "Bind to the private host address.")
            print("Open", ORIGIN, flush=True)
            uvicorn.run(application(site), host=listen, port=PORT, proxy_headers=False,
                        access_log=False, server_header=False, ws="none", workers=1, **tls)


if __name__ == "__main__":
    from fastapi import HTTPException
    try:
        main()
    except HTTPException as exc:
        sys.exit(f"Storage or application check stopped. {exc.detail}")
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f"Setup stopped. {exc}")
