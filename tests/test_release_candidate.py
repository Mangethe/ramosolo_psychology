import re

import pytest
from sqlalchemy import inspect, select

from extensions import db
from models import BookingRequest, ClinicalRecord, ClinicalWorkflow, IntakeCase, IntakeSubmission
from test_intake import local_future
from test_medical import env


@pytest.fixture
def inactive_release(monkeypatch, request):
    for setting in ('PATIENT_INTAKE_ENABLED', 'CLINICAL_INTEGRITY_ENABLED', 'OWNED_FOLLOWUP_ENABLED',
                    'PUBLIC_INSTITUTION_ID', 'BOOKING_TERMS_JSON', 'BOOKING_TERMS_APPROVED_SHA256',
                    'AUTH_SSO_ENABLED', 'APPOINTMENT_EMAIL_ENABLED'):
        monkeypatch.delenv(setting, raising=False)
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED', '1')
    fixture = request.getfixturevalue('env')
    fixture[0].config['WTF_CSRF_ENABLED'] = True
    return fixture


def csrf(page):
    assert page.status_code == 200
    return re.search(rb'name="csrf_token"[^>]*value="([^"]+)"', page.data)[1].decode()


def login(app, role):
    client = app.test_client()
    response = client.post('/auth/login', data={
        'csrf_token': csrf(client.get('/auth/login')), 'email': f'{role}@example.test',
        'password': 'Testing-password-123',
    })
    assert response.status_code == 302
    return client


@pytest.mark.parametrize('retained_tables', [(), (IntakeSubmission,), (ClinicalWorkflow, IntakeCase)])
def test_flags_off_with_partial_schema(inactive_release, retained_tables):
    app, _, patients, _, _ = inactive_release
    assert not any(app.config[key] for key in (
        'PATIENT_INTAKE_ENABLED', 'CLINICAL_INTEGRITY_ENABLED', 'OWNED_FOLLOWUP_ENABLED',
        'PUBLIC_INSTITUTION_ID', 'BOOKING_TERMS', 'AUTH_SSO_ENABLED', 'APPOINTMENT_EMAIL_ENABLED'))
    for model in (ClinicalWorkflow, IntakeCase, IntakeSubmission):
        if model not in retained_tables:
            model.__table__.drop(db.engine)
    extension_tables = {model.__tablename__ for model in (ClinicalWorkflow, IntakeCase, IntakeSubmission)}
    assert set(inspect(db.engine).get_table_names()) & extension_tables == {
        model.__tablename__ for model in retained_tables}

    guest = app.test_client()
    page = guest.get('/book')
    assert b'name="submission_key"' not in page.data
    booking = dict(full_name='Synthetic release enquiry', email='release@example.test',
                   phone='0200000000', service_type='Individual therapy',
                   preferred_at=local_future(), consent='on')
    assert guest.post('/book', data=booking).status_code == 400
    assert guest.post('/book', data={**booking, 'csrf_token': csrf(page)}).status_code == 302
    assert b'Request received.' in guest.get('/book').data
    enquiry = db.session.scalars(select(BookingRequest)).one()
    assert enquiry.institution_id == patients[0].institution_id

    for role in ('dr', 'nurse', 'dr_assist', 'admin', 'patient'):
        client = login(app, role)
        dashboard = client.get('/med')
        assert dashboard.status_code == 200
        assert b'dashboard-next-actions' not in dashboard.data
        assert b'FOREIGN PRIVATE PATIENT' not in dashboard.data
        if role == 'admin':
            queue = client.get('/admin/requests')
            assert enquiry.name.encode() in queue.data
            assert client.post(f'/admin/requests/{enquiry.id}/review',
                               data={'csrf_token': csrf(queue)}).status_code == 302
            assert enquiry.status == 'reviewed'
            assert client.get('/med/intake').status_code == 404
        if role == 'dr':
            records = f'/med/patients/{patients[0].id}/records/clinical_notes'
            assert client.post(records, data={'csrf_token': csrf(client.get(records)),
                               'clinician_confirmed': 'on', 'content': 'Synthetic legacy note'}).status_code == 302
            assert db.session.scalars(select(ClinicalRecord)).one().content == 'Synthetic legacy note'


def test_intake_with_missing_public_institution_fails_without_writing(inactive_release):
    app, _, patients, _, _ = inactive_release
    app.config['PATIENT_INTAKE_ENABLED'] = True
    client = app.test_client()
    page = client.get('/book')
    key = re.search(rb'name="submission_key" value="([^"]+)"', page.data)[1].decode()
    fields = dict(csrf_token=csrf(page), submission_key=key, full_name='Synthetic enquirer',
                  email='release@example.test', phone='0200000000', preferred_at=local_future(),
                  service_type='Individual therapy', consent='on')
    assert client.post('/book', data=fields).status_code == 302
    assert b'Online requests are not configured yet' in client.get('/book').data
    for model in (BookingRequest, IntakeCase, IntakeSubmission):
        assert db.session.scalar(select(model)) is None
    app.config['PUBLIC_INSTITUTION_ID'] = patients[0].institution_id
    assert client.post('/book', data=fields).status_code == 302
    assert db.session.scalars(select(IntakeCase)).one().institution_id == patients[0].institution_id
