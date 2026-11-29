"""Read-only links derived from the existing clinical and operational scopes."""
from flask import current_app, g, url_for
from flask_login import current_user
from sqlalchemy import func, select

from access import appointment_assignment, appointment_institution, patient_scope
from coordination_services import action_items
from extensions import db
from medical_services import utcnow
from models import Appointment, AppointmentProposal, ClinicalWorkflow, Membership, Patient


def next_actions():
    if not current_app.config['OWNED_FOLLOWUP_ENABLED']:
        return []
    role = g.membership.role
    active = [item for item in action_items() if item['status'] not in (
        'completed', 'closed', 'cancelled', 'declined', 'archived', 'superseded', 'resolved', 'obsolete', 'dismissed')]
    links = []

    def link(label, endpoint, **kwargs):
        links.append((label, url_for(endpoint, **kwargs)))

    if role == 'dr':
        if current_app.config['CLINICAL_INTEGRITY_ENABLED']:
            rows = db.session.execute(select(ClinicalWorkflow.patient_id, ClinicalWorkflow.kind, func.count())
                .where(ClinicalWorkflow.institution_id == g.membership.institution_id,
                       ClinicalWorkflow.author_id == current_user.id, ClinicalWorkflow.state == 'draft',
                       ClinicalWorkflow.patient_id.in_(patient_scope().with_only_columns(Patient.id)))
                .group_by(ClinicalWorkflow.patient_id, ClinicalWorkflow.kind)
                .order_by(ClinicalWorkflow.patient_id, ClinicalWorkflow.kind)).all()
            for patient_id, kind, count in rows:
                link(f'{count} unsigned records', 'med.clinical_records', patient_id=patient_id, kind=kind)
        for kind, label in (('review', 'Due care-plan reviews'), ('discharge', 'Discharge follow-ups'),
                            ('referral', 'Open referrals')):
            count = sum(item['type'] == kind and (kind != 'review' or 'Overdue' in item['reasons']
                        or 'Due soon' in item['reasons']) for item in active)
            link(f'{label} ({count})', 'med.my_actions', type=kind)
    elif role == 'nurse':
        link('Record an observation for an assigned patient', 'med.patients')
        for kind, label in (('discharge', 'Assigned discharge handovers'), ('review', 'Assigned care-plan reviews')):
            count = sum(item['type'] == kind for item in active)
            link(f'{label} ({count})', 'med.my_actions', type=kind)
    elif role == 'dr_assist':
        if current_app.config['PATIENT_INTAKE_ENABLED']:
            link('My intake enquiries', 'med.intake_queue')
        count = sum(item.get('scheduling_rule') == 'confirmation_due' or
                    (item['source'] == 'continuity' and item['action'] == 'Review unconfirmed booking')
                    for item in active)
        link(f'Unconfirmed booking follow-ups ({count})', 'med.my_actions', type='continuity')
        proposal_count = db.session.scalar(select(func.count(AppointmentProposal.id)).join(Appointment)
            .where(AppointmentProposal.institution_id == g.membership.institution_id,
                   AppointmentProposal.state == 'pending', AppointmentProposal.expires_at > utcnow(),
                   Appointment.patient_id.in_(patient_scope().with_only_columns(Patient.id)),
                   appointment_institution(g.membership.institution_id), appointment_assignment()))
        link(f'Pending reschedule proposals ({proposal_count})', 'med.calendar')
    elif role == 'admin':
        count = sum(bool(set(item['reasons']) & {'Unassigned', 'Missing due date', 'Owner unavailable',
                    'Overdue', 'Planning incomplete'}) for item in active)
        link(f'Operational exceptions ({count})', 'med.my_actions')
        suspended = db.session.scalar(select(func.count(Membership.id)).where(
            Membership.institution_id == g.membership.institution_id, Membership.enabled.is_(False)))
        link(f'Suspended memberships ({suspended})', 'admin.users')
        if current_app.config['PATIENT_INTAKE_ENABLED']:
            link('Intake administration', 'med.intake_queue')
    elif role == 'patient':
        link(f'My agreed actions ({len(active)})', 'med.my_agreed_actions')
        link('My appointments', 'med.appointments')
    return links
