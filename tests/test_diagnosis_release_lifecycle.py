from sqlalchemy import func, select

from extensions import db
from models import Appointment, AuditEvent, ClinicalRecord, PatientPermission
from models.models_overview import DiagnosisReview
from test_medical import as_user, env
from test_permissions import write_record
from test_patient_overview_release import release


def test_diagnosis_release_scope_audit_and_preservation(release):
    patient_row, other_patient, foreign_patient = release[2]
    root = f'/med/patients/{patient_row.id}/overview'
    records_route = f'/med/patients/{patient_row.id}/records/diagnoses'
    doctor = as_user(release, 'dr')
    linked_patient = as_user(release, 'patient')
    existing_diagnosis = write_record(release, content='UNRELATED SYNTHETIC DIAGNOSIS')
    target = write_record(release, content='PRIVATE SYNTHETIC INTERNAL DIAGNOSIS')
    baseline = {
        'appointments': [(row.id, row.patient_id, row.institution_id, row.doctor_id,
                          row.starts_at, row.status, row.service)
                         for row in db.session.scalars(select(Appointment).order_by(Appointment.id))],
        'permissions': [(row.id, row.patient_id, row.institution_id, row.user_id,
                         row.permission, row.active)
                        for row in db.session.scalars(select(PatientPermission).order_by(PatientPermission.id))],
    }

    def check_state(expected_release_text):
        response = linked_patient.get(root)
        assert response.status_code == 200
        assert b'PRIVATE SYNTHETIC INTERNAL DIAGNOSIS' not in response.data
        if expected_release_text:
            assert expected_release_text.encode() in response.data
        else:
            assert b'APPROVED SYNTHETIC PATIENT WORDING' not in response.data
        # The legacy diagnosis record view and the review mutation remain staff only.
        assert linked_patient.get(records_route).status_code == 403
        assert linked_patient.post(f'{root}/diagnoses/{target.id}', data={
            'action': 'release', 'status': 'active',
            'release_text': 'APPROVED SYNTHETIC PATIENT WORDING'}).status_code == 403
        assert linked_patient.get(f'{root}/diagnoses/{target.id}').status_code == 405
        for role in ('otherpatient', 'dr2', 'foreign'):
            client = as_user(release, role)
            assert client.get(root).status_code == 404
            assert client.get(records_route).status_code == (403 if role == 'otherpatient' else 404)
            assert client.post(f'{root}/diagnoses/{target.id}', data={
                'action': 'release', 'status': 'active',
                'release_text': 'APPROVED SYNTHETIC PATIENT WORDING'}).status_code == (
                    403 if role == 'otherpatient' else 404)
        assert as_user(release, 'dr').get(
            f'/med/patients/{foreign_patient.id}/overview').status_code == 404
        assert as_user(release, 'dr').post(
            f'/med/patients/{foreign_patient.id}/overview/diagnoses/{target.id}', data={
                'action': 'release', 'status': 'active',
                'release_text': 'APPROVED SYNTHETIC PATIENT WORDING'}).status_code == 404
        assert as_user(release, 'dr2').post(
            f'{root}/diagnoses/{target.id}', data={
                'action': 'release', 'status': 'active',
                'release_text': 'APPROVED SYNTHETIC PATIENT WORDING'}).status_code == 404

    check_state(None)  # withheld by default
    assert doctor.post(f'{root}/diagnoses/{target.id}', data={
        'action': 'release', 'status': 'active',
        'release_text': 'APPROVED SYNTHETIC PATIENT WORDING'}).status_code == 303
    check_state('APPROVED SYNTHETIC PATIENT WORDING')
    assert doctor.post(f'{root}/diagnoses/{target.id}', data={
        'action': 'withhold', 'status': 'resolved'}).status_code == 303
    check_state(None)  # withdrawn from fresh patient requests

    reviews = list(db.session.scalars(select(DiagnosisReview).where(
        DiagnosisReview.record_id == target.id).order_by(DiagnosisReview.id)))
    assert len(reviews) == 2
    assert reviews[0].release_text == 'APPROVED SYNTHETIC PATIENT WORDING'
    assert reviews[1].release_text is None
    assert db.session.get(ClinicalRecord, target.id) is not None
    assert db.session.get(ClinicalRecord, existing_diagnosis.id) is not None
    doctor_view = doctor.get(root)
    assert b'UNRELATED SYNTHETIC DIAGNOSIS' in doctor_view.data
    events = list(db.session.scalars(select(AuditEvent).where(
        AuditEvent.resource_type == 'diagnosis_review',
        AuditEvent.resource_id.in_([review.id for review in reviews]),
    ).order_by(AuditEvent.id)))
    assert [(event.action, event.actor_id, event.institution_id, event.resource_id)
            for event in events] == [
        ('release_diagnosis', doctor_id := release[1]['dr'].id,
         patient_row.institution_id, reviews[0].id),
        ('withhold_diagnosis', doctor_id, patient_row.institution_id, reviews[1].id),
    ]
    assert all(not hasattr(event, 'description') for event in events)
    assert all('APPROVED SYNTHETIC PATIENT WORDING' not in repr(event.__dict__)
               and 'PRIVATE SYNTHETIC INTERNAL DIAGNOSIS' not in repr(event.__dict__)
               for event in events)
    assert [(row.id, row.patient_id, row.institution_id, row.doctor_id,
             row.starts_at, row.status, row.service)
            for row in db.session.scalars(select(Appointment).order_by(Appointment.id))] == baseline['appointments']
    assert [(row.id, row.patient_id, row.institution_id, row.user_id,
             row.permission, row.active)
            for row in db.session.scalars(select(PatientPermission).order_by(PatientPermission.id))] == baseline['permissions']
    assert db.session.scalar(select(func.count(ClinicalRecord.id)).where(
        ClinicalRecord.id == existing_diagnosis.id)) == 1
