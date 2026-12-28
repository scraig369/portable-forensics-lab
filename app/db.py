from app.site_config import SITE
from app.models import BenchNoteImage
import os
from sqlalchemy import create_engine, event, select, text, inspect
from sqlalchemy.schema import CreateIndex
from sqlalchemy.orm import sessionmaker, Session as ORMSession
from app.models import Base, SchemaVersion, Lookup, Agency, EvidenceIntake, EvidenceSubmission, SubmissionItem, IntakeAttachment, CaseStorage, CaseProfile, ScopeTemplate, ScopeReview, CustodyTransaction, CustodyItem, GrantCategory, GrantCaseType, ForensicReport, ForensicReportItem, ForensicReportVersion, ForensicReportReview, ForensicReportContent, ForensicReportImage, ForensicReportFinding, ForensicReportFindingImage, BenchNoteFerMark
from app.workflow import STATUSES, current_status
from app.agencies import seed_directory, DIRECTORY_INDEXES
from app.models import Acquisition, AcquisitionActivity, AcquisitionAttachment, Audit, Evidence, Examination, BenchNote, BenchNoteRevision
from app.scope_defaults import DEFAULT_NAME, DEFAULT_VERSION, DEFAULT_DEFINITION
URL=os.environ['DATABASE_URL']
engine=create_engine(URL, pool_pre_ping=True, **({'connect_args':{'check_same_thread':False}} if URL.startswith('sqlite') else {}))
if URL.startswith('sqlite'):
    @event.listens_for(engine,'connect')
    def fk(conn,record): conn.execute('PRAGMA foreign_keys=ON')
DB=sessionmaker(engine,expire_on_commit=False)
SEEDS={
'Case types':'Child Exploitation / CSAM;Human Trafficking;Child Abuse;Sexual Assault;Homicide;Death Investigation;Missing Person;Assault;Robbery;Burglary;Theft;Motor Vehicle Theft;Fraud / Financial Crime;Identity Theft;Narcotics;Weapons Offense;Firearms;Kidnapping;Harassment;Stalking;Domestic Violence;Cybercrime;Threats;Other',
'Evidence types':'Mobile Phone;Tablet;Desktop Computer;Laptop Computer;Hard Disk Drive (HDD);Solid State Drive (SSD);USB Flash Drive;Memory Card;SIM Card;Smartwatch / Wearable;IoT Device;DVR / NVR;Video / Audio Evidence;Cloud Data;Communication / Provider Records;Vehicle Infotainment System;Other Digital Evidence',
'Acquisition tools':'GrayKey;Cellebrite Inseyets UFED;Magnet AXIOM;Tableau TX1;FTK Imager;Manual Acquisition;Other',
'Extraction types':'Full File System;File System;Physical;Logical;Advanced Logical;Selective / Partial File System;Bitstream Image;Logical Disk Image;SIM Card Acquisition;Cloud Acquisition;Manual Acquisition;Provider Production;Other',
'Advanced actions':'Logic Board Swap;Chip-Off;ISP (In-System Programming);JTAG;Microsoldering;Component Replacement;Hardware Repair / Data Recovery;Other Advanced Action',
'Requested services':'Full Forensic Examination;Acquisition Only;Reader Report Only;Preservation Only;Other / Special Request',
'Storage locations':'Power / Preservation Rack;Current Jobs Bin;Agency Evidence Storage;Returned to Requesting Agency;Other;Faraday Box;'+';'.join(SITE['stations']),
'Custody IN reasons':'Received for Examination;Received for Acquisition Only;Received for Preservation;Returned for Additional Examination;Returned from Outside Laboratory;Other',
'Custody OUT reasons':'Returned to PD;Returned to Evidence;Transferred to Outside Laboratory;Released to Authorized Recipient;Other',
'Packaging types':'Faraday Bag;Evidence Bag (sealed);Evidence Bag (unsealed)',
'Priorities':'Critical;High;Normal;Low',
'Case statuses':'Active;On Hold;Awaiting Pickup;Closed;Cancelled',
'Evidence statuses':';'.join(STATUSES),
'FER statuses':'Not Required;Not Started;Draft;Awaiting QA;Corrections Required;Approved;Finalized;Released;Superseded',
'Training categories':'Mobile Device Forensics;Computer Forensics;Cloud Forensics;Digital Evidence;Advanced Data Recovery;Hardware Forensics;Vehicle Forensics;Video / Audio Forensics;Forensic Software Training;Cybercrime Investigations;Legal / Courtroom Training;Conference / Workshop;Other',
'Equipment categories':'Forensic Workstation;Laptop;Server / NAS;Evidence Storage;Forensic Acquisition Device;Write Blocker;Mobile Device Forensics;Advanced Hardware Recovery;RF Isolation / Faraday Equipment;Photography Equipment;Vehicle Forensics;Networking Equipment;Accessories / Adapters;Other',
'License types':'Annual subscription;Multi-year subscription;Perpetual license;Per-use license;Free / Open Source;Trial / Evaluation;Provided by external agency;Other',
'Testimony proceedings':'Preliminary hearing;Suppression hearing;Criminal trial;Grand jury;Federal court proceeding;Civil proceeding;Administrative proceeding;Deposition;Other',
'Delivery methods':'Agency-provided storage media;Lab-provided storage media;Approved secure electronic transfer;Department network storage;Printed report;Other'}
def protect_custody_history(conn):
    # Defense against accidental updates/deletes. A privileged database owner can still bypass these controls.
    if conn.dialect.name=='postgresql':
        conn.execute(text("CREATE OR REPLACE FUNCTION dfl_custody_append_only() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'Custody history is append-only'; END; $$"))
        for table in ('custody_transactions','custody_items'):
            conn.execute(text(f'DROP TRIGGER IF EXISTS dfl_custody_protect ON {table}'))
            conn.execute(text(f'CREATE TRIGGER dfl_custody_protect BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION dfl_custody_append_only()'))
    elif conn.dialect.name=='sqlite':
        for table in ('custody_transactions','custody_items'):
            for action in ('UPDATE','DELETE'):
                conn.execute(text(f"CREATE TRIGGER IF NOT EXISTS {table}_protect_{action.lower()} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT, 'Custody history is append-only'); END"))
    else:raise RuntimeError('Unsupported custody history database')

