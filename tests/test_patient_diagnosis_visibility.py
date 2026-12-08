import re

import pytest
from sqlalchemy import select

from extensions import db
from models import Appointment, AuditEvent, ClinicalRecord, PatientPermission
from models.models_overview import DiagnosisReview
from test_medical import as_user, env
from test_permissions import grant, write_record


@pytest.fixture
def overview(env):
    env[0].config['PATIENT_OVERVIEW_ENABLED'] = True
    return env


def profile_path(env, patient=None):
    return f"/med/patients/{(patient or env[2][0]).id}"


def overview_path(env, patient=None):
    return profile_path(env, patient) + '/overview'


def test_doctor_profile_shows_diagnosis_review_controls_and_history(overview):
    target = write_record(overview, content='SYNTHETIC PRIVATE DIAGNOSIS')
    dr = as_user(overview, 'dr')
    page = dr.get(profile_path(overview))
    assert page.status_code == 200
    assert b'Diagnoses' in page.data
    assert b'SYNTHETIC PRIVATE DIAGNOSIS' in page.data
    assert b'Patient visibility:</strong> Withheld' in page.data
    assert b'Release approved wording' in page.data
    assert b'Withdraw patient sharing' not in page.data
    assert b'name="csrf_token"' in page.data

    patient_page = as_user(overview, 'patient').get('/med')
    assert b'No diagnoses have been shared with you yet' in patient_page.data
    assert b'SYNTHETIC PRIVATE DIAGNOSIS' not in patient_page.data

    release = {'action': 'release', 'status': 'active', 'release_text': 'Approved synthetic patient wording'}
    assert dr.post(overview_path(overview) + f'/diagnoses/{target.id}', data=release).status_code == 303
    updated = dr.get(profile_path(overview))
    assert b'Approved synthetic patient wording' in updated.data
    assert b'Review history (1)' in updated.data
    assert b'Withdraw patient sharing' in updated.data


def test_patient_sees_only_own_currently_released_wording_and_withdrawal(overview):
    target = write_record(overview, content='SYNTHETIC PRIVATE DIAGNOSIS')
    unrelated = write_record(overview, content='UNRELATED SYNTHETIC DIAGNOSIS')
    write_record(overview, kind='clinical_notes', content='SYNTHETIC INTERNAL NOTE')
    appointments_before = list(db.session.execute(select(Appointment.id, Appointment.status,
        Appointment.starts_at).order_by(Appointment.id)))
    permissions_before = list(db.session.execute(select(PatientPermission.patient_id,
        PatientPermission.membership_id, PatientPermission.permission, PatientPermission.enabled)
        .order_by(PatientPermission.patient_id, PatientPermission.membership_id, PatientPermission.permission)))
    dr = as_user(overview, 'dr')
    patient = as_user(overview, 'patient')
    own_view = overview_path(overview)

    before = patient.get(own_view)
    assert before.status_code == 200
    assert b'No diagnoses have been shared with you yet' in before.data
    assert b'SYNTHETIC PRIVATE DIAGNOSIS' not in before.data
    assert b'UNRELATED SYNTHETIC DIAGNOSIS' not in before.data
    assert b'SYNTHETIC INTERNAL NOTE' not in before.data

    release = {'action': 'release', 'status': 'active', 'release_text': 'Approved synthetic wording only'}
    assert dr.post(own_view + f'/diagnoses/{target.id}', data=release).status_code == 303
    visible = patient.get(own_view)
    assert b'Approved synthetic wording only' in visible.data
    assert b'SYNTHETIC PRIVATE DIAGNOSIS' not in visible.data
    assert b'UNRELATED SYNTHETIC DIAGNOSIS' not in visible.data
    assert b'SYNTHETIC INTERNAL NOTE' not in visible.data
    assert b'<li>Approved synthetic wording only</li>' in visible.data
    assert patient.get(overview_path(overview, overview[2][1])).status_code == 404

    assert dr.post(own_view + f'/diagnoses/{target.id}', data={
        'action': 'withhold', 'status': 'active'}).status_code == 303
    withdrawn = patient.get(own_view)
    assert b'Approved synthetic wording only' not in withdrawn.data
    assert b'No diagnoses have been shared with you yet' in withdrawn.data
    assert db.session.scalar(select(DiagnosisReview.id).where(
        DiagnosisReview.record_id == unrelated.id)) is None
    assert db.session.get(ClinicalRecord, target.id).content == 'SYNTHETIC PRIVATE DIAGNOSIS'
    assert db.session.get(ClinicalRecord, unrelated.id).content == 'UNRELATED SYNTHETIC DIAGNOSIS'
    assert list(db.session.execute(select(Appointment.id, Appointment.status,
        Appointment.starts_at).order_by(Appointment.id))) == appointments_before
    assert list(db.session.execute(select(PatientPermission.patient_id,
        PatientPermission.membership_id, PatientPermission.permission, PatientPermission.enabled)
        .order_by(PatientPermission.patient_id, PatientPermission.membership_id, PatientPermission.permission))) == permissions_before
    events = list(db.session.scalars(select(AuditEvent).where(
        AuditEvent.action.in_(('release_diagnosis', 'withhold_diagnosis'))
    ).order_by(AuditEvent.id)))
    reviews = list(db.session.scalars(select(DiagnosisReview).where(
        DiagnosisReview.record_id == target.id).order_by(DiagnosisReview.id)))
    assert len(reviews) == len(events) == 2
    assert [event.resource_id for event in events] == [review.id for review in reviews]
    assert all(event.resource_type == 'diagnosis_review' for event in events)
    assert all(event.action == action for event, action in zip(events, ('release_diagnosis', 'withhold_diagnosis')))
    assert all(event.institution_id == overview[2][0].institution_id for event in events)
    assert all(event.actor_id == overview[1]['dr'].id for event in events)
    assert all(review.actor_id == overview[1]['dr'].id and review.institution_id == overview[2][0].institution_id
               for review in reviews)
    assert all(not hasattr(event, 'description') for event in events)


