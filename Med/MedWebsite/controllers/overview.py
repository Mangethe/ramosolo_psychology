from flask import abort, current_app, g, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import func, select
from extensions import db
from access import accessible_patient, appointment_institution, audit, can_patient, patient_scope, require_roles
from medical_services import parse_local, utcnow
from models import Appointment, CareAssignment, ClinicalRecord, Membership, Patient, User
from models.models_overview import (AppointmentClassification, DIAGNOSIS_STATUSES, DISCIPLINES, FORMATS,
    DiagnosisReview, ExternalVisit, PatientOverview, PractitionerDiscipline)
from overview_services import (admissions, appointment_overview, diagnosis_management,
    diagnosis_reviews, practitioners, scope)
from . import bp


def enabled():
    if not current_app.config['PATIENT_OVERVIEW_ENABLED']:
        abort(404)


def field(name, limit, required=False):
    value = request.form.get(name, '').strip()
    if len(value) > limit or (required and not value):
        abort(400)
    return value or None


def option(name, allowed):
    value = request.form.get(name)
    if value not in allowed:
        abort(400)
    return value


def lock_patient(patient):
    locked = db.session.scalar(patient_scope().with_only_columns(Patient.id).where(
        Patient.id == patient.id).with_for_update())
    if locked is None:
        abort(404)


def commit_to_overview(patient, action, resource, resource_id):
    audit(action, resource, resource_id)
    db.session.commit()
    return redirect(url_for('med.overview', patient_id=patient.id), code=303)


def overview_context(patient):
    role = g.membership.role
    profile = db.session.scalar(select(PatientOverview).where(*scope(PatientOverview, patient)))
    team = practitioners(patient) if role in ('patient', 'dr', 'dr_assist') or can_patient(patient.id, 'external_practitioners') else []
    visits, reports = appointment_overview(patient, utcnow(), team)
    assigned_nurses = list(db.session.scalars(select(User)
        .join(CareAssignment, CareAssignment.nurse_id == User.id)
        .join(Membership, Membership.user_id == User.id)
        .where(CareAssignment.patient_id == patient.id, Membership.institution_id == patient.institution_id,
               Membership.enabled.is_(True), Membership.role == 'nurse', User.enabled.is_(True))
        .order_by(User.name, User.id)))
    admission_rows = admissions(patient) if role != 'dr_assist' else []
    diagnoses = diagnosis_reviews(patient, released_only=role == 'patient') if (
        role == 'patient' or can_patient(patient.id, 'diagnoses')) else None
    diagnosis_records = None
    diagnosis_review_history = {}
    if role != 'patient' and can_patient(patient.id, 'diagnoses'):
        diagnosis_records, diagnosis_review_history = diagnosis_management(patient)
    return dict(profile=profile, team=team, visits=visits, reports=reports, disciplines=DISCIPLINES,
        assigned_nurses=assigned_nurses, team_names={row.id: row.name for row, _ in team},
        formats=FORMATS, diagnoses=diagnoses, admission_rows=admission_rows,
        diagnosis_records=diagnosis_records, diagnosis_review_history=diagnosis_review_history,
        current_admission=next((row for row in admission_rows if row.discharged_at is None), None),
        past_admission=next((row for row in admission_rows if row.discharged_at is not None), None))


@bp.get('/med/patients/<int:patient_id>/overview')
@require_roles('patient', 'dr', 'dr_assist', 'nurse', 'admin')
def overview(patient_id):
    if not current_app.config['PATIENT_OVERVIEW_ENABLED']:
        accessible_patient(patient_id)
        return render_template('medical/overview_disabled.html')
    enabled()
    patient = accessible_patient(patient_id)
    context = overview_context(patient)
    if g.membership.role in ('dr', 'admin', 'dr_assist'):
        context['id_suffix'] = db.session.scalar(select(func.substr(
            PatientOverview.identification_value, func.length(PatientOverview.identification_value) - 3, 4))
            .where(*scope(PatientOverview, patient)))
    if g.membership.role == 'dr':
        context['external_bookings'] = list(db.session.scalars(select(ExternalVisit).where(*scope(ExternalVisit, patient),
            ExternalVisit.source == 'practice_confirmed', ExternalVisit.practitioner_id.in_(context['team_names']))
            .order_by(ExternalVisit.starts_at.desc(), ExternalVisit.id.desc()).limit(30)))
        context['internal'] = list(db.session.scalars(select(Appointment).where(Appointment.patient_id == patient.id,
            appointment_institution(patient.institution_id), Appointment.doctor_id == current_user.id)
            .order_by(Appointment.starts_at.desc()).limit(30)))
    audit('view_sensitive', 'patient_overview', patient.id)
    db.session.commit()
    return render_template('medical/overview.html', patient=patient, **context)


@bp.post('/med/patients/<int:patient_id>/overview/identification')
@require_roles('dr', 'admin', 'dr_assist')
def view_identification(patient_id):
    enabled()
    patient = accessible_patient(patient_id, 'identification')
    value = db.session.scalar(select(PatientOverview.identification_value).where(*scope(PatientOverview, patient)))
    if value is None:
        abort(404)
    audit('view_full_identification', 'patient', patient.id)
    db.session.commit()
    return render_template('medical/identification.html', patient=patient, value=value)


