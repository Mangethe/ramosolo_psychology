from dataclasses import dataclass
from sqlalchemy import and_, func, or_, select
from access import appointment_assignment, appointment_institution
from extensions import db
from models import Admission, Appointment, ClinicalRecord, ClinicalWorkflow, ExternalPractitioner
from models.models_overview import AppointmentClassification, DiagnosisReview, ExternalVisit, PractitionerDiscipline


def scope(model, patient):
    return (model.institution_id == patient.institution_id, model.patient_id == patient.id)


def diagnosis_reviews(patient, released_only=False):
    reviews = select(func.max(DiagnosisReview.id)).where(*scope(DiagnosisReview, patient)).group_by(DiagnosisReview.record_id)
    superseded = select(ClinicalWorkflow.parent_id).where(*scope(ClinicalWorkflow, patient),
        ClinicalWorkflow.kind == 'diagnoses', ClinicalWorkflow.parent_id.is_not(None), ClinicalWorkflow.record_id.is_not(None))
    query = select(DiagnosisReview).join(ClinicalRecord, ClinicalRecord.id == DiagnosisReview.record_id).where(
        DiagnosisReview.id.in_(reviews), *scope(ClinicalRecord, patient), ClinicalRecord.kind == 'diagnoses',
        ClinicalRecord.id.not_in(superseded))
    if released_only:
        query = query.where(DiagnosisReview.release_text.is_not(None),
            func.length(func.trim(DiagnosisReview.release_text)) > 0,
            DiagnosisReview.status != 'entered_in_error')
    return list(db.session.scalars(query.order_by(DiagnosisReview.id.desc())))


def diagnosis_management(patient):
    """Return scoped diagnosis records and their review history for authorised staff views."""
    superseded = select(ClinicalWorkflow.parent_id).where(*scope(ClinicalWorkflow, patient),
        ClinicalWorkflow.kind == 'diagnoses', ClinicalWorkflow.parent_id.is_not(None),
        ClinicalWorkflow.record_id.is_not(None))
    records = list(db.session.scalars(select(ClinicalRecord).where(
        ClinicalRecord.institution_id == patient.institution_id,
        ClinicalRecord.patient_id == patient.id,
        ClinicalRecord.kind == 'diagnoses', ClinicalRecord.id.not_in(superseded)
    ).order_by(ClinicalRecord.id.desc())))
    history = {record.id: [] for record in records}
    if history:
        rows = db.session.scalars(select(DiagnosisReview).where(
            DiagnosisReview.institution_id == patient.institution_id,
            DiagnosisReview.patient_id == patient.id,
            DiagnosisReview.record_id.in_(history)).order_by(DiagnosisReview.record_id, DiagnosisReview.id))
        for row in rows:
            history[row.record_id].append(row)
    return records, history


def practitioners(patient):
    discipline = func.coalesce(PractitionerDiscipline.discipline, 'psychiatry')
    return list(db.session.execute(select(ExternalPractitioner, discipline).outerjoin(
        PractitionerDiscipline, and_(PractitionerDiscipline.practitioner_id == ExternalPractitioner.id,
                                      *scope(PractitionerDiscipline, patient))).where(
        *scope(ExternalPractitioner, patient)).order_by(ExternalPractitioner.name, ExternalPractitioner.id)))


@dataclass(frozen=True)
class Visit:
    starts_at: object
    visit_format: str
    source: str


def appointment_overview(patient, now, team):
    time_filter = lambda model: or_(
        and_(model.status == 'completed', model.starts_at <= now),
        and_(model.status == 'scheduled', model.starts_at >= now))
    internal = select(Appointment.starts_at, Appointment.status, AppointmentClassification.discipline,
        AppointmentClassification.visit_format).outerjoin(AppointmentClassification, and_(
        AppointmentClassification.appointment_id == Appointment.id, *scope(AppointmentClassification, patient))).where(
        Appointment.patient_id == patient.id, appointment_institution(patient.institution_id),
        appointment_assignment(), time_filter(Appointment)).order_by(Appointment.id)
    disciplines = {row.id: discipline for row, discipline in team}
    external = select(ExternalVisit).where(*scope(ExternalVisit, patient), ExternalVisit.practitioner_id.in_(disciplines))
    grouped = {}
    rows = [(start, status, discipline, form, 'Internal booking') for start, status, discipline, form in db.session.execute(internal)]
    rows += [(row.starts_at, row.status, disciplines[row.practitioner_id], row.visit_format, 'Practice-confirmed external visit')
             for row in db.session.scalars(external.where(ExternalVisit.source == 'practice_confirmed',
                                                         time_filter(ExternalVisit)).order_by(ExternalVisit.id))]
    for start, status, discipline, form, source in rows:
        options = grouped.setdefault(discipline, {})
        previous = options.get(status)
        if previous is None or (start > previous.starts_at if status == 'completed' else start < previous.starts_at):
            options[status] = Visit(start, form, source)
    for discipline in disciplines.values():
        grouped.setdefault(discipline, {})
    reports = list(db.session.scalars(external.where(ExternalVisit.source == 'patient_reported')
                                      .order_by(ExternalVisit.starts_at.desc(), ExternalVisit.id.desc()).limit(20)))
    return grouped, reports


def admissions(patient):
    return list(db.session.scalars(select(Admission).where(Admission.patient_id == patient.id)
                                   .order_by(Admission.admitted_at.desc(), Admission.id.desc())))
