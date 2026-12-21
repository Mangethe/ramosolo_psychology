from datetime import timedelta, timezone
from io import BytesIO
import re
import pytest
from PIL import Image, ImageDraw
from sqlalchemy import select
from document_services import MAX_FILE, PrivateStorage, StorageUnavailable
from extensions import db
from medical_services import TZ, utcnow
from models import Admission, Appointment, AuditEvent
from models.models_documents import PatientDocument
from models.models_medications import MedicationRecord
from models.models_overview import PatientOverview
from test_medical import env, as_user
from test_permissions import grant, write_record


def synthetic_file(label='NOT A VALID PRESCRIPTION', format='PDF', **options):
    output = BytesIO()
    image = Image.new('RGB', (520, 150), 'white')
    draw = ImageDraw.Draw(image)
    draw.text((20, 35), 'RAMOSOLO SYNTHETIC TEST FIXTURE', fill='black')
    draw.text((20, 70), label, fill='red')
    image.save(output, format=format, **options)
    return output.getvalue()


class MemoryStorage:
    def __init__(self):
        self.objects = {}
        self.fail_after_put = False
        self.fail_remove = False

    def put(self, key, data, mime):
        assert key not in self.objects
        self.objects[key] = data
        if self.fail_after_put:
            raise StorageUnavailable()

    def get(self, key):
        return self.objects[key]

    def remove(self, key):
        if self.fail_remove:
            raise StorageUnavailable()
        self.objects.pop(key, None)


@pytest.fixture
def release(env):
    app = env[0]
    app.config['PATIENT_OVERVIEW_ENABLED'] = True
    app.config['DOCUMENT_UPLOADS_ENABLED'] = True
    app.extensions['document_storage'] = MemoryStorage()
    # This test double exercises scan outcomes for marked synthetic content.
    app.extensions['document_scanner'] = lambda data: (data.startswith(b'%PDF-'), 'synthetic test scanner', True)
    return env


def path(release, endpoint='overview', patient=None):
    return f'/med/patients/{(patient or release[2][0]).id}/{endpoint}'


def send_document(client, root, category='prescription', title='NOT A VALID PRESCRIPTION', data=None,
                  name='synthetic.pdf', replacement=None):
    if data is None:
        data = synthetic_file(title)
    return client.post(root, data={'category': category, 'title': title, 'document_date': '2026-12-06',
        'file': (BytesIO(data), name), **({'replacement_id': replacement} if replacement is not None else {})},
        content_type='multipart/form-data')


def recent_document():
    return db.session.scalar(select(PatientDocument).order_by(PatientDocument.id.desc()).limit(1))


def test_storage_server_key_headers():
    project = 'https://abcdefghijklmnopqrst.supabase.co'
    secret = PrivateStorage(project, 'medical-documents', 'sb_secret_synthetic-test')
    assert secret.headers == {'apikey': 'sb_secret_synthetic-test'}
    jwt = PrivateStorage(project, 'medical-documents', 'synthetic.test.token')
    assert jwt.headers == {'apikey': 'synthetic.test.token', 'Authorization': 'Bearer synthetic.test.token'}
    with pytest.raises(StorageUnavailable):
        PrivateStorage(project, 'medical-documents', 'sb_publishable_synthetic-test')


def decide(client, root, document, *actions):
    for action in actions:
        assert client.post(f'{root}/{document.id}/review', data={'action': action}).status_code == 303


def test_distinct_names_and_audited_identification(release):
    patient = release[2][0]
    root = path(release)
    dr = as_user(release, 'dr')
    assistant = as_user(release, 'dr_assist')
    assert db.session.get(PatientOverview, patient.id) is None
    assert dr.post(root + '/profile', data={'first_names': 'Synthetic First Middle',
        'surname': 'Fixture', 'preferred_name': 'Tess', 'aid_scheme': 'Synthetic Aid'}).status_code == 303
    assert patient.name == 'Visible Patient'
    assert dr.post(root + '/identification/update', data={'identification_value': 'SYNTHETIC-ONLY-1234'}).status_code == 303
    overview = assistant.get(root)
    assert b'Synthetic Aid' in overview.data and b'1234' in overview.data
    assert b'SYNTHETIC-ONLY-1234' not in overview.data
    assert assistant.post(root + '/identification').status_code == 404
    assert grant(release, 'dr_assist', 'identification').status_code == 302
    full = assistant.post(root + '/identification')
    assert full.status_code == 200 and full.cache_control.no_store
    assert b'SYNTHETIC-ONLY-1234' in full.data
    assert db.session.scalar(select(AuditEvent.id).where(AuditEvent.action == 'view_full_identification'))
    assert assistant.get(root + '/identification').status_code == 405
    assert as_user(release, 'patient').get(path(release, patient=release[2][1])).status_code == 404
    assert as_user(release, 'foreign').get(root).status_code == 404


