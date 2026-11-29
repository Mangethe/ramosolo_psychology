from extensions import db


class IntakeCase(db.Model):
    __tablename__ = 'intake_cases'
    __table_args__ = (
        db.ForeignKeyConstraint(('request_id', 'institution_id'), ('booking_requests.id', 'booking_requests.institution_id')),
        db.ForeignKeyConstraint(('patient_id', 'institution_id'), ('patients.id', 'patients.institution_id')),
        db.ForeignKeyConstraint(('owner_id', 'institution_id'), ('memberships.user_id', 'memberships.institution_id')),
        db.CheckConstraint("status IN ('enquiry','pending_information','ready','assigned','first_booked','closed')"),
        db.CheckConstraint("status IN ('enquiry','closed') OR (owner_id IS NOT NULL AND due_at IS NOT NULL)"),
        db.CheckConstraint("status NOT IN ('assigned','first_booked') OR patient_id IS NOT NULL"),
        db.CheckConstraint("status <> 'first_booked' OR appointment_id IS NOT NULL"),
        db.CheckConstraint('appointment_id IS NULL OR patient_id IS NOT NULL'),
        db.CheckConstraint('version > 0'),
        db.Index('intake_cases_scope', 'institution_id', 'owner_id', 'status', 'due_at'),
    )
    request_id = db.Column(db.Integer, primary_key=True, autoincrement=False)
    institution_id = db.Column(db.Integer, nullable=False)
    owner_id = db.Column(db.Integer)
    due_at = db.Column(db.DateTime)
    patient_id = db.Column(db.Integer)
    appointment_id = db.Column(db.Integer, db.ForeignKey('appointments.id'))
    status = db.Column(db.String(24), nullable=False, default='enquiry')
    version = db.Column(db.Integer, nullable=False, default=1)


class IntakeSubmission(db.Model):
    __tablename__ = 'intake_submissions'
    institution_id = db.Column(db.Integer, db.ForeignKey('institutions.id'), primary_key=True)
    key = db.Column(db.String(64), primary_key=True)
    fingerprint = db.Column(db.String(64), nullable=False)
