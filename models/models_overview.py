from extensions import db
from sqlalchemy.orm import deferred
from .models_permissions import now

DISCIPLINES = {
    'psychology': 'Psychologist',
    'psychiatry': 'Psychiatrist',
    'occupational_therapy': 'Occupational therapist',
    'social_work': 'Social worker',
    'general_practice': 'General practitioner',
    'nursing': 'Nurse',
}
FORMATS = {'individual': 'Individual consultation', 'group': 'Group session'}
DIAGNOSIS_STATUSES = ('active', 'resolved', 'entered_in_error')


def patient_link():
    return db.ForeignKeyConstraint(('patient_id', 'institution_id'), ('patients.id', 'patients.institution_id'))


class PatientOverview(db.Model):
    __tablename__ = 'patient_overviews'
    __table_args__ = (patient_link(),)
    patient_id = db.Column(db.Integer, primary_key=True)
    institution_id = db.Column(db.Integer, nullable=False)
    first_names = db.Column(db.String(120))
    surname = db.Column(db.String(120))
    preferred_name = db.Column(db.String(120))
    aid_scheme = db.Column(db.String(120))
    aid_plan = db.Column(db.String(120))
    aid_membership = db.Column(db.String(80))
    identification_value = deferred(db.Column(db.String(40)))


class DiagnosisReview(db.Model):
    __tablename__ = 'diagnosis_reviews'
    __table_args__ = (patient_link(), db.Index('ix_diagnosis_review_scope', 'institution_id', 'patient_id', 'record_id', 'id'),
                      db.CheckConstraint("status IN ('active','resolved','entered_in_error')"))
    id = db.Column(db.Integer, primary_key=True)
    patient_id = db.Column(db.Integer, nullable=False)
    institution_id = db.Column(db.Integer, nullable=False)
    record_id = db.Column(db.Integer, db.ForeignKey('clinical_records.id'), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    status = db.Column(db.String(20), nullable=False)
    release_text = db.Column(db.String(240))
    created_at = db.Column(db.DateTime, nullable=False, default=now)


class PractitionerDiscipline(db.Model):
    __tablename__ = 'practitioner_disciplines'
    __table_args__ = (patient_link(),)
    practitioner_id = db.Column(db.Integer, db.ForeignKey('external_practitioners.id'), primary_key=True)
    patient_id = db.Column(db.Integer, nullable=False)
    institution_id = db.Column(db.Integer, nullable=False)
    discipline = db.Column(db.String(32), nullable=False)


class AppointmentClassification(db.Model):
    __tablename__ = 'appointment_classifications'
    __table_args__ = (patient_link(),)
    appointment_id = db.Column(db.Integer, db.ForeignKey('appointments.id'), primary_key=True)
    patient_id = db.Column(db.Integer, nullable=False)
    institution_id = db.Column(db.Integer, nullable=False)
    discipline = db.Column(db.String(32), nullable=False)
    visit_format = db.Column(db.String(12), nullable=False)


class ExternalVisit(db.Model):
    __tablename__ = 'external_visits'
    __table_args__ = (
        patient_link(),
        db.Index('ix_external_visit_scope', 'institution_id', 'patient_id', 'starts_at'),
        db.CheckConstraint("status IN ('reported','scheduled','completed','cancelled','no_show')"),
        db.CheckConstraint("(source = 'patient_reported' AND status = 'reported') OR "
                           "(source = 'practice_confirmed' AND status <> 'reported')"),
    )
    id = db.Column(db.Integer, primary_key=True)
    patient_id = db.Column(db.Integer, nullable=False)
    institution_id = db.Column(db.Integer, nullable=False)
    practitioner_id = db.Column(db.Integer, db.ForeignKey('external_practitioners.id'), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    starts_at = db.Column(db.DateTime, nullable=False)
    visit_format = db.Column(db.String(12), nullable=False)
    status = db.Column(db.String(12), nullable=False)
    source = db.Column(db.String(24), nullable=False)
