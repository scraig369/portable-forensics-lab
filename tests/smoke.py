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
            from unittest.mock import patch
            from app import year as years
            from app.main import EASTERN,now
            local_year=now().astimezone(EASTERN).year
            assert set(years.available_years())=={local_year,local_year+1}
            endpoint="/admin/operations/evidence"
            before=set(host.FILES.iterdir())
            settings=client.get("/admin/operations")
            assert "Prepare and check year" in settings.text and set(host.FILES.iterdir())==before
            assert client.post(endpoint,data=dict(year="2028")).status_code==403
            def check_year(year,source=""):
                return client.post(endpoint,data=dict(year=str(year),copy_from=str(source),csrf=csrf))
            for invalid in ("1899","10000","../a","2e03","2027/../../"):
                assert check_year(invalid).status_code==400
                assert check_year(2028,invalid).status_code==400
            assert set(host.FILES.iterdir())==before
            target=host.FILES/"2028 Evidence Files"
            assert check_year(2028).status_code==200
            template=target/"a_1_template"
            assert all((template/d).is_dir() for d in storage.REQUIRED)
            reference="2_Admin_Documents/3_Glossary/sample.txt"
            (template/reference).write_bytes(b"Training glossary")
            (target/"unrelated").mkdir()
            (target/"unrelated"/"file.txt").write_bytes(b"Never copy")
            # Use a separate empty year even if the test runs after 2028.
            another=next(y for y in range(2029,2040) if y not in years.available_years() and y!=2031)
            dest=host.FILES/f"{another} Evidence Files"
            dest.mkdir()
            assert check_year(another,2028).status_code==200
            assert check_year(another,2028).status_code==409
            assert check_year(another).status_code==200
            assert (dest/"a_1_template"/reference).read_bytes()==b"Training glossary"
            assert list(dest.iterdir())==[dest/"a_1_template"]
            assert check_year(2028,2028).status_code==409
            with patch.object(storage,"publish_new",wraps=storage.publish_new) as writes:
                assert "2028 Evidence Files passed" in check_year(2028).text
                assert {str(c.args[0].relative_to(target)).split("/",1)[1] for c in writes.call_args_list
                        if c.args[3]=="intake"}=={storage.PHOTO,storage.LEGAL,storage.REPORT,storage.OTHER}
            real_publish=storage.publish_new
            def reject_photo(directory,*a,**kw):
                if directory.name=="Device Photos":
                    raise PermissionError("Simulated inherited permission denial")
                return real_publish(directory,*a,**kw)
            with patch.object(storage,"publish_new",side_effect=reject_photo):
                assert check_year(2028).status_code==503
            assert not list(target.glob(".pfl-check-*"))
            assert (target/"unrelated"/"file.txt").read_bytes()==b"Never copy"
            assert (template/reference).read_bytes()==b"Training glossary"
            misplaced=template/storage.PHOTO/"Item_1_Photo_001_Front.jpg"
            misplaced.write_bytes(b"Not a template file")
            assert check_year(2028).status_code==409
            misplaced.unlink()
            odd=next(y for y in range(2070,2080) if y not in years.available_years())
            redirect_year=host.FILES/f"{odd} Evidence Files"
            redirect_year.symlink_to(target)
            assert check_year(odd).status_code==409 and odd not in years.available_years()
            redirect_year.unlink()
            redirect_year.mkdir()
            (redirect_year/"unrelated").mkdir()
            assert check_year(odd).status_code==409 and not (redirect_year/"a_1_template").exists()
            (template/"outside").symlink_to(target/"unrelated")
            assert check_year(2028).status_code==409
            (template/"outside").unlink()
            with DB() as db:
                for action in ("evidence_year_checked","evidence_year_check_failed"):
                    assert db.scalar(select(Audit).filter_by(action=action,object_id="2028"))
            print(mode,"PASS annual creation, template-only copy, nested permissions, isolation and safe recheck")
            from app.models import IntakeAttachment, SubmissionItem
            from PIL import Image
            annual=host.FILES/"2031 Evidence Files"
            def create_case(suffix,received="2031-01-12T12:15",manual=""):
                created=client.post("/cases/new",data=dict(name="Training "+suffix,csrf=csrf,
                    agency_id=agency.id,incident_number="PRACTICE-"+suffix,priority="Normal",case_type_id=kind.id,
                    primary_examiner_id=owner.id,fpr="PRACTICE-DUPLICATE",received=received,nas_folder=manual))
                assert created.status_code==303,created.status_code
                return created.headers["location"]
            def verify_folder(link,suffix):
                cid=link.rsplit("/",1)[-1]
                with DB() as db:
                    binding=storage.checked_binding(db,cid)
                    assert binding and db.get(Case,cid).incident_number=="PRACTICE-"+suffix
                    folder=host.FILES/binding.relative_path
                assert folder==annual/("ALP_PRACTICE-"+suffix+"_Firearms")
                assert storage.owned(folder,cid)
                assert all((folder/name).is_dir() for name in storage.REQUIRED)
                return folder
            for practice,stamp in (("NYE","2027-12-31T23:59"),("NYD","2028-01-01T00:01")):
                cid=create_case(practice,stamp).split("/")[-1]
                with DB() as db:
                    bound=storage.checked_binding(db,cid)
                    assert bound.relative_path.startswith(stamp[:4]+" Evidence Files/ALP_PRACTICE-")
                    path=host.FILES/bound.relative_path
                    if practice=="NYD":
                        assert (path/reference).read_bytes()==b"Training glossary"
                    # Editing the receipt date cannot relocate or reassign an existing folder.
                    current=db.get(Case,cid)
                    current.received=current.received.replace(year=2036)
                    assert storage.case_folder(db,current,owner)==path
                    db.rollback()
            old_id=create_case("LEGACY",manual="Training archive").split("/")[-1]
            with DB() as db:
                assert db.get(Case,old_id).nas_folder=="Training archive"
                assert storage.checked_binding(db,old_id) is None
            # Never take over even an empty pre-existing folder with a matching name.
            unrelated=target/"ALP_PRACTICE-EXISTS_Firearms"
            unrelated.mkdir()
            conflict=create_case("EXISTS","2028-02-02T12:00")
            assert "Evidence folder pending" in client.get(conflict).text and not list(unrelated.iterdir())
            # Permissions can change between a successful probe and the actual mkdir.
            pair=storage._template_pair
            def first_write(*args,**kw):
                if kw["copy"] and not kw.get("record"):
                    raise PermissionError("Empty case setup interrupted")
                return pair(*args,**kw)
            with patch.object(storage,"_template_pair",side_effect=first_write):
                blank=create_case("EMPTY","2028-02-01T12:00")
            assert "Evidence folder pending" in client.get(blank).text
            assert not (target/"ALP_PRACTICE-EMPTY_Firearms").exists()
            for suffix in ("01","02"):
                link=create_case(suffix)
                # The first GET or upload must not be needed to create this tree.
                folder=verify_folder(link,suffix)
                assert client.get(link).status_code==200
            with DB.begin() as db:
                case=db.get(Case,link.rsplit("/",1)[-1])
                sub=EvidenceSubmission(case_id=case.id,created_by=owner.id)
                db.add(sub)
                db.flush()
                phone=db.scalar(select(Lookup.id).filter_by(label="Mobile Phone"))
                assert phone
                item=SubmissionItem(submission_id=sub.id,item_number="1",
                    fields=dict(physical="Physical",type_id=phone,description="Fictional training phone"))
                db.add(item)
                db.flush()
            from app.publication import delivery_time
            from datetime import datetime,timezone,timedelta
            from reportlab.pdfgen import canvas
            from hashlib import sha256
            later=datetime(2032,1,1,tzinfo=timezone.utc)
            t1,t2=(delivery_time(dict(delivered="2026-11-01T01:40",zone=z),later) for z in ("First","Second"))
            assert t2.astimezone(timezone.utc)-t1.astimezone(timezone.utc)==timedelta(hours=1)
            url=link+"/submissions/"+sub.id
            photos=url+"/items/"+item.id+"/photos"
            stream=io.BytesIO()
            Image.new("RGB",(3840,2160),(43,63,94)).save(stream,format="JPEG",quality=95)
            photo=stream.getvalue()
            digest=sha256(photo).hexdigest()
            headers={"x-dfl-csrf":csrf,"x-dfl-description":"Front","x-dfl-upload-id":str(uuid4()),
                     "x-dfl-source":"Camera","x-dfl-filename":"camera-capture.jpg","x-dfl-sha256":digest,
                     "content-type":"application/octet-stream"}
            with patch.object(storage,"_exclusive",side_effect=PermissionError()) as denied:
                failure=client.post(photos,content=photo,headers=headers)
                assert denied.called and failure.status_code==503
                assert failure.headers.get("X-DFL-Storage")=="check"
            assert 'data-gallery-count="0"' in client.get(photos+"?fragment=true").text
            saved=client.post(photos,content=photo,headers=headers)
            assert saved.status_code==201 and saved.json()["sha256"]==digest
            replay=client.post(photos,content=photo,headers=headers)
            assert replay.status_code==200 and replay.json()==dict(saved.json(),replayed=True)
            gallery=client.get(photos+"?fragment=true")
            assert gallery.status_code==200 and 'data-gallery-count="1"' in gallery.text and digest in gallery.text
            with DB() as db:
                row=db.scalars(select(IntakeAttachment).filter_by(item_id=item.id)).one()
                assert row.id==saved.json()["id"] and row.kind=="photo" and row.sha256==digest
                original_photo=host.FILES/row.relative_path
            assert original_photo.parent==folder/storage.PHOTO and original_photo.read_bytes()==photo
            assert list(original_photo.parent.glob("Item_1_Photo_*.jpg"))==[original_photo]
            assert client.get(url+"/attachments/"+row.id).content==photo
            # A successful file write followed by a failed database transaction
            # must not lead to a second copy on a retry with no receipt.
            other_headers=dict(headers)
            other_headers["x-dfl-upload-id"]=str(uuid4())
            other_headers["x-dfl-description"]="Rear"
            def interrupt_after_publish(*args,**kw):
                real_publish(*args,**kw)
                raise OSError("Simulated loss before attachment commit")
            with patch.object(storage,"publish_new",side_effect=interrupt_after_publish):
                assert client.post(photos,content=photo,headers=other_headers).status_code==503
            partial=client.post(photos,content=photo,headers=other_headers)
            assert partial.status_code==409 and partial.headers.get("X-DFL-Storage")=="check"
            assert len(list(original_photo.parent.glob("Item_1_Photo_*.jpg")))==2
            assert 'data-gallery-count="1"' in client.get(photos+"?fragment=true").text
            assert original_photo.read_bytes()==photo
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
                assert other.get("/admin/operations").status_code==403
                assert other.post(endpoint,data=dict(year="2028",csrf=token(other.get("/")))).status_code==403
                assert "Training 02" in other.get("/cases").text
                with patch.object(storage,"_exclusive",side_effect=PermissionError()) as denied:
                    pending=create_case("03")
                    assert denied.called
                cid=pending.rsplit("/",1)[-1]
                page=client.get(pending)
                warning="Case saved. Evidence folder pending."
                assert page.status_code==200 and warning in page.text and "Retry folder setup" in page.text
                revision=re.search(r'name="revision" value="([^"]+)"',page.text)[1]
                retry=pending+"/prepare-folder"
                assert "Retry folder setup" not in other.get(pending).text
                assert other.post(retry,data=dict(csrf=token(other.get("/")),revision=revision)).status_code==403
                assert client.post(retry,data=dict(csrf=csrf,revision="stale")).status_code==409
                with DB() as db:
                    assert db.get(Case,cid).incident_number=="PRACTICE-03"
                    assert storage.checked_binding(db,cid) is None
                assert not list(annual.glob("ALP_PRACTICE-03_*"))
                for attempt in range(2):
                    repaired=client.post(retry,data=dict(csrf=csrf,revision=revision))
                    assert repaired.status_code==303 and repaired.headers["location"]==pending
                    verify_folder(pending,"03")
                assert warning not in client.get(pending).text
                with DB() as db:
                    assert db.scalars(select(Case).filter_by(incident_number="PRACTICE-03")).one().id==cid
                    assert db.scalars(select(Audit).filter_by(action="case_storage_associated",object_id=cid)).one().actor_id==owner.id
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
