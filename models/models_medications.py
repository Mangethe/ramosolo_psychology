from extensions import db
from .models_overview import patient_link
from .models_permissions import now

MEDICATION_STATUSES = ('reported', 'active', 'paused', 'ended', 'entered_in_error')


class MedicationRecord(db.Model):
    __tablename__ = 'medication_records'
    __table_args__ = (
        patient_link(),
        db.UniqueConstraint('series', 'version'),
        db.ForeignKeyConstraint(('prescription_id', 'patient_id', 'institution_id'),
                                ('patient_documents.id', 'patient_documents.patient_id', 'patient_documents.institution_id')),
        db.Index('ix_medication_scope', 'institution_id', 'patient_id', 'series', 'version'),
        db.CheckConstraint('version > 0 AND (ends_on IS NULL OR starts_on IS NULL OR ends_on >= starts_on)'),
        db.CheckConstraint("(source = 'patient_reported' AND status = 'reported' AND reconciled_at IS NULL) OR "
                           "(source = 'clinician_confirmed' AND status IN ('active','paused','ended','entered_in_error') "
                           "AND reconciled_at IS NOT NULL)"),
    )
    id = db.Column(db.Integer, primary_key=True)
    patient_id = db.Column(db.Integer, nullable=False)
    institution_id = db.Column(db.Integer, nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    series = db.Column(db.String(32), nullable=False)
    version = db.Column(db.Integer, nullable=False)
    name = db.Column(db.String(160), nullable=False)
    strength = db.Column(db.String(100))
    instructions = db.Column(db.String(1000))
    prescriber = db.Column(db.String(160))
    starts_on = db.Column(db.Date)
    ends_on = db.Column(db.Date)
    status = db.Column(db.String(20), nullable=False)
    source = db.Column(db.String(24), nullable=False)
    prescription_id = db.Column(db.Integer)
    reconciled_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, nullable=False, default=now)


class ResourceApproval(db.Model):
    __tablename__ = 'resource_approvals'
    __table_args__ = (db.UniqueConstraint('institution_id', 'resource_key'),)
    id = db.Column(db.Integer, primary_key=True)
    institution_id = db.Column(db.Integer, db.ForeignKey('institutions.id'), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    resource_key = db.Column(db.String(64), nullable=False)
    reviewed_on = db.Column(db.Date, nullable=False)
    approved = db.Column(db.Boolean, nullable=False)