def test_diagnosis_release_is_explicit_and_reversible(release):
    first = write_record(release, content='PRIVATE DIAGNOSIS RECORD')
    second = write_record(release, content='SECOND PRIVATE RECORD')
    note = write_record(release, kind='clinical_notes', content='PRIVATE NOTES')
    root = path(release)
    patient = as_user(release, 'patient')
    dr = as_user(release, 'dr')
    data = {'action': 'release', 'status': 'active', 'release_text': 'Synthetic released diagnosis'}
    assert data['release_text'].encode() not in patient.get(root).data
    assert dr.post(root + f'/diagnoses/{first.id}', data=data).status_code == 303
    assert dr.post(root + f'/diagnoses/{second.id}', data={**data, 'release_text': 'Second synthetic release'}).status_code == 303
    assert dr.post(root + f'/diagnoses/{note.id}', data=data).status_code == 404
    response = patient.get('/med')
    assert b'Synthetic released diagnosis' in response.data and b'Second synthetic release' in response.data
    assert b'PRIVATE DIAGNOSIS RECORD' not in response.data and b'PRIVATE NOTES' not in response.data
    assert patient.post(root + f'/diagnoses/{first.id}', data=data).status_code == 403
    assert dr.post(root + f'/diagnoses/{first.id}', data={'action': 'withhold', 'status': 'resolved'}).status_code == 303
    assert b'Synthetic released diagnosis' not in patient.get(root).data
    author = dr.get(root)
    assert b'Released' in author.data and b'Withheld' in author.data


def test_appointment_status_source_format_and_admissions(release):
    p, other, _ = release[2]
    now = utcnow()
    rows = []
    for delta, status in [(-2, 'completed'), (-1, 'cancelled'), (2, 'scheduled'), (1, 'held'), (3, 'scheduled')]:
        row = Appointment(patient_id=p.id, institution_id=p.institution_id, doctor_id=p.doctor_id,
            starts_at=now+timedelta(hours=delta), status=status, service='Synthetic group cohort')
        db.session.add(row)
        rows.append(row)
    db.session.add(Admission(patient_id=p.id, facility='Synthetic previous facility', admitted_at=now-timedelta(days=10),
        discharged_at=now-timedelta(days=5)))
    db.session.commit()
    dr = as_user(release, 'dr')
    root = path(release)
    for row in rows:
        assert dr.post(root + '/classify', data={'discipline': 'psychology', 'visit_format': 'group',
                                               'appointment_id': row.id}).status_code == 303
    assert dr.post(path(release, 'practitioners'), data={'name': 'Synthetic OT', 'discipline': 'occupational_therapy'}).status_code == 302
    from models import ExternalPractitioner
    practitioner = db.session.scalar(select(ExternalPractitioner))
    external_time = (now + timedelta(minutes=20)).replace(tzinfo=timezone.utc).astimezone(TZ).strftime('%Y-%m-%dT%H:%M')
    data = {'practitioner_id': practitioner.id, 'starts_at': external_time, 'visit_format': 'individual',
            'source': 'practice_confirmed', 'status': 'scheduled'}
    assert dr.post(root + '/external-visit', data=data).status_code == 303
    patient = as_user(release, 'patient')
    assert patient.post(root + '/external-visit', data=data).status_code == 303
    response = patient.get(root)
    assert response.status_code == 200
    content = response.get_data(as_text=True)
    assert 'Group session' in content and 'Occupational therapist' in content
    assert 'Practice-confirmed external visit' in content and 'Patient-reported external visits' in content
    assert 'Test Facility' in content and 'Synthetic previous facility' in content
    assert 'Other Doctor Patient' not in content and 'Synthetic group cohort' not in content
    for index in [0, 2]:
        assert rows[index].starts_at.replace(tzinfo=timezone.utc).astimezone(TZ).strftime('%d %b %Y · %H:%M') in content
    for index in [1, 3, 4]:
        assert rows[index].starts_at.replace(tzinfo=timezone.utc).astimezone(TZ).strftime('%d %b %Y · %H:%M') not in content
    assert patient.get(path(release, patient=other)).status_code == 404


