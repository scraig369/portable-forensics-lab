"""Offline integration test. Never open an installed lab's database or a network port."""
import os
import sys
import tempfile
import secrets
import re
import io
from zipfile import ZipFile
from pathlib import Path
from uuid import uuid4

code = Path(__file__).resolve().parents[1]
assert sys.flags.isolated and sys.dont_write_bytecode and __debug__
sys.path.insert(0, str(code))
def offline(event, args):
    if event in ("socket.bind", "socket.connect", "socket.getaddrinfo", "subprocess.Popen"):
        raise AssertionError("Offline test attempted network or process access")
sys.addaudithook(offline)
os.umask(0o077)
mode = sys.argv[1] if len(sys.argv) > 1 else "solo"
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    os.chdir(root)
    for d in ("state","files","custom"):
        (root/d).mkdir()
    os.environ.clear()
    os.environ.update(PFL_STATE=str(root/"state"), PFL_FILES=str(root/"files"),
                      PFL_PRIVATE=str(root/"custom"), PFL_MODE=mode, PFL_HOST="lab.example.invalid",
                      HOME=tmp, LANG="C.UTF-8", PATH="/usr/bin:/bin", PFL_BIND="10.20.30.40")
    import labhost as host
    if mode=="shared":
        # Entirely synthetic, ephemeral identity. No private key leaves the temporary directory.
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from datetime import datetime, timezone, timedelta
        key=ec.generate_private_key(ec.SECP256R1())
        subject=x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,host.HOST)])
        now=datetime.now(timezone.utc)
        cert=(x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
              .public_key(key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(hours=1))
              .add_extension(x509.SubjectAlternativeName([x509.DNSName(host.HOST)]),critical=False)
              .sign(key,hashes.SHA256()))
        (host.PRIVATE/"server.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (host.PRIVATE/"server.key").write_bytes(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
        assert host.certificate()["ssl_certfile"]
    if mode!="solo":
        from PIL import Image
        Image.new("RGB",(123,98),"orange").save(host.PRIVATE/"logo.png")
    site=dict(name="Alpine Lab", parent_agency="Alpine Testing", code="ALP", mode=mode,host=host.HOST,
              storage_id=str(uuid4()),timezone="America/Chicago",timezone_label="CT",stations=["Bench 1","Bench 2","Bench 3"],
              reference_label="Agency reference", federal_label="FPR",require_external_reference=False,
              allow_internal_reference=True,folder_prefixes={},folder_suffixes={},
              statistics=mode!="nas",resources=mode!="nas",signatures=mode!="nas")
    pw=secrets.token_urlsafe(25)
    user=dict(username="owner",first_name="Example",last_name="Owner",email="owner@example.invalid")
    with host.lock_host():
        host.initialize(site,user,pw)
        assert host.load() == site
        from app.main import app, T
        for name in T.list_templates():
            T.get_template(name)
        from app.publication_verify import verify
        verify()
        from fastapi.testclient import TestClient
        with TestClient(host.application(site), base_url=host.ORIGIN,headers={"Origin":host.ORIGIN},follow_redirects=False) as client:
            assert client.get("/health").status_code==200
            print(mode, "health, templates and report generation passed",len(app.routes),"routes")
            from app.main import COOKIE
            from app.db import DB,engine
            from app.models import Agency, Lookup, Case, User, Audit, ScopeTemplate, EvidenceSubmission
            from app import storage,transfer_attestation
            from app.fer_starter import make_starter
            from sqlalchemy import select
            def token(response):
                assert response.status_code==200,(response.url,response.status_code)
                return re.search(r'name="csrf" value="([^"]+)"',response.text)[1]
            def login(c,username,password,dest="/"):
                page=c.get("/login")
                assert site["name"] in page.text and "Fictional records only" in page.text
                res=c.post("/login",data=dict(username=username,password=password,csrf=token(page)))
                assert res.status_code==303 and res.headers["location"]==dest
                cookie=res.headers["set-cookie"].lower()
                assert "httponly" in cookie and "samesite=strict" in cookie
                assert ("; secure" in cookie)==(mode=="shared")
            assert client.get("/login",headers={"Host":"wrong.invalid"}).status_code==400
            assert client.post("/login",headers={"Origin":"https://wrong.invalid"}).status_code==403
            assert client.get("/online").status_code==404
            assert client.get("/").headers.get("location")=="/login"
            login(client,"owner",pw)
            csrf=token(client.get("/"))
            image=client.get("/brand.webp")
            assert image.content==(host.STATE/"brand.webp").read_bytes()
            if mode!="solo":
                assert Image.open(io.BytesIO(image.content)).size==(123,98)
            for path in ["/","/cases","/inbox","/cases/new","/custody","/examinations","/acquisitions",
                         "/bench-notes","/whiteboard","/reports","/admin","/admin/agencies","/admin/operations",
                         "/admin/users","/admin/lookups","/admin/grants","/admin/scope-templates","/admin/audit"]:
                response=client.get(path)
                assert response.status_code==200,(path,response.status_code)
            assert transfer_attestation.enabled()==site["signatures"]
            for link,flag in [("/module/7","statistics"),("/lab/training","resources")]:
                assert (link in client.get("/").text)==site[flag]
                assert client.get(link).status_code==(200 if site[flag] else 404),link
            with DB() as db:
                agency=db.scalars(select(Agency)).one()
                assert (agency.abbreviation,agency.name)==("ALP","Alpine Testing")
                kind=db.scalar(select(Lookup).filter_by(domain="Case types",label="Firearms"))
                owner=db.scalars(select(User)).one()
                templates=list(db.scalars(select(ScopeTemplate)))
                assert len(templates)==5
                original=templates[0]
            checklist="/admin/scope-templates"
            assert "Nothing has been saved" in client.get(checklist,params={"copy_from":original.id}).text
            assert client.post(checklist,data=dict(csrf=csrf,name=original.name,categories="Revised example")).status_code==303
            with DB() as db:
                assert db.get(ScopeTemplate,original.id).definition==original.definition
                assert db.scalar(select(ScopeTemplate).filter_by(name=original.name,version=2))
            for suffix in ("01","02"):
                created=client.post("/cases/new",data=dict(name="Training "+suffix,csrf=csrf,
                    agency_id=agency.id,incident_number="PRACTICE-"+suffix,priority="Normal",case_type_id=kind.id,
                    primary_examiner_id=owner.id,fpr="PRACTICE-DUPLICATE",received="2031-01-12T12:15"))
                assert created.status_code==303,created.status_code
                link=created.headers["location"]
                assert client.get(link).status_code==200
            with DB.begin() as db:
                case=db.get(Case,link.rsplit("/",1)[-1])
                sub=EvidenceSubmission(case_id=case.id,created_by=owner.id)
                db.add(sub)
                db.flush()
            from app.models import IntakeAttachment
            from app.publication import delivery_time
            from datetime import datetime,timezone,timedelta
            from reportlab.pdfgen import canvas
            from hashlib import sha256
            later=datetime(2032,1,1,tzinfo=timezone.utc)
            t1,t2=(delivery_time(dict(delivered="2026-11-01T01:40",zone=z),later) for z in ("First","Second"))
            assert t2.astimezone(timezone.utc)-t1.astimezone(timezone.utc)==timedelta(hours=1)
            url=link+"/submissions/"+sub.id
            for description,location in [("Consent",storage.LEGAL),("Incident Report",storage.REPORT)]:
                stream=io.BytesIO()
                pdf=canvas.Canvas(stream)
                pdf.drawString(60,700,"Fictional "+description)
                pdf.save()
                sample=stream.getvalue()
                headers={"x-dfl-csrf":csrf,"x-dfl-description":description,"x-dfl-upload-id":str(uuid4()),
                         "x-dfl-source":"Paper scan","x-dfl-filename":"sample.pdf","x-dfl-sha256":sha256(sample).hexdigest()}
                response=client.post(url+"/documents",content=sample,headers=headers)
                assert response.status_code==201,response.status_code
                key=response.json()["id"]
                assert client.post(url+"/documents",content=sample,headers=headers).json()["replayed"]
                assert client.get(url+"/attachments/"+key).content==sample
                with DB() as db:
                    path=db.get(IntakeAttachment,key).relative_path
                assert location in path and path.startswith("2031 Evidence Files/ALP_")
                assert (host.FILES/path).read_bytes()==sample
            draft=make_starter(dict(title="Draft",incident="PRACTICE",agency=agency.name,case_name="Sample",
                 aoj="",fpr="",investigator="Example",examiner="Example",received="2031-01-12",authority="Fictional",items=[]))
            with ZipFile(io.BytesIO(draft)) as archive:
                assert b"Alpine Lab" in archive.read("word/document.xml")
            temp,changed=secrets.token_urlsafe(22),secrets.token_urlsafe(22)
            add=client.post("/admin/users",data=dict(csrf=csrf,username="examiner",password=temp,
                first_name="Example",last_name="Examiner",rank="Examiner",department="Training",
                email="examiner@example.invalid",role="examiner"))
            assert add.status_code==303
            with TestClient(host.application(site),base_url=host.ORIGIN,headers={"Origin":host.ORIGIN},follow_redirects=False) as other:
                login(other,"examiner",temp,"/password")
                rotation=other.post("/password",data=dict(csrf=token(other.get("/password")),current=temp,new=changed,confirm=changed))
                assert rotation.status_code==303
                login(other,"examiner",changed)
                assert other.cookies[COOKIE]!=client.cookies[COOKIE]
                assert other.get("/admin/users").status_code==403
                assert "Training 02" in other.get("/cases").text
                assert other.post("/logout",data=dict(csrf=token(other.get("/")))).status_code==303
                assert other.get("/").headers.get("location")=="/login"
                assert client.get("/admin/users").status_code==200
            assert client.post("/logout",data=dict(csrf=csrf)).status_code==303
            with DB() as db:
                assert all(p not in str(a.detail) for a in db.scalars(select(Audit)) for p in (pw,temp,changed))
            engine.dispose()
            assert host.load()==site
            host.MARKER.write_text(str(uuid4())+"\n")
            from fastapi import HTTPException
            try:
                host.load()
            except HTTPException as err:
                assert err.status_code==409
            else:
                raise AssertionError("Wrong storage accepted")
            print(mode, "PASS two roles, module rules, duplicate FPR, versioned scope, future storage and mount rejection")
            engine.dispose()
    os.chdir("/")
