from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import String, Text, Boolean, Integer, DateTime, Date, ForeignKey, UniqueConstraint, CheckConstraint, Numeric, JSON, LargeBinary
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

def now(): return datetime.now(timezone.utc)
def uid(): return str(uuid4())
class Base(DeclarativeBase): pass
class User(Base):
    __tablename__='users'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    username: Mapped[str]=mapped_column(String(80),unique=True)
    password_hash: Mapped[str]=mapped_column(Text)
    first_name: Mapped[str]=mapped_column(String(100))
    last_name: Mapped[str]=mapped_column(String(100))
    rank: Mapped[str]=mapped_column(String(100))
    department: Mapped[str]=mapped_column(String(200))
    email: Mapped[str]=mapped_column(String(254))
    role: Mapped[str]=mapped_column(String(20),default='examiner')
    active: Mapped[bool]=mapped_column(Boolean,default=True)
    must_change: Mapped[bool]=mapped_column(Boolean,default=False)
    theme: Mapped[str]=mapped_column(String(10),default='dark')
    badge: Mapped[str|None]=mapped_column(String(40))
    lab_start: Mapped[datetime|None]=mapped_column(Date)
    created: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    __table_args__=(CheckConstraint("role IN ('manager','examiner')"),CheckConstraint("theme IN ('dark','light')"))
class Session(Base):
    __tablename__='sessions'
    token_hash: Mapped[str]=mapped_column(String(64),primary_key=True)
    user_id: Mapped[str]=mapped_column(ForeignKey('users.id'),index=True)
    csrf: Mapped[str]=mapped_column(String(64))
    last_seen: Mapped[datetime]=mapped_column(DateTime(timezone=True))
    created: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
class LoginThrottle(Base):
    __tablename__='login_throttle'
    key: Mapped[str]=mapped_column(String(64),primary_key=True)
    count: Mapped[int]=mapped_column(Integer,default=0)
    window: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
class Audit(Base):
    __tablename__='audit_events'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    actor_id: Mapped[str|None]=mapped_column(ForeignKey('users.id'))
    at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,index=True)
    action: Mapped[str]=mapped_column(String(80))
    object_type: Mapped[str]=mapped_column(String(50))
    object_id: Mapped[str|None]=mapped_column(String(100))
    detail: Mapped[dict]=mapped_column(JSON,default=dict)
class Lookup(Base):
    __tablename__='lookups'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    domain: Mapped[str]=mapped_column(String(80))
    label: Mapped[str]=mapped_column(String(200))
    active: Mapped[bool]=mapped_column(Boolean,default=True)
    __table_args__=(UniqueConstraint('domain','label'),)
class GrantCategory(Base):
    __tablename__='grant_categories'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    name: Mapped[str]=mapped_column(String(120),unique=True)
    active: Mapped[bool]=mapped_column(Boolean,default=True)
class GrantCaseType(Base):
    __tablename__='grant_case_types'
    category_id: Mapped[str]=mapped_column(ForeignKey('grant_categories.id'),primary_key=True)
    case_type_id: Mapped[str]=mapped_column(ForeignKey('lookups.id'),primary_key=True)
class ForensicReport(Base):
    __tablename__='forensic_reports'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    case_id: Mapped[str]=mapped_column(ForeignKey('cases.id'),index=True)
    author_id: Mapped[str]=mapped_column(ForeignKey('users.id'))
    title: Mapped[str]=mapped_column(String(200))
    status: Mapped[str]=mapped_column(String(30),default='Draft')
    created: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    updated: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    __table_args__=(CheckConstraint("status IN ('Draft','Awaiting QA','Corrections Required','Approved')"),)
class ForensicReportItem(Base):
    __tablename__='forensic_report_items'
    report_id: Mapped[str]=mapped_column(ForeignKey('forensic_reports.id'),primary_key=True)
    evidence_id: Mapped[str]=mapped_column(ForeignKey('evidence.id'),primary_key=True)