def test_quarantine_permissions_preview_versions_and_revocation(release):
    root = path(release, 'documents')
    dr, patient = as_user(release, 'dr'), as_user(release, 'patient')
    assert send_document(dr, root).status_code == 303
    first = recent_document()
    assert first.scan_status == 'pending' and first.review_status == 'pending'
    assert dr.post(f'{root}/{first.id}/review', data={'action': 'approve'}).status_code == 409
    assert dr.get(f'{root}/{first.id}/download').status_code == 404
    decide(dr, root, first, 'scan', 'approve')
    assert patient.get(f'{root}/{first.id}/download').status_code == 404
    decide(dr, root, first, 'release')
    assert patient.get(f'{root}/{first.id}/preview').status_code == 200
    download = patient.get(f'{root}/{first.id}/download')
    assert download.status_code == 200 and download.cache_control.no_store and download.data.startswith(b'%PDF-')
    assert 'attachment;' in download.headers['Content-Disposition']
    assert patient.get(f'{root}/{first.id}/pdf').status_code == 200
    for role in ('otherpatient', 'foreign', 'dr_assist', 'nurse', 'admin', 'dr2'):
        assert as_user(release, role).get(f'{root}/{first.id}/download').status_code == 404
    assert b'NOT A VALID PRESCRIPTION' not in as_user(release, 'dr_assist').get(root).data
    assert grant(release, 'admin', 'clinical_documents').status_code == 302
    admin = as_user(release, 'admin')
    assert admin.get(f'{root}/{first.id}/pdf').status_code == 200
    assert admin.get(f'{root}/{first.id}/download').status_code == 404
    assert grant(release, 'admin', 'export').status_code == 302
    assert admin.get(f'{root}/{first.id}/download').status_code == 200
    assert grant(release, 'admin', 'clinical_documents', 'revoke').status_code == 302
    assert admin.get(f'{root}/{first.id}/download').status_code == 404
    assert send_document(patient, root, replacement=first.id).status_code == 404
    assert send_document(patient, root, 'medical_report').status_code == 400
    assert send_document(dr, root, replacement=first.id).status_code == 303
    second = recent_document()
    assert second.series == first.series and second.version == 2 and second.storage_key != first.storage_key
    assert patient.get(f'{root}/{first.id}/download').status_code == 200
    decide(dr, root, second, 'scan', 'approve', 'release')
    assert patient.get(f'{root}/{first.id}/download').status_code == 404
    assert patient.get(f'{root}/{second.id}/download').status_code == 200
    decide(dr, root, second, 'withhold')
    assert patient.get(f'{root}/{second.id}/download').status_code == 404
    assert dr.get(f'{root}/{second.id}/download').status_code == 200
    decide(dr, root, second, 'revoke')
    assert dr.get(f'{root}/{second.id}/download').status_code == 404


@pytest.mark.parametrize(('name', 'data'), [
    ('payload.html', b'<html>synthetic</html>'), ('payload.svg', b'<svg/>'), ('payload.exe', b'MZ'),
    ('payload.zip', b'PK'), ('payload.png', b'<html>synthetic</html>'), ('payload.pdf', b'%PDF-fake%%EOF'),
    ('payload.jpeg', b'\xff\xd8\xffsynthetic'), ('payload.pdf', b'a' * (MAX_FILE+1)),
], ids=('html', 'svg', 'exe', 'archive', 'spoofed-png', 'invalid-pdf', 'invalid-jpeg', 'over-limit'))
def test_file_validation(release, name, data):
    assert send_document(as_user(release, 'dr'), path(release, 'documents'), name=name, data=data).status_code == 400
    assert recent_document() is None


