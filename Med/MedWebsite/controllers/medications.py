from datetime import date
from uuid import uuid4
from flask import abort, g, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select
from access import accessible_patient, audit, audit_views, require_roles
from document_services import documents_query, downloadable_conditions
from extensions import db
from models.models_documents import PatientDocument
from models.models_medications import MEDICATION_STATUSES, MedicationRecord
from overview_services import scope
from medical_services import utcnow
from . import bp
from .overview import enabled, field, lock_patient, option


def medication_context(patient):
    items = list(db.session.scalars(select(MedicationRecord).where(*scope(MedicationRecord, patient))
                                   .order_by(MedicationRecord.version.desc(), MedicationRecord.id.desc())))
    current = {}
    for item in items:
        current.setdefault(item.series, item)
    prescriptions = select(PatientDocument).where(*scope(PatientDocument, patient),
        PatientDocument.category == 'prescription')
    accessible = documents_query(patient).where(PatientDocument.category == 'prescription', *downloadable_conditions())
    prescribable = list(db.session.scalars(accessible.order_by(PatientDocument.id.desc()))) if g.membership.role == 'dr' else []
    linked = {row.id: row for row in db.session.scalars(accessible.where(
        PatientDocument.id.in_({item.prescription_id for item in items if item.prescription_id})))}
    # A clinician may inspect version metadata in history after the file is superseded.
    old_versions = {row.id: row.version for row in db.session.scalars(prescriptions.where(
        PatientDocument.id.in_({item.prescription_id for item in items if item.prescription_id})))} if g.membership.role == 'dr' else {}
    if g.membership.role == 'patient':
        items = [item for item in items if item.status != 'entered_in_error'
                 and current[item.series].status != 'entered_in_error']
    current_rows = [item for item in current.values() if (
        g.membership.role != 'patient' or item.status != 'entered_in_error')]
    return dict(medication_current=current_rows, medication_history=items, prescription_links=linked,
                prescription_versions=old_versions, prescribable=prescribable)


@bp.get('/med/patients/<int:patient_id>/medications')
@require_roles('patient', 'dr', 'nurse', 'admin')
def medications(patient_id):
    enabled()
    patient = accessible_patient(patient_id, 'operational' if g.membership.role == 'patient' else 'medications')
    context = medication_context(patient)
    audit_views('medication_record', context['medication_history'])
    return render_template('medical/medications.html', patient=patient, **context)


def recorded_date(name):
    value = request.form.get(name, '')
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        abort(400)


@bp.post('/med/patients/<int:patient_id>/medications')
@require_roles('patient', 'dr')
def record_medication(patient_id):
    enabled()
    patient = accessible_patient(patient_id)
    lock_patient(patient)
    clinician = g.membership.role == 'dr'
    replaces = request.form.get('revision_id')
    prescription = request.form.get('prescription_id')
    if not clinician and (replaces or prescription):
        abort(403)
    series, version = uuid4().hex, 1
    if replaces:
        prior = db.session.scalar(select(MedicationRecord).where(*scope(MedicationRecord, patient),
            MedicationRecord.id == request.form.get('revision_id', type=int)))
        if prior is None:
            abort(404)
        if db.session.scalar(select(MedicationRecord.id).where(*scope(MedicationRecord, patient),
                MedicationRecord.series == prior.series, MedicationRecord.version > prior.version)):
            abort(409)
        series, version = prior.series, prior.version + 1
    prescription_id = None
    if prescription and replaces and prescription == str(prior.prescription_id):
        prescription_id = prior.prescription_id
    elif prescription:
        prescription_id = db.session.scalar(documents_query(patient).with_only_columns(PatientDocument.id).where(
            PatientDocument.id == request.form.get('prescription_id', type=int),
            PatientDocument.category == 'prescription', *downloadable_conditions()))
        if prescription_id is None:
            abort(404)
    starts_on, ends_on = recorded_date('starts_on'), recorded_date('ends_on')
    if starts_on and ends_on and starts_on > ends_on:
        abort(400)
    row = MedicationRecord(institution_id=patient.institution_id, patient_id=patient.id, actor_id=current_user.id,
        name=field('name', 160, True), strength=field('strength', 100), instructions=field('instructions', 1000),
        prescriber=field('prescriber', 160), starts_on=starts_on, ends_on=ends_on, series=series, version=version,
        source='clinician_confirmed' if clinician else 'patient_reported',
        status=option('status', MEDICATION_STATUSES[1:]) if clinician else 'reported',
        reconciled_at=utcnow() if clinician else None, prescription_id=prescription_id)
    db.session.add(row)
    db.session.flush()
    audit('reconcile_medication' if clinician else 'report_medication', 'medication_record', row.id)
    db.session.commit()
    return redirect(url_for('med.medications', patient_id=patient.id), code=303)