class ForensicReportVersion(Base):
    __tablename__='forensic_report_versions'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    report_id: Mapped[str]=mapped_column(ForeignKey('forensic_reports.id'),index=True)
    number: Mapped[int]=mapped_column(Integer)
    filename: Mapped[str]=mapped_column(String(200))
    sha256: Mapped[str]=mapped_column(String(64))
    size: Mapped[int]=mapped_column(Integer)
    content: Mapped[bytes]=mapped_column(LargeBinary,deferred=True)
    author_id: Mapped[str]=mapped_column(ForeignKey('users.id'))
    created: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    __table_args__=(UniqueConstraint('report_id','number'),CheckConstraint('number >= 1'),CheckConstraint('size > 0 AND size <= 20971520'))
class ForensicReportReview(Base):
    __tablename__='forensic_report_reviews'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    report_id: Mapped[str]=mapped_column(ForeignKey('forensic_reports.id'),index=True)
    version_id: Mapped[str]=mapped_column(ForeignKey('forensic_report_versions.id'))
    reviewer_id: Mapped[str]=mapped_column(ForeignKey('users.id'))
    decision: Mapped[str]=mapped_column(String(30))
    comments: Mapped[str|None]=mapped_column(Text)
    at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    __table_args__=(UniqueConstraint('version_id'),CheckConstraint("decision IN ('Approved','Corrections Required')"),)
class ForensicReportContent(Base):
    __tablename__='forensic_report_content'
    report_id: Mapped[str]=mapped_column(ForeignKey('forensic_reports.id'),primary_key=True)
    sections: Mapped[dict]=mapped_column(JSON,default=dict)
    revision: Mapped[int]=mapped_column(Integer,default=0)
    updated: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
class ForensicReportImage(Base):
    __tablename__='forensic_report_images'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    report_id: Mapped[str]=mapped_column(ForeignKey('forensic_reports.id'),index=True)
    evidence_id: Mapped[str]=mapped_column(ForeignKey('evidence.id'))
    caption: Mapped[str]=mapped_column(String(500))
    mime: Mapped[str]=mapped_column(String(30))
    sha256: Mapped[str]=mapped_column(String(64))
    content: Mapped[bytes]=mapped_column(LargeBinary,deferred=True)
    created: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
class ForensicReportFinding(Base):
    __tablename__='forensic_report_findings'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    report_id: Mapped[str]=mapped_column(ForeignKey('forensic_reports.id'),index=True)
    evidence_id: Mapped[str]=mapped_column(ForeignKey('evidence.id'))
    source_note_id: Mapped[str]=mapped_column(ForeignKey('bench_notes.id'))
    source_revision: Mapped[int]=mapped_column(Integer)
    source_text: Mapped[str]=mapped_column(Text)
    position: Mapped[int]=mapped_column(Integer)
    explanation: Mapped[str]=mapped_column(Text,default='')
    imported_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    __table_args__=(UniqueConstraint('report_id','source_note_id'),UniqueConstraint('report_id','position'),CheckConstraint('position >= 1'),)
class ForensicReportFindingImage(Base):
    __tablename__='forensic_report_finding_images'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    finding_id: Mapped[str]=mapped_column(ForeignKey('forensic_report_findings.id'),index=True)
    position: Mapped[int]=mapped_column(Integer)
    source_image_id: Mapped[str]=mapped_column(ForeignKey('bench_note_images.id'))
    filename: Mapped[str]=mapped_column(String(200))
    mime: Mapped[str]=mapped_column(String(20))
    sha256: Mapped[str]=mapped_column(String(64))
    content: Mapped[bytes]=mapped_column(LargeBinary,deferred=True)
    __table_args__=(UniqueConstraint('finding_id','position'),)
class BenchNoteFerMark(Base):
    __tablename__='bench_note_fer_marks'
    note_id: Mapped[str]=mapped_column(ForeignKey('bench_notes.id'),primary_key=True)
    marked_by: Mapped[str]=mapped_column(ForeignKey('users.id'))
    marked_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