def test_upload_scope_failures_and_reconciliation(release):
    root = path(release, 'documents')
    dr, assistant = as_user(release, 'dr'), as_user(release, 'dr_assist')
    store = release[0].extensions['document_storage']
    assert send_document(assistant, root).status_code == 400
    assert send_document(dr, path(release, 'documents', release[2][2])).status_code == 404
    assert send_document(dr, root, 'identity_copy', 'NOT VALID FOR IDENTIFICATION').status_code == 303
    first = recent_document()
    decide(dr, root, first, 'scan', 'approve')
    assert assistant.get(f'{root}/{first.id}/pdf').status_code == 404
    assert grant(release, 'dr_assist', 'identification').status_code == 302
    assert assistant.get(f'{root}/{first.id}/pdf').status_code == 200
    store.fail_after_put = store.fail_remove = True
    assert send_document(dr, root, replacement=first.id, category='identity_copy').status_code == 503
    failed = recent_document()
    assert failed.storage_status == 'failed' and failed.storage_key in store.objects
    assert dr.get(f'{root}/{failed.id}/download').status_code == 404
    assert dr.get(f'{root}/{first.id}/download').status_code == 200
    failed.created_at -= timedelta(hours=1)
    db.session.commit()
    store.fail_remove = False
    assert dr.post(f'{root}/{failed.id}/reconcile-upload').status_code == 303
    assert failed.storage_key not in store.objects
    release[0].extensions.pop('document_scanner')
    assert send_document(dr, root).status_code == 503


def test_multipart_limit_and_csrf_are_route_specific(release):
    app = release[0]
    app.config['WTF_CSRF_ENABLED'] = True
    dr = as_user(release, 'dr')
    root = path(release, 'documents')
    csrf = re.search(rb'name="csrf_token" value="([^"]+)"', dr.get(root).data)[1].decode()
    body = synthetic_file(title='S' * 150000)
    assert len(body) > app.config['MAX_CONTENT_LENGTH']
    form = {'category': 'prescription', 'title': 'NOT A VALID PRESCRIPTION', 'document_date': '2026-12-06'}
    assert dr.post(root, data={**form, 'file': (BytesIO(body), 'fixture.pdf')}).status_code == 400
    assert dr.post(root, data={**form, 'file': (BytesIO(body), 'fixture.pdf'),
        'csrf_token': csrf}).status_code == 303
    assert dr.post(path(release) + '/profile', data={'csrf_token': csrf, 'first_names': 'S' * 150000}).status_code == 413


def test_medication_history_prescription_version_and_resource_approval(release):
    meds, documents = path(release, 'medications'), path(release, 'documents')
    dr, patient = as_user(release, 'dr'), as_user(release, 'patient')
    assert send_document(dr, documents, name='synthetic.pdf', data=synthetic_file(format='PDF')).status_code == 303
    prescription = recent_document()
    decide(dr, documents, prescription, 'scan', 'approve', 'release')
    assert patient.get(f'{documents}/{prescription.id}/pdf').status_code == 200
    assert db.session.scalar(select(MedicationRecord.id)) is None
    assert patient.post(meds, data={'name': 'Synthetic medicine', 'status': 'active'}).status_code == 303
    first = db.session.scalar(select(MedicationRecord))
    assert first.status == 'reported' and first.reconciled_at is None
    assert patient.post(meds, data={'name': 'Synthetic medicine', 'revision_id': first.id}).status_code == 403
    values = {'name': 'Synthetic medicine', 'revision_id': first.id, 'status': 'ended', 'prescriber': 'Synthetic prescriber',
              'strength': 'Fixture strength', 'instructions': 'Recorded fixture instructions',
              'starts_on': '2026-01-01', 'ends_on': '2026-02-01', 'prescription_id': prescription.id}
    assert dr.post(meds, data=values).status_code == 303
    assert dr.post(meds, data=values).status_code == 409
    revised = db.session.scalar(select(MedicationRecord).where(MedicationRecord.version == 2))
    assert revised.prescription_id == prescription.id and revised.reconciled_at
    body = patient.get(meds).data
    assert b'Patient-reported' in body and b'Clinician-confirmed' in body and b'Version 1' in body
    assert as_user(release, 'dr_assist').get(meds).status_code == 403
    assert as_user(release, 'foreign').get(meds).status_code == 404
    assert b'sadag.org' not in patient.get('/med/resources').data
    assert dr.post('/med/resources/sadag-support-groups', data={'action': 'approve'}).status_code == 303
    resource = patient.get('/med/resources')
    assert b'sadag.org' in resource.data and b'no-referrer' in resource.data
    foreign_library = as_user(release, 'foreign').get('/med/resources').data
    assert b'Awaiting clinician review' in foreign_library and b'Clinician approved' not in foreign_library
    assert patient.post('/med/resources/akeso-outpatient', data={'action': 'approve'}).status_code == 403