@bp.post('/med/patients/<int:patient_id>/overview/identification/update')
@require_roles('dr')
def update_identification(patient_id):
    enabled()
    patient = accessible_patient(patient_id)
    value = field('identification_value', 40, required=True)
    if len(value) < 5:
        abort(400)
    lock_patient(patient)
    profile = db.session.scalar(select(PatientOverview).where(*scope(PatientOverview, patient)))
    if profile is None:
        profile = PatientOverview(patient_id=patient.id, institution_id=patient.institution_id)
        db.session.add(profile)
    profile.identification_value = value
    return commit_to_overview(patient, 'update_identification', 'patient', patient.id)


@bp.post('/med/patients/<int:patient_id>/overview/profile')
@require_roles('dr', 'dr_assist', 'admin')
def update_profile(patient_id):
    enabled()
    patient = accessible_patient(patient_id)
    lock_patient(patient)
    profile = db.session.scalar(select(PatientOverview).where(*scope(PatientOverview, patient)))
    if profile is None:
        profile = PatientOverview(patient_id=patient.id, institution_id=patient.institution_id)
        db.session.add(profile)
    for name in ('first_names', 'surname', 'preferred_name', 'aid_scheme', 'aid_plan', 'aid_membership'):
        setattr(profile, name, field(name, 80 if name == 'aid_membership' else 120))
    return commit_to_overview(patient, 'update_profile', 'patient', patient.id)


@bp.post('/med/patients/<int:patient_id>/overview/diagnoses/<int:record_id>')
@require_roles('dr')
def review_diagnosis(patient_id, record_id):
    enabled()
    patient = accessible_patient(patient_id, 'diagnoses')
    lock_patient(patient)
    record = db.session.scalar(select(ClinicalRecord.id).where(*scope(ClinicalRecord, patient),
        ClinicalRecord.id == record_id, ClinicalRecord.kind == 'diagnoses'))
    if record is None:
        abort(404)
    status = option('status', DIAGNOSIS_STATUSES)
    action = option('action', ('withhold', 'release'))
    if action == 'release' and status == 'entered_in_error':
        abort(400)
    release_text = field('release_text', 240, required=True) if action == 'release' else None
    review = DiagnosisReview(patient_id=patient.id, institution_id=patient.institution_id,
        record_id=record, actor_id=current_user.id, status=status, release_text=release_text)
    db.session.add(review)
    db.session.flush()
    return commit_to_overview(patient, action + '_diagnosis', 'diagnosis_review', review.id)


@bp.post('/med/patients/<int:patient_id>/overview/classify')
@require_roles('dr')
def classify_appointment(patient_id):
    enabled()
    patient = accessible_patient(patient_id)
    lock_patient(patient)
    appointment = db.session.scalar(select(Appointment).where(Appointment.patient_id == patient.id,
        appointment_institution(patient.institution_id), Appointment.doctor_id == current_user.id,
        Appointment.id == request.form.get('appointment_id', type=int)))
    if appointment is None:
        abort(404)
    row = db.session.scalar(select(AppointmentClassification).where(*scope(AppointmentClassification, patient),
        AppointmentClassification.appointment_id == appointment.id))
    if row is None:
        row = AppointmentClassification(patient_id=patient.id, institution_id=patient.institution_id,
                                        appointment_id=appointment.id)
        db.session.add(row)
    row.discipline = option('discipline', DISCIPLINES)
    row.visit_format = option('visit_format', FORMATS)
    return commit_to_overview(patient, 'classify_appointment', 'appointment', appointment.id)


@bp.post('/med/patients/<int:patient_id>/overview/external-visit')
@require_roles('dr', 'patient')
def record_external_visit(patient_id):
    enabled()
    patient = accessible_patient(patient_id)
    team = {row.id for row, _ in practitioners(patient)}
    practitioner_id = request.form.get('practitioner_id', type=int)
    if practitioner_id not in team:
        abort(404)
    try:
        starts_at = parse_local(request.form.get('starts_at', ''))
    except (ValueError, TypeError):
        abort(400)
    source = option('source', ('patient_reported', 'practice_confirmed')) if g.membership.role == 'dr' else 'patient_reported'
    status = option('status', ('scheduled', 'completed', 'cancelled', 'no_show')) if source == 'practice_confirmed' else 'reported'
    if status == 'completed' and starts_at > utcnow():
        abort(400)
    visit_id = request.form.get('visit_id', type=int)
    if visit_id is not None:
        if source != 'practice_confirmed':
            abort(403)
        row = db.session.scalar(select(ExternalVisit).where(*scope(ExternalVisit, patient),
            ExternalVisit.id == visit_id, ExternalVisit.practitioner_id == practitioner_id,
            ExternalVisit.source == source).with_for_update())
        if row is None:
            abort(404)
    else:
        row = ExternalVisit(patient_id=patient.id, institution_id=patient.institution_id, practitioner_id=practitioner_id,
                            source=source)
        db.session.add(row)
    row.actor_id = current_user.id
    row.starts_at = starts_at
    row.visit_format = option('visit_format', FORMATS)
    row.status = status
    db.session.flush()
    return commit_to_overview(patient, 'record_external_visit', 'external_visit', row.id)