class Agency(Base):
    __tablename__='agencies'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    name: Mapped[str]=mapped_column(String(200),unique=True)
    abbreviation: Mapped[str|None]=mapped_column(String(50))
    internal: Mapped[bool]=mapped_column(Boolean,default=False)
    active: Mapped[bool]=mapped_column(Boolean,default=True)
class Case(Base):
    __tablename__='cases'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    agency_id: Mapped[str]=mapped_column(ForeignKey('agencies.id'))
    incident_number: Mapped[str]=mapped_column(String(100))
    name: Mapped[str]=mapped_column(String(250))
    aoj: Mapped[str|None]=mapped_column(String(100))
    fpr: Mapped[str|None]=mapped_column(String(100),index=True)
    case_type_id: Mapped[str]=mapped_column(ForeignKey('lookups.id'))
    primary_examiner_id: Mapped[str]=mapped_column(ForeignKey('users.id'))
    received: Mapped[datetime]=mapped_column(DateTime(timezone=True))
    priority: Mapped[str]=mapped_column(String(20),default='Normal')
    status: Mapped[str]=mapped_column(String(30),default='Active')
    nas_folder: Mapped[str|None]=mapped_column(Text)
    admin_notes: Mapped[str|None]=mapped_column(Text)
    expected_completion: Mapped[datetime|None]=mapped_column(Date)
    __table_args__=(UniqueConstraint('agency_id','incident_number'),)
class Evidence(Base):
    __tablename__='evidence'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    case_id: Mapped[str]=mapped_column(ForeignKey('cases.id'),index=True)
    item_number: Mapped[str]=mapped_column(String(100))
    type_id: Mapped[str]=mapped_column(ForeignKey('lookups.id'))
    description: Mapped[str]=mapped_column(Text)
    examiner_id: Mapped[str]=mapped_column(ForeignKey('users.id'))
    received: Mapped[datetime]=mapped_column(DateTime(timezone=True))
    status: Mapped[str]=mapped_column(String(40),default='Receipt (lab intake)')
    rack_slot: Mapped[int|None]=mapped_column(Integer,unique=True)
    __table_args__=(UniqueConstraint('case_id','item_number'),CheckConstraint('rack_slot IS NULL OR rack_slot BETWEEN 1 AND 25'))
class Component(Base):
    __tablename__='components'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    evidence_id: Mapped[str]=mapped_column(ForeignKey('evidence.id'),index=True)
    sub_id: Mapped[str]=mapped_column(String(100))
    kind: Mapped[str]=mapped_column(String(40))
    designation: Mapped[str|None]=mapped_column(String(100))
    capacity: Mapped[float|None]=mapped_column(Numeric(18,3))
    unit: Mapped[str|None]=mapped_column(String(2))
    examined: Mapped[bool|None]=mapped_column(Boolean)
    __table_args__=(UniqueConstraint('evidence_id','sub_id'),CheckConstraint("capacity IS NULL OR capacity >= 0"),CheckConstraint("unit IS NULL OR unit IN ('GB','TB')"))
class SchemaVersion(Base):
    __tablename__='schema_version'
    version: Mapped[int]=mapped_column(Integer,primary_key=True)

