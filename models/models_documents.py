from extensions import db
from .models_overview import patient_link
from .models_permissions import now

CATEGORIES = {
    'medical_report': 'Medical report',
    'chronic_application': 'Completed chronic application',
    'blank_aid_form': 'Blank medical-aid form',
    'identity_copy': 'Identity or passport copy',
    'medical_aid_card': 'Medical-aid card',
    'prescription': 'Prescription',
    'discharge_document': 'Discharge document',
    'referral': 'Referral',
    'educational_resource': 'Educational resource',
}
ADMIN_CATEGORIES = ('blank_aid_form', 'identity_copy', 'medical_aid_card')
COMPLETENESS_CATEGORIES = ('identity_copy', 'medical_aid_card')


class PatientDocument(db.Model):
    __tablename__ = 'patient_documents'
    __table_args__ = (
        patient_link(),
        db.UniqueConstraint('series', 'version'),
        db.UniqueConstraint('id', 'patient_id', 'institution_id', name='patient_document_scope_identity'),
        db.Index('ix_patient_document_scope', 'institution_id', 'patient_id', 'category', 'review_status'),
        db.CheckConstraint('version > 0 AND byte_size BETWEEN 1 AND 2097152'),
        db.CheckConstraint("category IN (" + ','.join(repr(category) for category in CATEGORIES) + ")"),
        db.CheckConstraint("mime IN ('application/pdf','image/png','image/jpeg')"),
        db.CheckConstraint("storage_status IN ('uploading','stored','failed')"),
        db.CheckConstraint("scan_status IN ('pending','clean','blocked')"),
        db.CheckConstraint("review_status IN ('pending','approved','rejected','superseded','revoked')"),
        db.CheckConstraint("(scan_status = 'pending' AND scan_engine IS NULL AND scanned_at IS NULL) OR "
                           "(scan_status <> 'pending' AND scan_engine IS NOT NULL AND scanned_at IS NOT NULL)"),
        db.CheckConstraint("NOT released OR (storage_status = 'stored' AND scan_status = 'clean' AND review_status = 'approved')"),
    )
    id = db.Column(db.Integer, primary_key=True)
    institution_id = db.Column(db.Integer, nullable=False)
    patient_id = db.Column(db.Integer, nullable=False)
    uploader_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    category = db.Column(db.String(32), nullable=False)
    title = db.Column(db.String(160), nullable=False)
    document_date = db.Column(db.Date, nullable=False)
    series = db.Column(db.String(32), nullable=False)
    version = db.Column(db.Integer, nullable=False)
    storage_key = db.Column(db.String(64), nullable=False, unique=True)
    mime = db.Column(db.String(32), nullable=False)
    byte_size = db.Column(db.Integer, nullable=False)
    checksum = db.Column(db.String(64), nullable=False)
    storage_status = db.Column(db.String(12), nullable=False, default='uploading')
    scan_status = db.Column(db.String(12), nullable=False, default='pending')
    scan_engine = db.Column(db.String(120))
    scanned_at = db.Column(db.DateTime)
    review_status = db.Column(db.String(12), nullable=False, default='pending')
    released = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=now)