def test_admin_needs_explicit_diagnosis_permission_and_never_gets_release_controls(overview):
    record = write_record(overview, content='SYNTHETIC ADMIN PERMISSION DIAGNOSIS')
    admin = as_user(overview, 'admin')
    page = admin.get(profile_path(overview))
    assert page.status_code == 200
    assert b'Clinical diagnosis information is unavailable without an explicit clinical permission' in page.data
    assert b'SYNTHETIC ADMIN PERMISSION DIAGNOSIS' not in page.data
    assert b'Release approved wording' not in page.data

    assert grant(overview, 'admin', 'diagnoses').status_code == 302
    permitted = as_user(overview, 'admin').get(profile_path(overview))
    assert b'SYNTHETIC ADMIN PERMISSION DIAGNOSIS' in permitted.data
    assert b'Release approved wording' not in permitted.data
    assert b'Withdraw patient sharing' not in permitted.data
    assert as_user(overview, 'admin').post(
        overview_path(overview) + f'/diagnoses/{record.id}', data={
            'action': 'release', 'status': 'active', 'release_text': 'Not authorised'}).status_code == 403
    assert db.session.scalar(select(DiagnosisReview.id).where(
        DiagnosisReview.record_id == record.id)) is None


@pytest.mark.parametrize('role', ['dr2', 'foreign', 'patient', 'nurse', 'dr_assist'])
def test_direct_profile_and_release_access_remain_scoped_and_role_limited(overview, role):
    record = write_record(overview, content='SYNTHETIC SCOPE DIAGNOSIS')
    client = as_user(overview, role)
    target = overview[2][1] if role == 'patient' else overview[2][0]
    if role in ('dr2', 'foreign', 'patient'):
        assert client.get(profile_path(overview, target)).status_code in (403, 404)
        assert client.get(overview_path(overview, target)).status_code == 404
    else:
        profile = client.get(profile_path(overview, target))
        overview_page = client.get(overview_path(overview, target))
        assert profile.status_code == overview_page.status_code == 200
        assert b'SYNTHETIC SCOPE DIAGNOSIS' not in profile.data
        assert b'Release approved wording' not in profile.data
        assert b'SYNTHETIC SCOPE DIAGNOSIS' not in overview_page.data
    response = client.post(overview_path(overview) + f'/diagnoses/{record.id}', data={
        'action': 'release', 'status': 'active', 'release_text': 'Not authorised'})
    assert response.status_code in (403, 404)
    assert db.session.scalar(select(DiagnosisReview.id).where(
        DiagnosisReview.record_id == record.id)) is None


def test_disabled_overview_has_safe_notice_without_diagnosis_fallback(env):
    record = write_record(env, content='SYNTHETIC DISABLED DIAGNOSIS')
    env[0].config['PATIENT_OVERVIEW_ENABLED'] = False
    doctor_page = as_user(env, 'dr').get(profile_path(env))
    assert doctor_page.status_code == 200
    assert b'Patient overview unavailable' in doctor_page.data
    assert b'Diagnosis review and patient sharing are unavailable here' in doctor_page.data
    assert b'SYNTHETIC DISABLED DIAGNOSIS' not in doctor_page.data

    patient = as_user(env, 'patient')
    dashboard = patient.get('/med')
    assert b'Shared clinical information unavailable' in dashboard.data
    assert b'Diagnoses and other clinical information are not shown here' in dashboard.data
    assert b'SYNTHETIC DISABLED DIAGNOSIS' not in dashboard.data
    disabled_view = patient.get(overview_path(env))
    assert disabled_view.status_code == 200
    assert b'patient overview is currently disabled' in disabled_view.data
    assert b'SYNTHETIC DISABLED DIAGNOSIS' not in disabled_view.data
    assert patient.get(overview_path(env, env[2][1])).status_code == 404
    assert db.session.get(ClinicalRecord, record.id) is not None

    anonymous = env[0].test_client().get(overview_path(env), follow_redirects=False)
    assert anonymous.status_code == 302
    assert b'SYNTHETIC DISABLED DIAGNOSIS' not in anonymous.data
    for role in ('dr2', 'foreign'):
        denied = as_user(env, role).get(overview_path(env))
        assert denied.status_code == 404
        assert b'SYNTHETIC DISABLED DIAGNOSIS' not in denied.data
    for role in ('dr', 'nurse', 'dr_assist', 'admin'):
        scoped = as_user(env, role).get(overview_path(env))
        assert scoped.status_code == 200
        assert b'patient overview is currently disabled' in scoped.data
        assert b'SYNTHETIC DISABLED DIAGNOSIS' not in scoped.data


def test_diagnosis_review_mutation_remains_csrf_protected(overview):
    record = write_record(overview)
    overview[0].config['WTF_CSRF_ENABLED'] = True
    dr = as_user(overview, 'dr')
    page = dr.get(profile_path(overview))
    token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data)
    assert token
    url = overview_path(overview) + f'/diagnoses/{record.id}'
    data = {'action': 'release', 'status': 'active', 'release_text': 'Approved synthetic wording'}
    assert dr.post(url, data=data).status_code == 400
    assert dr.post(url, data={**data, 'csrf_token': token.group(1).decode()}).status_code == 303