class EvidenceIntake(Base):
    """Receipt metadata; custody events and actual files are separate future records."""
    __tablename__='evidence_intake'
    evidence_id: Mapped[str]=mapped_column(ForeignKey('evidence.id'),primary_key=True)
    receiver_id: Mapped[str]=mapped_column(ForeignKey('users.id'))
    service_id: Mapped[str]=mapped_column(ForeignKey('lookups.id'))
    physical: Mapped[bool]=mapped_column(Boolean)
    storage_id: Mapped[str|None]=mapped_column(ForeignKey('lookups.id'))
    power: Mapped[str|None]=mapped_column(String(30))
    condition: Mapped[str|None]=mapped_column(String(30))
    photographed: Mapped[str|None]=mapped_column(String(30))
    packaging_id: Mapped[str|None]=mapped_column(ForeignKey('lookups.id'))
    legal_process: Mapped[str]=mapped_column(String(50))
    legal_reference: Mapped[str|None]=mapped_column(Text)
    special_instructions: Mapped[str|None]=mapped_column(Text)
    intake_notes: Mapped[str|None]=mapped_column(Text)
    technical: Mapped[dict]=mapped_column(JSON,default=dict)
    created: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    updated: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    revision: Mapped[int]=mapped_column(Integer,default=1)
    __table_args__=(CheckConstraint('revision >= 1'),)

class EvidenceSubmission(Base):
    __tablename__='evidence_submissions'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    case_id: Mapped[str]=mapped_column(ForeignKey('cases.id'),index=True)
    created_by: Mapped[str]=mapped_column(ForeignKey('users.id'))
    common: Mapped[dict]=mapped_column(JSON,default=dict)
    state: Mapped[str]=mapped_column(String(20),default='Draft')
    revision: Mapped[int]=mapped_column(Integer,default=1)
    created: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    completed: Mapped[datetime|None]=mapped_column(DateTime(timezone=True))
    __table_args__=(CheckConstraint("state IN ('Draft','Completed','Cancelled')"),)

class SubmissionItem(Base):
    __tablename__='submission_items'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    submission_id: Mapped[str]=mapped_column(ForeignKey('evidence_submissions.id'),index=True)
    item_number: Mapped[str]=mapped_column(String(100))
    fields: Mapped[dict]=mapped_column(JSON,default=dict)
    evidence_id: Mapped[str|None]=mapped_column(ForeignKey('evidence.id'),unique=True)
    __table_args__=(UniqueConstraint('submission_id','item_number'),)

class IntakeAttachment(Base):
    __tablename__='intake_attachments'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    submission_id: Mapped[str]=mapped_column(ForeignKey('evidence_submissions.id'),index=True)
    item_id: Mapped[str|None]=mapped_column(ForeignKey('submission_items.id'),index=True)
    kind: Mapped[str]=mapped_column(String(20))
    description: Mapped[str]=mapped_column(String(200))
    source: Mapped[str]=mapped_column(String(30))
    original_name: Mapped[str]=mapped_column(String(200))
    media_type: Mapped[str]=mapped_column(String(50))
    sha256: Mapped[str]=mapped_column(String(64))
    size: Mapped[int]=mapped_column(Integer)
    relative_path: Mapped[str]=mapped_column(Text,unique=True)
    actor_id: Mapped[str]=mapped_column(ForeignKey('users.id'))
    created: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    __table_args__=(CheckConstraint("(kind='photo' AND item_id IS NOT NULL) OR (kind='document' AND item_id IS NULL)"),CheckConstraint('size > 0 AND size <= 20971520'))


class CaseStorage(Base):
    __tablename__="case_storage"
    case_id: Mapped[str]=mapped_column(ForeignKey("cases.id"),primary_key=True)
    relative_path: Mapped[str]=mapped_column(Text,unique=True)

class CaseProfile(Base):
    """Current investigative contact and incident metadata, independent of submitted records."""
    __tablename__='case_profiles'
    case_id: Mapped[str]=mapped_column(ForeignKey('cases.id'),primary_key=True)
    data: Mapped[dict]=mapped_column(JSON,default=dict)
    revision: Mapped[int]=mapped_column(Integer,default=1)
    updated_by: Mapped[str]=mapped_column(ForeignKey('users.id'))
    updated: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    __table_args__=(CheckConstraint('revision >= 1'),)

