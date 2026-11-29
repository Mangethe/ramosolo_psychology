from extensions import db


class ClinicalWorkflow(db.Model):
    __tablename__ = 'clinical_workflows'
    __table_args__ = (
        db.ForeignKeyConstraint(('patient_id', 'institution_id'), ('patients.id', 'patients.institution_id')),
        db.ForeignKeyConstraint(('author_id', 'institution_id'), ('memberships.user_id', 'memberships.institution_id')),
        db.CheckConstraint("kind IN ('diagnoses','clinical_notes','psychotherapy_notes')"),
        db.CheckConstraint('version > 0'),
        db.CheckConstraint("""(state = 'draft' AND content IS NOT NULL AND record_id IS NULL AND signed_at IS NULL)
            OR (state IN ('signed','amended') AND content IS NULL AND record_id IS NOT NULL AND signed_at IS NOT NULL)"""),
        db.CheckConstraint("state <> 'signed' OR parent_id IS NULL"),
        db.CheckConstraint("state <> 'amended' OR (parent_id IS NOT NULL AND length(trim(reason)) > 0)"),
        db.Index('ix_clinical_workflow_drafts', 'institution_id', 'author_id', 'state', 'patient_id'),
        db.Index('one_signed_amendment_per_record', 'parent_id', unique=True,
            sqlite_where=db.text('record_id IS NOT NULL'), postgresql_where=db.text('record_id IS NOT NULL')),
    )
    id = db.Column(db.Integer, primary_key=True)
    institution_id = db.Column(db.Integer, nullable=False)
    patient_id = db.Column(db.Integer, nullable=False)
    author_id = db.Column(db.Integer, nullable=False)
    kind = db.Column(db.String(40), nullable=False)
    encounter_at = db.Column(db.DateTime, nullable=False)
    signed_at = db.Column(db.DateTime)
    state = db.Column(db.String(12), nullable=False, default='draft')
    version = db.Column(db.Integer, nullable=False, default=1)
    content = db.Column(db.Text)
    reason = db.Column(db.String(1000), nullable=False, default='')
    parent_id = db.Column(db.Integer, db.ForeignKey('clinical_records.id'))
    record_id = db.Column(db.Integer, db.ForeignKey('clinical_records.id'), unique=True)