def migrate():
    # PostgreSQL DDL and version change share one transaction. Never downgrade automatically.
    with engine.begin() as conn:
        if conn.dialect.name=='postgresql':
            conn.execute(text('SELECT pg_advisory_xact_lock(672104302)'))
        elif conn.dialect.name == 'sqlite':
            conn.exec_driver_sql('BEGIN IMMEDIATE')
        exists=inspect(conn).has_table('schema_version')
        if not exists:
            if inspect(conn).get_table_names():
                raise RuntimeError('Unversioned nonempty database; refusing initialization')
            Base.metadata.create_all(conn)
            protect_custody_history(conn)
            with ORMSession(bind=conn) as db:
                db.add(SchemaVersion(version=17))
                db.add(ScopeTemplate(name=DEFAULT_NAME,version=DEFAULT_VERSION,definition=DEFAULT_DEFINITION))
                from app.checklists import additional_templates
                db.add_all(additional_templates())
                for domain,values in SEEDS.items():
                    db.add_all([Lookup(domain=domain,label=x) for x in values.split(';')])
                seed_directory(db)
                seed_grants(db)
                db.commit()
            return
        versions=conn.execute(select(SchemaVersion.version)).scalars().all()
        if versions==[1]:
            if inspect(conn).has_table('evidence_intake'):
                raise RuntimeError('Unexpected intake table on schema 1; manual review required')
            EvidenceIntake.__table__.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==1).values(version=2))
            versions=[2]
        if versions==[2]:
            if not inspect(conn).has_table('evidence_intake'):
                raise RuntimeError('Schema 2 intake table missing')
            for table in (EvidenceSubmission.__table__,SubmissionItem.__table__):
                if inspect(conn).has_table(table.name):raise RuntimeError('Unexpected submission table; manual review required')
                table.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==2).values(version=3))
            versions=[3]
        if versions==[3]:
            if not all(inspect(conn).has_table(t) for t in ('evidence_intake','evidence_submissions','submission_items')):
                raise RuntimeError('Schema 3 required table missing')
            for table in (CaseStorage.__table__,IntakeAttachment.__table__):
                if inspect(conn).has_table(table.name):raise RuntimeError('Unexpected storage table; manual review required')
                table.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==3).values(version=4))
            versions=[4]
        if versions==[4]:
            if not all(inspect(conn).has_table(t) for t in ('evidence_intake','evidence_submissions','submission_items','intake_attachments','case_storage')):raise RuntimeError('Schema 4 required table missing')
            for table in (CaseProfile.__table__,ScopeTemplate.__table__,ScopeReview.__table__):
                if inspect(conn).has_table(table.name):raise RuntimeError('Unexpected v0.3.3 table; manual review required')
                table.create(conn)
            conn.execute(ScopeTemplate.__table__.insert().values(name=DEFAULT_NAME,version=DEFAULT_VERSION,definition=DEFAULT_DEFINITION,active=True))
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==4).values(version=5))
            versions=[5]
        if versions==[5]:
            if not all(inspect(conn).has_table(t) for t in ('evidence_intake','evidence_submissions','submission_items','intake_attachments','case_storage','case_profiles','scope_templates','scope_reviews')):raise RuntimeError('Schema 5 required table missing')
            for table in (CustodyTransaction.__table__,CustodyItem.__table__):
                if inspect(conn).has_table(table.name):raise RuntimeError("Unexpected custody table; manual review required")
                table.create(conn)
            protect_custody_history(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==5).values(version=6))
            versions=[6]
        if versions not in ([6], [7], [8], [9], [10], [11], [12], [13], [14], [15], [16], [17]) or not all(inspect(conn).has_table(t) for t in ('evidence_intake','evidence_submissions','submission_items','intake_attachments','case_storage','case_profiles','scope_templates','scope_reviews','custody_transactions','custody_items')):
            raise RuntimeError('Unsupported or incomplete schema version')

        if versions == [6]:
            with ORMSession(bind=conn) as db:
                seed_directory(db)
                for row in db.scalars(select(Evidence)):
                    status = current_status(row.status)
                    if status != row.status:
                        db.add(Audit(action='workflow_status_migrated', object_type='evidence', object_id=row.id,
                                     detail={'case_id': row.case_id, 'previous': row.status, 'new': status}))
                        row.status = status
                settings = {item.label: item for item in db.scalars(select(Lookup).where(Lookup.domain == 'Evidence statuses'))}
                for label, item in settings.items():
                    item.active = label in STATUSES
                for label in STATUSES:
                    if label not in settings:
                        db.add(Lookup(domain='Evidence statuses', label=label))
                db.commit()
            for index in DIRECTORY_INDEXES:
                conn.execute(CreateIndex(index, if_not_exists=True))
            for table in (Acquisition.__table__, AcquisitionActivity.__table__, AcquisitionAttachment.__table__):
                table.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version == 6).values(version=7))
            versions = [7]

        if not all(inspect(conn).has_table(model.__tablename__) for model in (Acquisition, AcquisitionActivity, AcquisitionAttachment)):
            raise RuntimeError('Incomplete acquisition schema')

        phase_tables = (Examination.__table__, BenchNote.__table__, BenchNoteRevision.__table__)
        if versions == [7]:
            for table in phase_tables:
                table.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version == 7).values(version=8))
            versions = [8]
        elif not all(inspect(conn).has_table(table.name) for table in phase_tables):
            raise RuntimeError('Incomplete examination or Bench Notes schema')

        if versions == [8]:
            BenchNoteImage.__table__.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version == 8).values(version=9))
            versions=[9]
        elif not inspect(conn).has_table(BenchNoteImage.__tablename__):
            raise RuntimeError('Incomplete Bench Notes image schema')
        if versions == [9]:
            for table in (GrantCategory.__table__,GrantCaseType.__table__):
                if inspect(conn).has_table(table.name): raise RuntimeError('Unexpected grant configuration table')
                table.create(conn)
            with ORMSession(bind=conn) as db:
                seed_grants(db)
                db.commit()
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==9).values(version=10))
            versions=[10]
        elif not all(inspect(conn).has_table(t) for t in ('grant_categories','grant_case_types')):
            raise RuntimeError('Incomplete grant configuration schema')
        report_tables=(ForensicReport.__table__,ForensicReportItem.__table__,ForensicReportVersion.__table__,ForensicReportReview.__table__)
        if versions==[10]:
            for table in report_tables:
                if inspect(conn).has_table(table.name):raise RuntimeError('Unexpected FER table; manual review required')
                table.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==10).values(version=11))
            versions=[11]
        elif not all(inspect(conn).has_table(table.name) for table in report_tables):
            raise RuntimeError('Incomplete FER schema')
        if versions==[11]:
            for table in (ForensicReportContent.__table__,ForensicReportImage.__table__):
                if inspect(conn).has_table(table.name):raise RuntimeError('Unexpected FER content table; manual review required')
                table.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==11).values(version=12))
            versions=[12]
        elif not all(inspect(conn).has_table(table.name) for table in (ForensicReportContent.__table__,ForensicReportImage.__table__)):
            raise RuntimeError('Incomplete FER content schema')
        if versions==[12]:
            for table in (ForensicReportFinding.__table__,ForensicReportFindingImage.__table__,BenchNoteFerMark.__table__):
                if inspect(conn).has_table(table.name):raise RuntimeError('Unexpected FER finding table; manual review required')
                table.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==12).values(version=13))
        elif not all(inspect(conn).has_table(table.name) for table in (ForensicReportFinding.__table__,ForensicReportFindingImage.__table__,BenchNoteFerMark.__table__)):
            raise RuntimeError('Incomplete FER finding schema')

        publication = [t for t in Base.metadata.sorted_tables if t.name.startswith("publication_")]
        if conn.scalar(select(SchemaVersion.version)) == 13:
            if any(inspect(conn).has_table(t.name) for t in publication):
                raise RuntimeError("Unexpected publication tables on schema 13")
            for table in publication:
                table.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==13).values(version=14))
        if not all(inspect(conn).has_table(t.name) for t in publication):
            raise RuntimeError("Incomplete publication schema")

        from app.models import LabEntry, LabHistory, LabDocument
        tables = (LabEntry.__table__, LabHistory.__table__, LabDocument.__table__)
        if conn.scalar(select(SchemaVersion.version)) == 14:
            for table in tables:
                table.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==14).values(version=15))
        for table in tables:
            if not inspect(conn).has_table(table.name) or set(table.columns.keys()) != {c['name'] for c in inspect(conn).get_columns(table.name)}:
                raise RuntimeError('Incomplete lab administration schema')

        from app.models import OnlineResponse
        if conn.scalar(select(SchemaVersion.version))==15:
            OnlineResponse.__table__.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==15).values(version=16))
        if not inspect(conn).has_table('online_responses'):
            raise RuntimeError('Missing online intake register')
        from app.models import InboxNotice
        if conn.scalar(select(SchemaVersion.version))==16:
            InboxNotice.__table__.create(conn)
            conn.execute(SchemaVersion.__table__.update().where(SchemaVersion.version==16).values(version=17))
        if not inspect(conn).has_table('inbox_notices') or set(InboxNotice.__table__.columns.keys())!={c['name'] for c in inspect(conn).get_columns('inbox_notices')}:
            raise RuntimeError('Incomplete notification register')

def seed_grants(db):
    initial={'Child Exploitation':['Child Exploitation / CSAM'],'Human Trafficking':['Human Trafficking'],
             'Narcotics':['Narcotics'],'Firearms':[]}
    for name,labels in initial.items():
        cat=GrantCategory(name=name);db.add(cat);db.flush()
        for label in labels:
            case_type=db.scalar(select(Lookup).where(Lookup.domain=='Case types',Lookup.label==label))
            if case_type:db.add(GrantCaseType(category_id=cat.id,case_type_id=case_type.id))