class ScopeTemplate(Base):
    """Versioned checklist; a template is never authority to examine evidence."""
    __tablename__='scope_templates'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    name: Mapped[str]=mapped_column(String(120))
    version: Mapped[int]=mapped_column(Integer)
    definition: Mapped[dict]=mapped_column(JSON)
    active: Mapped[bool]=mapped_column(Boolean,default=True)
    created: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    __table_args__=(UniqueConstraint('name','version'),CheckConstraint('version >= 1'),)

class ScopeReview(Base):
    """Append-only documented scope; applies to shared submission or individual item."""
    __tablename__='scope_reviews'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    submission_id: Mapped[str]=mapped_column(ForeignKey('evidence_submissions.id'),index=True)
    item_id: Mapped[str|None]=mapped_column(ForeignKey('submission_items.id'),index=True)
    target_key: Mapped[str]=mapped_column(String(36))
    version: Mapped[int]=mapped_column(Integer)
    template_id: Mapped[str]=mapped_column(ForeignKey('scope_templates.id'))
    state: Mapped[str]=mapped_column(String(30))
    data: Mapped[dict]=mapped_column(JSON)
    reviewer_id: Mapped[str]=mapped_column(ForeignKey('users.id'))
    created: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    __table_args__=(UniqueConstraint('submission_id','target_key','version'),CheckConstraint('version >= 1'),CheckConstraint("state IN ('Reviewed','Clarification Required')"),CheckConstraint("(item_id IS NULL AND target_key='shared') OR (item_id IS NOT NULL AND target_key=item_id)"))

class CustodyTransaction(Base):
    """Append-only application record; not an electronic signature."""
    __tablename__='custody_transactions'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    case_id: Mapped[str]=mapped_column(ForeignKey('cases.id'),index=True)
    actor_id: Mapped[str]=mapped_column(ForeignKey('users.id'))
    recorded_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    kind: Mapped[str]=mapped_column(String(40))
    details: Mapped[dict]=mapped_column(JSON)
    __table_args__=(CheckConstraint("kind IN ('receipt','baseline','move','exam','return','transfer','ack','correction')"),)

class CustodyItem(Base):
    __tablename__='custody_items'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    transaction_id: Mapped[str]=mapped_column(ForeignKey('custody_transactions.id'),index=True)
    evidence_id: Mapped[str]=mapped_column(ForeignKey('evidence.id'),index=True)
    sequence: Mapped[int]=mapped_column(Integer)
    previous_id: Mapped[str|None]=mapped_column(ForeignKey('custody_items.id'),unique=True)
    actual_at: Mapped[datetime]=mapped_column(DateTime(timezone=True))
    before: Mapped[dict]=mapped_column(JSON)
    after: Mapped[dict]=mapped_column(JSON)
    __table_args__=(UniqueConstraint('evidence_id','sequence'),UniqueConstraint('transaction_id','evidence_id'),CheckConstraint('sequence >= 1'))

class Acquisition(Base):
    __tablename__ = 'acquisitions'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    evidence_id: Mapped[str] = mapped_column(ForeignKey('evidence.id'), index=True)
    component_id: Mapped[str | None] = mapped_column(ForeignKey('components.id'))
    examiner_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    recorder_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    tool_id: Mapped[str] = mapped_column(ForeignKey('lookups.id'))
    type_id: Mapped[str] = mapped_column(ForeignKey('lookups.id'))
    tool_version: Mapped[str] = mapped_column(String(100))
    started: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[str] = mapped_column(String(25))
    details: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        CheckConstraint("result IN ('In progress','Successful','Partial','Failed')"),
        CheckConstraint("(result = 'In progress' AND completed IS NULL) OR (result <> 'In progress' AND completed IS NOT NULL AND completed >= started)"),
    )

class AcquisitionActivity(Base):
    __tablename__ = 'acquisition_activities'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    evidence_id: Mapped[str] = mapped_column(ForeignKey('evidence.id'), index=True)
    acquisition_id: Mapped[str | None] = mapped_column(ForeignKey('acquisitions.id'), index=True)
    recorder_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    examiner_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(30))
    details: Mapped[dict] = mapped_column(JSON)

