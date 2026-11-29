from flask import abort, g, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError

from access import appointment_institution, audit, audit_views, patient_scope, require_roles
from extensions import db
from intake_services import duplicate_candidates, enabled
from medical_services import parse_local, utcnow
from models import Appointment, BookingRequest, IntakeCase, Membership, Patient, User
from . import bp


INTAKE_ROLES = ('admin', 'dr', 'dr_assist')
LABELS = {
    'enquiry': 'Enquiry', 'pending_information': 'Pending information',
    'ready': 'Ready for assignment', 'assigned': 'Assigned',
    'first_booked': 'First appointment booked', 'closed': 'Closed',
}
NEXT_ACTION = {
    'enquiry': 'Review enquiry', 'pending_information': 'Collect outstanding information',
    'ready': 'Link the verified patient', 'assigned': 'Schedule or link the first appointment',
    'first_booked': 'Review booking and close intake', 'closed': 'No further action',
}
TRANSITIONS = {
    'enquiry': ('pending_information', 'ready', 'closed'),
    'pending_information': ('ready', 'closed'),
    'ready': ('pending_information', 'assigned', 'closed'),
    'assigned': ('first_booked', 'closed'),
    'first_booked': ('assigned', 'closed'),
    'closed': (),
}


def scoped_enquiries():
    if not enabled():
        abort(404)
    query = select(BookingRequest, IntakeCase).outerjoin(IntakeCase, and_(
        IntakeCase.request_id == BookingRequest.id, IntakeCase.institution_id == BookingRequest.institution_id
    )).where(BookingRequest.institution_id == g.membership.institution_id)
    if g.membership.role != 'admin':
        query = query.where(IntakeCase.owner_id == current_user.id, or_(
            IntakeCase.patient_id.is_(None),
            IntakeCase.patient_id.in_(patient_scope().with_only_columns(Patient.id))))
    return query


def detail(request_id, lock=False):
    query = scoped_enquiries().where(BookingRequest.id == request_id)
    if lock:
        query = query.with_for_update(of=BookingRequest)
    result = db.session.execute(query).one_or_none()
    if result is None:
        abort(404)
    return result


def owners():
    return select(Membership).join(User, User.id == Membership.user_id).where(
        Membership.institution_id == g.membership.institution_id, Membership.role.in_(INTAKE_ROLES),
        Membership.enabled.is_(True), User.enabled.is_(True))


def patient_in_scope(identity):
    return db.session.scalar(patient_scope().where(Patient.id == identity))


def appointments(patient):
    return select(Appointment).where(Appointment.patient_id == patient.id,
                                    appointment_institution(patient.institution_id),
                                    Appointment.doctor_id == patient.doctor_id)


@bp.get('/med/intake')
@require_roles(*INTAKE_ROLES)
def intake_queue():
    query = scoped_enquiries()
    closed = request.args.get('view') == 'closed'
    query = query.where(IntakeCase.status == 'closed' if closed else
                        or_(IntakeCase.status.is_(None), IntakeCase.status != 'closed'))
    query = query.add_columns(User.name).outerjoin(User, User.id == IntakeCase.owner_id)
    rows = db.session.execute(query.order_by(IntakeCase.due_at.asc().nulls_last(), BookingRequest.id.desc())).all()
    audit_views('booking_request', [enquiry for enquiry, _, _ in rows])
    return render_template('medical/intake_queue.html', rows=rows, labels=LABELS,
                           next_actions=NEXT_ACTION, closed=closed)


@bp.get('/med/intake/<int:request_id>')
@require_roles(*INTAKE_ROLES)
def intake_detail(request_id):
    enquiry, case = detail(request_id)
    patient = patient_in_scope(case.patient_id) if case and case.patient_id else None
    state = case.status if case else 'enquiry'
    candidates = duplicate_candidates(enquiry.name, enquiry.email, enquiry.phone) if state in (
        'enquiry', 'pending_information', 'ready') else []
    slots = list(db.session.scalars(appointments(patient).where(
        Appointment.status == 'scheduled', Appointment.starts_at > utcnow()).order_by(Appointment.starts_at))) if (
        patient and state == 'assigned') else []
    booked = db.session.scalar(appointments(patient).where(Appointment.id == case.appointment_id)) if (
        patient and case.appointment_id) else None
    team = list(db.session.scalars(owners().order_by(User.name))) if g.membership.role == 'admin' else []
    audit('view', 'booking_request', enquiry.id)
    audit_views('patient_duplicate_candidate', candidates)
    return render_template('medical/intake_detail.html', enquiry=enquiry, case=case, patient=patient,
        candidates=candidates, slots=slots, booked=booked, team=team, state=state, labels=LABELS,
        transitions=TRANSITIONS[state])