@pytest.mark.parametrize('category', ['prescription', 'identity_copy', 'medical_aid_card'])
def test_patient_pdf_submission(release, category):
    app = release[0]
    root = path(release, 'documents')
    patient, dr = as_user(release, 'patient'), as_user(release, 'dr')
    other = as_user(release, 'otherpatient')
    original = synthetic_file()
    assert send_document(other, root, category).status_code == 404
    assert send_document(patient, root, category, data=original).status_code == 303
    first = recent_document()
    url = f'{root}/{first.id}'
    other_root = path(release, 'documents', release[2][1])
    assert send_document(other, other_root, category, replacement=first.id).status_code == 404
    assert b'Replace a version' in patient.get(root).data
    assert patient.post(url+'/review', data={'action': 'approve'}).status_code == 403
    assert dr.get(url+'/pdf').status_code == 404
    decide(dr, root, first, 'scan')
    listing = dr.get(root)
    assert b'data-pdf=' in listing.data and listing.cache_control.no_store
    assert "frame-src 'self'" in listing.headers['Content-Security-Policy']
    if category == 'prescription':
        assert b'Pending clinician review' in listing.data
    preview = dr.get(url+'/pdf')
    assert preview.data.startswith(b'\x89PNG') and original not in preview.data
    assert preview.cache_control.no_store
    assert dr.get(url+'/image').status_code == 404
    assert dr.get(url+'/download').status_code == 404
    assert patient.get(url+'/pdf').status_code == 404
    decide(dr, root, first, 'approve')
    assert patient.get(url+'/preview').status_code == 404
    decide(dr, root, first, 'release')
    for endpoint in ('/preview', '/download', '/pdf'):
        response = other.get(url+endpoint)
        assert response.status_code == 404 and response.cache_control.no_store
    assert send_document(patient, root, category, replacement=first.id, title='Synthetic replacement').status_code == 303
    second = recent_document()
    assert second.series == first.series and second.version == 2 and not second.released
    assert second.storage_key != first.storage_key and second.scan_status == 'pending'
    assert patient.get(url+'/download').data == original
    decide(dr, root, second, 'scan', 'approve')
    assert app.extensions['document_storage'].objects[first.storage_key] == original
    assert patient.get(url+'/download').status_code == 404
    assert patient.get(f'{root}/{second.id}/pdf').status_code == 404


def test_scan_outage_and_hosted_gate(release):
    app = release[0]
    root = path(release, 'documents')
    patient, dr = as_user(release, 'patient'), as_user(release, 'dr')
    assert send_document(patient, root, data=synthetic_file(format='PNG'), name='image.png').status_code == 400
    assert send_document(patient, root).status_code == 303
    url = f'{root}/{recent_document().id}'
    def unavailable(data):
        raise RuntimeError('synthetic private error')
    app.extensions['document_scanner'] = unavailable
    response = dr.post(url+'/review', data={'action': 'scan'})
    assert response.status_code == 503 and b'synthetic private error' not in response.data
    assert dr.get(url+'/pdf').status_code == 404
    assert dr.post(url+'/review', data={'action': 'approve'}).status_code == 409
    app.config['RAMOSOLO_STAGING'] = True
    assert send_document(patient, root).status_code == 503


@pytest.mark.parametrize('public', [True, None, 'false', False])
def test_private_bucket_required(monkeypatch, public):
    from unittest.mock import MagicMock
    backend = PrivateStorage('https://abcdefghijklmnopqrst.supabase.co', 'pilot', 'sb_secret_synthetic')
    response = MagicMock()
    response.__enter__.return_value.json.return_value = {'id': 'pilot', 'public': public}
    monkeypatch.setattr(backend, 'request', lambda method, route: response)
    if public is False:
        backend.require_private()
    else:
        with pytest.raises(StorageUnavailable):
            backend.require_private()