class AcquisitionAttachment(Base):
    __tablename__ = 'acquisition_attachments'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    acquisition_id: Mapped[str] = mapped_column(ForeignKey('acquisitions.id'), index=True)
    recorder_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    category: Mapped[str] = mapped_column(String(40))
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    __table_args__ = (UniqueConstraint('acquisition_id', 'category', 'sha256'),)


class Examination(Base):
    __tablename__ = 'examinations'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    evidence_id: Mapped[str] = mapped_column(ForeignKey('evidence.id'), index=True)
    acquisition_id: Mapped[str | None] = mapped_column(ForeignKey('acquisitions.id'))
    component_id: Mapped[str | None] = mapped_column(ForeignKey('components.id'))
    examiner_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    recorder_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    tool: Mapped[str] = mapped_column(String(200))
    tool_version: Mapped[str] = mapped_column(String(100))
    additional_tools: Mapped[str | None] = mapped_column(Text)
    source_reason: Mapped[str | None] = mapped_column(Text)
    started: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str] = mapped_column(String(25))
    notes: Mapped[str | None] = mapped_column(Text)
    completion_notes: Mapped[str | None] = mapped_column(Text)
    completed_by: Mapped[str | None] = mapped_column(ForeignKey('users.id'))
    __table_args__ = (
        CheckConstraint("outcome IN ('In progress', 'Completed', 'Unable to complete', 'Cancelled')"),
        CheckConstraint("(outcome = 'In progress' AND completed IS NULL AND completed_by IS NULL) OR "
                        "(outcome <> 'In progress' AND completed IS NOT NULL AND completed >= started AND completed_by IS NOT NULL)"),
    )


class BenchNote(Base):
    __tablename__ = 'bench_notes'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    case_id: Mapped[str] = mapped_column(ForeignKey('cases.id'), index=True)
    evidence_id: Mapped[str | None] = mapped_column(ForeignKey('evidence.id'), index=True)
    author_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class BenchNoteRevision(Base):
    __tablename__ = 'bench_note_revisions'
    note_id: Mapped[str] = mapped_column(ForeignKey('bench_notes.id'), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    recorded: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    text: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)


class BenchNoteImage(Base):
    __tablename__ = 'bench_note_images'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    note_id: Mapped[str] = mapped_column(ForeignKey('bench_notes.id'), index=True)
    position: Mapped[int] = mapped_column(Integer)
    filename: Mapped[str] = mapped_column(String(200))
    media_type: Mapped[str] = mapped_column(String(20))
    sha256: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    __table_args__ = (
        UniqueConstraint('note_id', 'position'),
        CheckConstraint('position BETWEEN 1 AND 6'),
        CheckConstraint("media_type IN ('image/jpeg', 'image/png')"),
    )

class ProfileRevision(Base):
    __tablename__='publication_profiles'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    user_id: Mapped[str]=mapped_column(ForeignKey('users.id'),index=True)
    at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    fields: Mapped[dict]=mapped_column(JSON)
    cv: Mapped[bytes|None]=mapped_column(LargeBinary,deferred=True)
    digest: Mapped[str|None]=mapped_column(String(64))

class Publication(Base):
    __tablename__='publication_drafts'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    author_id: Mapped[str]=mapped_column(ForeignKey('users.id'))
    case_id: Mapped[str]=mapped_column(ForeignKey('cases.id'),index=True)
    kind: Mapped[str]=mapped_column(String(4))
    title: Mapped[str]=mapped_column(String(200))
    scope: Mapped[list]=mapped_column(JSON)
    data: Mapped[dict]=mapped_column(JSON,default=dict)
    status: Mapped[str]=mapped_column(String(32),default='Draft')
    revision: Mapped[int]=mapped_column(Integer,default=1)
    __mapper_args__={'version_id_col':revision}

