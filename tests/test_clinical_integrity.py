from datetime import datetime, timedelta
from sqlalchemy import func, select

from extensions import db
from medical_services import TZ
from models import ClinicalRecord, ClinicalWorkflow, Membership, PatientPermission
from test_medical import as_user, env


def encounter_time():
    return (datetime.now(TZ) - timedelta(days=1)).isoformat(timespec='minutes')[:16]


def test_draft_scope_signing_and_amendment_preserve_original(env):
    app, users, [patient, other, foreign], *_ = env
    app.config['CLINICAL_INTEGRITY_ENABLED'] = True
    path = f'/med/patients/{patient.id}/records/clinical_notes'
    doctor = as_user(env, 'dr')
    admin = as_user(env, 'admin')
    assistant = as_user(env, 'dr_assist')
    encounter = encounter_time()
    fields = {'encounter_at': encounter, 'content': 'Synthetic original note'}
    assert doctor.post(path, data=fields).status_code == 303
    draft = db.session.scalar(select(ClinicalWorkflow))
    assert draft.state == 'draft' and draft.author_id == users['dr'].id
    assert db.session.scalar(select(func.count(ClinicalRecord.id))) == 0
    edit = f'{path}/drafts/{draft.id}'
    assert b'Unsigned draft' in doctor.get(path).data
    assert admin.get(path).status_code == 404
    membership = db.session.scalar(select(Membership.id).where(Membership.user_id == users['admin'].id))
    db.session.add(PatientPermission(institution_id=patient.institution_id, patient_id=patient.id,
        membership_id=membership, approved_by_id=users['dr'].id, permission='clinical_notes'))
    db.session.commit()
    assert b'Synthetic original note' not in admin.get(path).data
    assert assistant.get(path).status_code == 403
    assert admin.post(edit, data=fields).status_code == 403
    assert as_user(env, 'foreign').post(edit, data=fields).status_code == 404
    assert doctor.post(f'/med/patients/{other.id}/records/clinical_notes/drafts/{draft.id}',
                       data=fields).status_code == 404

    assert doctor.post(edit, data={**fields, 'action': 'save', 'version': 1}).status_code == 303
    assert doctor.post(edit, data={**fields, 'action': 'sign', 'version': 1}).status_code == 409
    assert doctor.post(edit, data={**fields, 'action': 'sign', 'version': 2}).status_code == 400
    assert doctor.post(edit, data={**fields, 'action': 'sign', 'version': 2,
                                  'clinician_confirmed': 'on'}).status_code == 303
    original = db.session.get(ClinicalRecord, draft.record_id)
    assert draft.state == 'signed' and draft.signed_at and draft.content is None
    assert b'Synthetic original note' in admin.get(path).data
    assert doctor.post(edit, data={**fields, 'action': 'save', 'version': 3}).status_code == 409

    amend = {**fields, 'content': 'Synthetic amendment note', 'parent_id': original.id}
    assert doctor.post(path, data=amend).status_code == 400
    assert doctor.post(path, data={**amend, 'reason': 'Synthetic correction'}).status_code == 303
    new_draft = db.session.scalar(select(ClinicalWorkflow).where(ClinicalWorkflow.parent_id == original.id))
    assert doctor.post(f'{path}/drafts/{new_draft.id}', data={**amend, 'reason': 'Synthetic correction',
        'action': 'sign', 'version': 1, 'clinician_confirmed': 'on'}).status_code == 303
    assert new_draft.state == 'amended' and new_draft.record_id != original.id
    assert db.session.get(ClinicalRecord, original.id).content == 'Synthetic original note'
    assert doctor.post(path, data={**amend, 'reason': 'Synthetic competing amendment'}).status_code == 409
    body = admin.get(path).data
    assert all(item in body for item in (b'Synthetic original note', b'Synthetic amendment note', b'Synthetic correction'))