@pytest.mark.parametrize('failure', ['timeout', 'missing', 'stale', 'unknown', 'blocked'])
def test_replacement_quarantine(release, monkeypatch, failure):
    from threading import Event
    import document_services
    root = path(release, 'documents')
    patient, dr = as_user(release, 'patient'), as_user(release, 'dr')
    assert send_document(patient, root).status_code == 303
    first = recent_document()
    decide(dr, root, first, 'scan', 'approve', 'release')
    assert send_document(patient, root, replacement=first.id).status_code == 303
    replacement = recent_document()
    url = f'{root}/{replacement.id}'
    assert replacement.review_status == 'pending' and replacement.scanned_at is None
    assert dr.post(url+'/review', data={'action': 'approve'}).status_code == 409
    resume = Event()

    def scanner(data):
        if failure == 'timeout':
            resume.wait(3)
            return True, 'fixture', True
        if failure == 'missing':
            return True, 'fixture'
        if failure == 'blocked':
            return False, 'fixture', True
        return True, 'fixture', False if failure == 'stale' else None

    release[0].extensions['document_scanner'] = scanner
    monkeypatch.setattr(document_services, 'SCAN_TIMEOUT', 0.1)
    try:
        result = dr.post(url+'/review', data={'action': 'scan'})
        assert result.status_code == (303 if failure == 'blocked' else 503)
    finally:
        resume.set()
    for who in (patient, dr):
        for endpoint in ('preview', 'preview?embedded=1', 'image', 'pdf', 'download'):
            assert who.get(url+'/'+endpoint).status_code == 404
    for action in ('approve', 'release'):
        assert dr.post(url+'/review', data={'action': action}).status_code == 409
    assert patient.get(f'{root}/{first.id}/download').status_code == 200
    db.session.refresh(replacement)
    assert replacement.scan_status == ('blocked' if failure == 'blocked' else 'pending')
    assert not replacement.released and replacement.review_status == 'pending'


def test_admin_cannot_extract_pdf_or_release_with_read_grant(release):
    root = path(release, 'documents')
    patient, dr, admin = [as_user(release, role) for role in ('patient', 'dr', 'admin')]
    assert send_document(patient, root).status_code == 303
    doc = recent_document()
    url = f'{root}/{doc.id}'
    assert grant(release, 'admin', 'clinical_documents').status_code == 302
    decide(dr, root, doc, 'scan')
    assert admin.get(url+'/pdf').status_code == 404
    assert admin.post(url+'/review', data={'action': 'approve'}).status_code == 404
    decide(dr, root, doc, 'approve')
    assert admin.post(url+'/review', data={'action': 'release'}).status_code == 404
    for endpoint in ('preview', 'preview?embedded=1', 'pdf?download=1'):
        response = admin.get(url+'/'+endpoint)
        assert response.status_code == 200 and response.cache_control.no_store
        assert response.mimetype in ('text/html', 'image/png')
        assert b'%PDF-' not in response.data and b'/download' not in response.data
    for endpoint in ('download', 'image'):
        assert admin.get(url+'/'+endpoint).status_code == 404
    assert grant(release, 'admin', 'clinical_documents', 'revoke').status_code == 302
    assert admin.get(url+'/pdf').status_code == 404


def test_all_template_scripts_are_served(env):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    scripts = set()
    for folder in ('templates', 'Med/MedWebsite/templates'):
        for template in (root / folder).rglob('*.html'):
            for tag in re.findall(r'<script\b[^>]*>', template.read_text('utf8')):
                match = re.search(r"""filename\s*=\s*['"](js/[^'"]+\.js)['"]""", tag)
                assert match, template
                scripts.add(match[1])
    assert {'js/patient-search.js', 'js/document-preview.js', 'js/session-warning.js',
            'js/general-questions.js'} <= scripts
    client = env[0].test_client()
    for script in scripts:
        response = client.get('/static/' + script)
        assert response.status_code == 200 and response.mimetype == 'text/javascript'
        assert response.headers['X-Content-Type-Options'] == 'nosniff'
    assert client.get('/static/js/unlisted.js').status_code == 404