@bp.post('/med/intake/<int:request_id>')
@require_roles(*INTAKE_ROLES)
def update_intake(request_id):
    enquiry, case = detail(request_id, lock=True)
    version = case.version if case else 0
    if version != request.form.get('version', type=int):
        abort(409)
    state = case.status if case else 'enquiry'
    target = request.form.get('status')
    if state == 'closed' or target not in (*TRANSITIONS[state], state):
        abort(400)

    owner_id = case.owner_id if case else None
    due_at = case.due_at if case else None
    if target != 'closed':
        if g.membership.role == 'admin':
            owner_id = request.form.get('owner_id', type=int)
        try:
            deadline = request.form.get('due_at', '')
            due_at = parse_local(deadline) if deadline else None
        except ValueError:
            abort(400)
        owner = db.session.scalar(owners().where(Membership.user_id == owner_id))
        if (owner_id and not owner) or (target != 'enquiry' and (not owner or not due_at)):
            abort(400)

    patient_id = case.patient_id if case else None
    appointment_id = case.appointment_id if case else None
    if state == 'ready' and target == 'assigned':
        reference = request.form.get('patient_reference', '').strip().upper()
        prefix = f'R{enquiry.institution_id}-P'
        suffix = reference.removeprefix(prefix)
        if reference == suffix or not suffix.isascii() or not suffix.isdecimal() or len(suffix) > 10:
            abort(400)
        patient_id = int(suffix)
        if not 0 < patient_id <= 2147483647:
            abort(400)
    patient = patient_in_scope(patient_id) if patient_id else None
    if patient_id and not patient:
        abort(404)
    if patient and target != 'closed' and owner:
        if owner.role == 'dr' and owner.user_id != patient.doctor_id:
            abort(400)
        if owner.role == 'dr_assist' and owner.supervising_doctor_id != patient.doctor_id:
            abort(400)
    if state == 'assigned' and target == 'first_booked':
        appointment_id = db.session.scalar(appointments(patient).with_only_columns(Appointment.id).where(
            Appointment.id == request.form.get('appointment_id', type=int),
            Appointment.status == 'scheduled', Appointment.starts_at > utcnow()).with_for_update())
        if not appointment_id:
            abort(404)
    if state == 'first_booked' and target == 'assigned':
        status = db.session.scalar(appointments(patient).with_only_columns(Appointment.status).where(
            Appointment.id == appointment_id).with_for_update())
        if status not in ('cancelled', 'expired'):
            abort(409)
        appointment_id = None

    values = dict(owner_id=owner_id, due_at=due_at, patient_id=patient_id,
                  appointment_id=appointment_id, status=target, version=version + 1)
    if case:
        changed = db.session.scalar(update(IntakeCase).where(IntakeCase.request_id == enquiry.id,
            IntakeCase.institution_id == enquiry.institution_id, IntakeCase.version == version)
            .values(**values).returning(IntakeCase.request_id))
        if changed is None:
            abort(409)
    else:
        db.session.add(IntakeCase(request_id=enquiry.id, institution_id=enquiry.institution_id, **values))
    audit(f'intake_{state}_to_{target}', 'booking_request', enquiry.id)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        abort(409)
    return redirect(url_for('med.intake_detail', request_id=request_id), code=303)


@bp.get('/med/patients/<int:patient_id>/duplicate-review')
@require_roles(*INTAKE_ROLES)
def duplicate_review(patient_id):
    patient = patient_in_scope(patient_id)
    if not patient:
        abort(404)
    candidates = duplicate_candidates(patient.name, patient.email, patient.phone, patient.id)
    audit('review_duplicate_candidates', 'patient', patient.id)
    audit_views('patient_duplicate_candidate', candidates)
    return render_template('medical/duplicate_review.html', patient=patient, candidates=candidates)