class Illustration(Base):
    __tablename__='publication_images'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    report_id: Mapped[str]=mapped_column(ForeignKey('publication_drafts.id'),index=True)
    evidence_id: Mapped[str]=mapped_column(ForeignKey('evidence.id'))
    digest: Mapped[str]=mapped_column(String(64))
    content: Mapped[bytes]=mapped_column(LargeBinary,deferred=True)

class Edition(Base):
    __tablename__='publication_editions'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    report_id: Mapped[str]=mapped_column(ForeignKey('publication_drafts.id'),index=True)
    revision: Mapped[int]=mapped_column(Integer)
    at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    variant: Mapped[str]=mapped_column(String(16))
    snapshot: Mapped[dict]=mapped_column(JSON)
    digest: Mapped[str]=mapped_column(String(64))
    pdf: Mapped[bytes]=mapped_column(LargeBinary,deferred=True)
    word: Mapped[bytes|None]=mapped_column(LargeBinary,deferred=True)
    word_digest: Mapped[str|None]=mapped_column(String(64))
    __table_args__=(UniqueConstraint('report_id','revision','variant'),)


class LabEntry(Base):
    __tablename__ = 'lab_entries'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    kind: Mapped[str] = mapped_column(String(24), index=True)
    owner: Mapped[str] = mapped_column(ForeignKey('users.id'))
    parent: Mapped[str|None] = mapped_column(ForeignKey('lab_entries.id'))
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    data: Mapped[dict] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    __mapper_args__ = {'version_id_col': revision}

class LabHistory(Base):
    __tablename__ = 'lab_history'
    entry: Mapped[str] = mapped_column(ForeignKey('lab_entries.id'),primary_key=True)
    revision: Mapped[int] = mapped_column(Integer,primary_key=True)
    actor: Mapped[str] = mapped_column(ForeignKey('users.id'))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True),default=now)
    snapshot: Mapped[dict] = mapped_column(JSON)

class LabDocument(Base):
    __tablename__ = 'lab_documents'
    id: Mapped[str] = mapped_column(String(36),primary_key=True,default=uid)
    entry: Mapped[str] = mapped_column(ForeignKey('lab_entries.id'),index=True)
    revision: Mapped[int] = mapped_column(Integer)
    actor: Mapped[str] = mapped_column(ForeignKey('users.id'))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True),default=now)
    title: Mapped[str] = mapped_column(String(120))
    sha256: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary,deferred=True)
    __table_args__=(UniqueConstraint('entry','sha256'),)

class OnlineResponse(Base):
    __tablename__='online_responses'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    source: Mapped[str]=mapped_column(String(100))
    response_id: Mapped[str]=mapped_column(String(100))
    original: Mapped[dict]=mapped_column(JSON)
    file_hash: Mapped[str]=mapped_column(String(64))
    imported_by: Mapped[str]=mapped_column(ForeignKey('users.id'))
    imported: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    case_id: Mapped[str|None]=mapped_column(ForeignKey('cases.id'),unique=True)
    __table_args__=(UniqueConstraint('source','response_id'),)
    revision: Mapped[int]=mapped_column(Integer,nullable=False)
    __mapper_args__={'version_id_col':revision}

class InboxNotice(Base):
    __tablename__='inbox_notices'
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    recipient_id: Mapped[str]=mapped_column(ForeignKey('users.id'),index=True)
    actor_id: Mapped[str]=mapped_column(ForeignKey('users.id'))
    case_id: Mapped[str]=mapped_column(ForeignKey('cases.id'))
    evidence_id: Mapped[str|None]=mapped_column(ForeignKey('evidence.id'))
    report_id: Mapped[str|None]=mapped_column(ForeignKey('publication_drafts.id'))
    title: Mapped[str]=mapped_column(String(100))
    reason: Mapped[str|None]=mapped_column(Text)
    handoff: Mapped[str|None]=mapped_column(Text)
    created: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    read_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True))