def text_fixture():
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = PdfWriter()
    page = writer.add_blank_page(width=500, height=200)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                             NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({
        NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
    body = DecodedStreamObject()
    body.set_data(b'BT /F1 12 Tf 10 100 Td (Synthetic <script> text) Tj ET')
    page[NameObject('/Contents')] = writer._add_object(body)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_text_alternative_uses_preview_scope(release):
    dr, patient, admin, other = [as_user(release, role) for role in ('dr', 'patient', 'admin', 'otherpatient')]
    root = path(release, 'documents')
    data = text_fixture()
    assert send_document(patient, root, data=data).status_code == 303
    doc = recent_document()
    url = f'{root}/{doc.id}'
    decide(dr, root, doc, 'scan', 'approve')
    assert grant(release, 'admin', 'clinical_documents').status_code == 302
    for client in (patient, other):
        assert client.get(url+'/preview?embedded=1').status_code == 404
    for suffix in ('/preview', '/preview?embedded=1'):
        response = admin.get(url+suffix, headers={'Sec-Fetch-Dest': 'iframe'})
        assert b'Synthetic &lt;script&gt; text' in response.data and response.cache_control.no_store
        assert data not in response.data
    assert admin.get(url+'/pdf').mimetype == 'image/png'
    assert admin.get(url+'/download').status_code == admin.get(url+'/image').status_code == 404
    assert grant(release, 'admin', 'clinical_documents', 'revoke').status_code == 302
    assert admin.get(url+'/preview').status_code == 404
    decide(dr, root, doc, 'release')
    assert patient.get(url+'/download').data == data
    assert b'Read page 1 as text' in patient.get(url+'/preview').data
    decide(dr, root, doc, 'withhold')
    assert patient.get(url+'/preview').status_code == 404


def test_pdf_worker_failures_and_contention(release, monkeypatch):
    import document_services as service
    import subprocess
    from threading import Event, Thread
    dr = as_user(release, 'dr')
    root = path(release, 'documents')
    data = synthetic_file()
    assert send_document(dr, root, data=data).status_code == 303
    doc = recent_document()
    url = f'{root}/{doc.id}'
    decide(dr, root, doc, 'scan')
    assert b'No text layer' in dr.get(url+'/preview').data
    assert dr.get(url+'/pdf?page=2').status_code == 404
    with pytest.raises(StorageUnavailable):
        service.pdf_operation(b'%PDF-broken%%EOF', 'image')
    entered, resume = Event(), Event()

    def slow(*args, **kwargs):
        entered.set()
        resume.wait(5)
        raise subprocess.TimeoutExpired('worker', kwargs['timeout'])

    def render():
        with pytest.raises(StorageUnavailable):
            service.pdf_operation(data, 'image')

    monkeypatch.setattr(service.subprocess, 'run', slow)
    worker = Thread(target=render)
    worker.start()
    try:
        assert entered.wait(2)
        for endpoint in ('/preview', '/pdf'):
            response = dr.get(url+endpoint)
            assert response.status_code == 503 and response.cache_control.no_store
            assert data not in response.data
    finally:
        resume.set()
        worker.join(5)
    assert not worker.is_alive()
    assert dr.get(url+'/pdf').status_code == 503
    for failure in (MemoryError(), OSError()):
        def fail(*args, **kwargs):
            raise failure
        monkeypatch.setattr(service.subprocess, 'run', fail)
        assert dr.get(url+'/preview').status_code == 503
    monkeypatch.setattr(service.subprocess, 'run',
                        lambda *a, **k: subprocess.CompletedProcess([], -9, stdout=data))
    assert dr.get(url+'/pdf').status_code == 503


@pytest.mark.parametrize('flag', ['PRODUCTION', 'RAMOSOLO_STAGING', 'RENDER', 'RENDER_SERVICE_ID'])
def test_hosted_flag_cannot_enable_intake(release, monkeypatch, flag):
    from document_services import uploads_enabled
    app = release[0]
    assert app.config['DOCUMENT_UPLOADS_ENABLED']
    if flag.startswith('RENDER'):
        monkeypatch.setenv(flag, 'true')
    else:
        monkeypatch.setitem(app.config, flag, True)
    with app.app_context():
        assert not uploads_enabled()
    assert not app.extensions['document_storage'].objects
