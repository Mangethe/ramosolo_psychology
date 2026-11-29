import re
from datetime import timedelta

from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError

from extensions import db
from medical_services import TZ, utcnow
from models import AuditEvent, BookingRequest, IntakeCase, IntakeSubmission, Patient, User
from test_medical import as_user, env


def key(response):
    return re.search(rb'name="submission_key" value="([0-9a-f]+)"', response.data)[1].decode()


def local_future():
    from datetime import datetime
    return (datetime.now(TZ) + timedelta(days=3)).isoformat(timespec='minutes')[:16]


def enquiry_data(client):
    return dict(submission_key=key(client.get('/book')), full_name='Synthetic enquirer', email='intake@example.test',
                phone='0200000000', service_type='Individual therapy', preferred_at=local_future(), consent='on')


def enable(env):
    env[0].config.update(PATIENT_INTAKE_ENABLED=True, PUBLIC_INSTITUTION_ID=env[2][0].institution_id)


def test_guest_idempotence_rollback_and_no_account(env):
    enable(env)
    client = env[0].test_client()
    data = enquiry_data(client)
    count = db.session.scalar(select(func.count(User.id)))

    def fail(*_):
        raise IntegrityError('synthetic', None, RuntimeError('synthetic'))

    event.listen(IntakeCase, 'before_insert', fail)
    try:
        assert client.post('/book', data=data).status_code == 409
    finally:
        event.remove(IntakeCase, 'before_insert', fail)
    assert db.session.scalar(select(func.count(BookingRequest.id))) == 0
    assert db.session.scalar(select(func.count()).select_from(IntakeSubmission)) == 0

    assert client.post('/book', data=data).status_code == 302
    assert client.post('/book', data=data).status_code == 302
    assert client.post('/book', data={**data, 'phone': '0200000001'}).status_code == 409
    assert db.session.scalar(select(func.count(BookingRequest.id))) == 1
    assert db.session.scalar(select(IntakeCase)).status == 'enquiry'
    assert db.session.scalar(select(func.count(User.id))) == count


def test_duplicate_review_and_patient_creation_retries(env):
    enable(env)
    patient, other, foreign = env[2]
    patient.phone = '+27 (012) 345-6789'
    other.phone = foreign.phone = '+270123456789'
    db.session.commit()
    assistant = as_user(env, 'dr_assist')
    values = dict(name='Synthetic possible match', phone='+270123456789',
                  submission_key=key(assistant.get('/med/patients')))
    assert assistant.post('/med/patients', data=values).status_code == 302
    assert assistant.post('/med/patients', data=values).status_code == 302
    created = db.session.scalars(select(Patient).where(Patient.name == values['name'])).one()
    result = assistant.get(f'/med/patients/{created.id}/duplicate-review')
    assert patient.reference.encode() in result.data
    assert other.reference.encode() not in result.data and foreign.reference.encode() not in result.data
    assert assistant.get(f'/med/patients/{other.id}/duplicate-review').status_code == 404
    assert as_user(env, 'patient').get(f'/med/patients/{created.id}/duplicate-review').status_code == 403


def test_intake_owner_transitions_scope_and_stale_forms(env):
    enable(env)
    patient, other, foreign = env[2]
    guest = env[0].test_client()
    assert guest.post('/book', data=enquiry_data(guest)).status_code == 302
    enquiry = db.session.scalar(select(BookingRequest))
    address = f'/med/intake/{enquiry.id}'
    admin = as_user(env, 'admin')
    assistant = as_user(env, 'dr_assist')
    assert assistant.get(address).status_code == 404
    assert as_user(env, 'foreign').get(address).status_code == 404
    assert as_user(env, 'nurse').get(address).status_code == 403
    assert admin.get(address).status_code == 200
    assert db.session.scalar(select(IntakeCase)).version == 1
    due_at = local_future()
    assert admin.post(address, data=dict(version=1, status='assigned', due_at=due_at)).status_code == 400
    assert admin.post(address, data=dict(version=1, status='pending_information', due_at=due_at,
                                         owner_id=env[1]['dr_assist'].id)).status_code == 303
    assert assistant.get(address).status_code == 200
    assert assistant.post(address, data=dict(version=1, status='ready', due_at=due_at)).status_code == 409
    assert assistant.post(address, data=dict(version=2, status='ready', due_at=due_at)).status_code == 303
    for reference in (other.reference, foreign.reference):
        assert assistant.post(address, data=dict(version=3, status='assigned', due_at=due_at,
                                                 patient_reference=reference)).status_code in (400, 404)
    assert assistant.post(address, data=dict(version=3, status='assigned', due_at=due_at,
                                             patient_reference=patient.reference)).status_code == 303
    for appointment in env[3][1:]:
        assert assistant.post(address, data=dict(version=4, status='first_booked', due_at=due_at,
                                                 appointment_id=appointment.id)).status_code == 404
    assert assistant.post(address, data=dict(version=4, status='first_booked', due_at=due_at,
                                             appointment_id=env[3][0].id)).status_code == 303
    assert assistant.post(address, data=dict(version=5, status='closed')).status_code == 303
    assert b'No enquiries' in assistant.get('/med/intake').data
    assert enquiry.name.encode() in assistant.get('/med/intake?view=closed').data
    assert db.session.scalar(select(func.count()).select_from(AuditEvent)
                             .where(AuditEvent.action.like('intake_%'))) == 5
