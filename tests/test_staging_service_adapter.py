import base64
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('staging_service_adapter', ROOT / 'verification/staging_service_adapter.py')
service = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(service)


class Response:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body
        self.content = json.dumps(body).encode() if body is not None else b''

    def json(self):
        return self._body


class FakeDatabase:
    def __init__(self, fetch=None, execute=None):
        self.fetch = fetch or (lambda sql, params: None)
        self.execute = execute or (lambda sql, params: None)
        self.fetch_calls = []
        self.execute_calls = []

    def fetch_one(self, sql, params):
        self.fetch_calls.append((sql, params))
        return self.fetch(sql, params)

    def execute_one(self, sql, params):
        self.execute_calls.append((sql, params))
        return self.execute(sql, params)


def make_adapter(http, db=None, *, binding=None):
    return service.StagingServiceAdapter(
        credential_provider=lambda: 'sb_secret_x',
        binding=binding or {'project': service.PROJECT, 'synthetic': True,
                            'institution_id': 11, 'patient_id': 12, 'patient_institution_id': 11,
                            'uploader_id': 13, 'uploader_institution_id': 11},
        http_request=http, database=db or FakeDatabase())


def test_wrong_project_is_rejected_before_any_boundary_call():
    calls = []
    adapter = make_adapter(lambda *args, **kwargs: calls.append(args))
    with pytest.raises(service.AdapterError, match='service_wrong_target'):
        adapter('InspectTarget', {'project': 'practice-project', 'run_id': '12345678-1234-1234-1234-123456789012'})
    assert calls == []


def test_adapter_requires_reviewed_synthetic_binding_manifest(tmp_path):
    binding_path = tmp_path / 'binding.json'
    binding_path.write_text(json.dumps({'schema': 1, 'project': service.PROJECT, 'synthetic': True,
        'institution_id': 11, 'patient_id': 12, 'patient_institution_id': 11,
        'uploader_id': 13, 'uploader_institution_id': 11}))
    artifacts = tmp_path / 'artifacts.json'
    artifacts.write_text(json.dumps({'files': [{'path': str(binding_path),
        'sha256': hashlib.sha256(binding_path.read_bytes()).hexdigest()}]}))
    adapter = service.StagingServiceAdapter.from_reviewed_binding(
        binding_manifest=binding_path, artifact_manifest=artifacts,
        credential_provider=lambda: 'synthetic-test-key', http_request=lambda *args, **kwargs: None,
        database=FakeDatabase())
    assert adapter._binding['project'] == service.PROJECT
    binding_path.write_text(binding_path.read_text().replace('"patient_id": 12', '"patient_id": 99'))
    with pytest.raises(service.AdapterError, match='synthetic_binding_not_reviewed_or_hash_mismatch'):
        service.StagingServiceAdapter.from_reviewed_binding(binding_manifest=binding_path,
            artifact_manifest=artifacts, credential_provider=lambda: 'synthetic-test-key')


@pytest.mark.parametrize('binding,error', [
    ({'project': service.PROJECT, 'synthetic': True, 'institution_id': 11, 'patient_id': 12,
      'patient_institution_id': 11, 'uploader_id': 13, 'uploader_institution_id': 11}, None),
    ({'project': service.PROJECT, 'synthetic': True, 'institution_id': 11, 'patient_id': 12,
      'patient_institution_id': 11, 'uploader_id': 13}, 'synthetic_binding_invalid'),
    ({'project': service.PROJECT, 'synthetic': True, 'institution_id': 11, 'patient_id': 12,
      'patient_institution_id': 14, 'uploader_id': 13, 'uploader_institution_id': 11}, 'synthetic_binding_cross_institution'),
    ({'project': service.PROJECT, 'synthetic': True, 'institution_id': 11, 'patient_id': 12,
      'patient_institution_id': 11, 'uploader_id': 13, 'uploader_institution_id': 14}, 'synthetic_binding_cross_institution'),
])
def test_binding_validation_rejects_missing_conflicting_and_cross_institution(binding, error):
    if error is None:
        adapter = make_adapter(lambda *args, **kwargs: None, binding=binding)
        assert adapter._binding == binding
    else:
        with pytest.raises(service.AdapterError, match=error):
            make_adapter(lambda *args, **kwargs: None, binding=binding)


def test_bucket_create_constructs_pinned_private_pdf_only_request():
    requests_seen = []

    def http(method, url, **kwargs):
        requests_seen.append((method, url, kwargs))
        if method == 'POST':
            return Response(200, {'name': service.BUCKET})
        return Response(200, {'id': service.BUCKET, 'name': service.BUCKET, 'public': False,
                              'file_size_limit': 2097152, 'allowed_mime_types': ['application/pdf'],
                              'created_at': '2026-12-23T12:00:00Z'})

    adapter = make_adapter(http)
    result = adapter('CreateResource', {'project': service.PROJECT, 'run_id': '12345678-1234-1234-1234-123456789012',
        'kind': 'bucket', 'expected_state': {'public': False, 'mime': 'application/pdf', 'max_bytes': 2097152}})
    assert result['id'] == service.BUCKET
    assert result['expected_state']['created_at'] == '2026-12-23T12:00:00Z'
    method, url, kwargs = requests_seen[0]
    assert method == 'POST' and url == service.BASE_URL + '/bucket/'
    assert kwargs['json'] == {'id': service.BUCKET, 'name': service.BUCKET, 'public': False,
                              'file_size_limit': 2097152, 'allowed_mime_types': ['application/pdf']}
    assert kwargs['headers'] == {'apikey': 'sb_secret_x', 'Accept': 'application/json', 'Content-Type': 'application/json'}
    assert kwargs['allow_redirects'] is False and kwargs['timeout'] == (3.05, 8)


@pytest.mark.parametrize('key', ['sb_publishable_synthetic-test', 'eyJ.synthetic.legacy'])
def test_owner_storage_callback_rejects_non_secret_keys_before_http(key):
    calls = []
    adapter = service.StagingServiceAdapter(
        credential_provider=lambda: key,
        binding={'project': service.PROJECT, 'synthetic': True,
                 'institution_id': 11, 'patient_id': 12, 'patient_institution_id': 11,
                 'uploader_id': 13, 'uploader_institution_id': 11},
        http_request=lambda *a, **k: calls.append((a, k)), database=FakeDatabase())
    with pytest.raises(service.AdapterError, match='owner_storage_secret_key_required'):
        adapter._headers()
    assert calls == []


def test_owner_storage_callback_reports_absence_without_leaking_provider_error():
    adapter = service.StagingServiceAdapter(
        credential_provider=lambda: (_ for _ in ()).throw(RuntimeError('secret-sentinel-DO-NOT-PRINT')),
        binding={'project': service.PROJECT, 'synthetic': True,
                 'institution_id': 11, 'patient_id': 12, 'patient_institution_id': 11,
                 'uploader_id': 13, 'uploader_institution_id': 11},
        http_request=lambda *a, **k: pytest.fail('HTTP must not run'), database=FakeDatabase())
    with pytest.raises(service.AdapterError, match='protected_credential_unavailable') as exc:
        adapter._headers()
    assert 'secret-sentinel' not in str(exc.value)


def test_owner_secret_key_headers_are_apikey_only_and_project_pinned():
    seen = []
    def http(method, url, **kwargs):
        seen.append((url, kwargs['headers']))
        return Response(200, {'name': service.BUCKET})
    adapter = make_adapter(http)
    with pytest.raises(service.AdapterError, match='service_wrong_target'):
        adapter('InspectTarget', {'project': 'practice-project', 'run_id': '12345678-1234-1234-1234-123456789012'})
    assert not seen
    headers = adapter._headers()
    assert headers == {'apikey': 'sb_secret_x', 'Accept': 'application/json'}
    assert 'Authorization' not in headers


def test_object_upload_is_create_only_and_marks_run_for_timeout_reconciliation(tmp_path, monkeypatch):
    payload = b'%PDF-' + b'x' * 5000 + b'%%EOF'
    digest = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(service, 'OBJECT_SHA', digest)
    monkeypatch.setattr(service, 'OBJECT_SIZE', len(payload))
    backup = tmp_path / 'backup'
    backup.mkdir()
    (backup / 'synthetic.pdf').write_bytes(payload)
    (backup / 'manifest.json').write_text('{}')
    seen = []
    run_id = '12345678-1234-1234-1234-123456789012'
    user_metadata = {'run_id': run_id, 'sha256': digest, 'size': len(payload)}

    def http(method, url, **kwargs):
        seen.append((method, url, kwargs))
        if method == 'POST':
            return Response(200, {'Key': service.OBJECT_KEY})
        return Response(200, {'name': service.OBJECT_KEY.split('/', 1)[1], 'bucket_id': service.BUCKET,
                              'mimetype': 'application/pdf', 'size': len(payload), 'user_metadata': user_metadata})

    adapter = make_adapter(http)
    result = adapter('CreateResource', {'project': service.PROJECT, 'run_id': run_id, 'kind': 'object',
        'backup_manifest': str(backup / 'manifest.json'), 'expected_state': {'key': service.OBJECT_KEY,
        'sha256': digest, 'size': len(payload), 'mime': 'application/pdf', 'overwrite': False}})
    method, url, request = seen[0]
    assert method == 'POST' and url.endswith('/object/ramosolo-scan-synthetic/' + service.OBJECT_KEY)
    assert request['data'] == payload
    assert request['headers']['Content-Type'] == 'application/pdf'
    assert request['headers']['x-upsert'] == 'false'
    assert json.loads(base64.b64decode(request['headers']['x-metadata'])) == user_metadata
    assert result['run_id'] == run_id


def test_timed_out_object_create_reconciles_marker_without_retry(tmp_path, monkeypatch):
    payload = b'%PDF-' + b'x' * 5000 + b'%%EOF'
    digest = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(service, 'OBJECT_SHA', digest)
    monkeypatch.setattr(service, 'OBJECT_SIZE', len(payload))
    backup = tmp_path / 'backup'
    backup.mkdir()
    (backup / 'synthetic.pdf').write_bytes(payload)
    (backup / 'manifest.json').write_text('{}')
    calls = []
    run_id = '12345678-1234-1234-1234-123456789012'

    def http(method, url, **kwargs):
        calls.append((method, url))
        if method == 'POST':
            raise TimeoutError()
        return Response(200, {'name': service.OBJECT_KEY.split('/', 1)[1], 'bucket_id': service.BUCKET,
            'mimetype': 'application/pdf', 'size': len(payload), 'user_metadata':
            {'run_id': run_id, 'sha256': digest, 'size': len(payload)}})

    adapter = make_adapter(http)
    result = adapter('CreateResource', {'project': service.PROJECT, 'run_id': run_id, 'kind': 'object',
        'backup_manifest': str(backup / 'manifest.json'), 'expected_state': {'key': service.OBJECT_KEY}})
    assert result['run_id'] == run_id
    assert [method for method, _ in calls] == ['POST', 'GET']


def test_ambiguous_bucket_create_is_not_adopted_or_retried():
    calls = []

    def http(method, url, **kwargs):
        calls.append(method)
        if method == 'POST':
            raise TimeoutError()
        return Response(200, {'id': service.BUCKET, 'name': service.BUCKET, 'public': False,
                              'file_size_limit': 2097152, 'allowed_mime_types': ['application/pdf'],
                              'created_at': '2026-12-23T12:00:00Z'})

    adapter = make_adapter(http)
    with pytest.raises(service.UnknownOwnership, match='bucket_create_outcome_unknown'):
        adapter('CreateResource', {'project': service.PROJECT, 'run_id': '12345678-1234-1234-1234-123456789012',
            'kind': 'bucket', 'expected_state': {'public': False}})
    assert calls == ['POST', 'GET']


def test_object_cleanup_uses_storage_remove_api_and_reconciles_timeout():
    calls = []
    run_id = '12345678-1234-1234-1234-123456789012'
    info = {'name': service.OBJECT_KEY.split('/', 1)[1], 'bucket_id': service.BUCKET,
            'mimetype': 'application/pdf', 'size': service.OBJECT_SIZE, 'user_metadata':
            {'run_id': run_id, 'sha256': service.OBJECT_SHA, 'size': service.OBJECT_SIZE}}

    def http(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if method == 'DELETE':
            raise TimeoutError()
        return Response(200, info)

    adapter = make_adapter(http)
    with pytest.raises(service.UnknownOwnership, match='object_delete_outcome_unknown'):
        adapter('DeleteObjectBytes', {'project': service.PROJECT, 'run_id': run_id, 'bucket': service.BUCKET,
            'id': service.OBJECT_KEY, 'key': service.OBJECT_KEY, 'api': 'storage'})
    assert [method for method, _, _ in calls] == ['GET', 'DELETE', 'GET']
    assert calls[1][0] == 'DELETE' and calls[1][2]['json'] == {'prefixes': [service.OBJECT_KEY]}


def test_database_boundary_uses_fixed_tls_target_and_bound_values():
    captured = {}

    class Cursor:
        description = [type('Column', (), {'name': 'id'})()]

        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, sql, params=()):
            captured.setdefault('statements', []).append((sql, params))
        def fetchone(self): return (91,)

    class Transaction:
        def __enter__(self): return self
        def __exit__(self, *args): return False

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def transaction(self): return Transaction()
        def cursor(self): return Cursor()

    def connect(**kwargs):
        captured['connect'] = kwargs
        return Connection()

    db = service.PostgresBoundary(connect)
    row = db.execute_one('INSERT INTO ramosolo.pilot_jobs (document) VALUES (%s) RETURNING document', (91,))
    assert row == {'id': 91}
    assert captured['connect'] == {'service': 'ramosolo_release',
        'host': 'db.bxymcfepyqoxenysayoo.supabase.co', 'sslmode': 'verify-full',
        'connect_timeout': 5, 'options': '-c lock_timeout=5000 -c statement_timeout=8000'}
    assert captured['statements'][-1] == ('INSERT INTO ramosolo.pilot_jobs (document) VALUES (%s) RETURNING document', (91,))


def test_worker_ownership_unknown_after_insert_timeout_stops_without_adoption():
    db = FakeDatabase(execute=lambda sql, params: None,
                      fetch=lambda sql, params: {'id': 55, 'institution': 11, 'generation': 1, 'digest': None})
    adapter = make_adapter(lambda *args, **kwargs: Response(200, {}), db)
    with pytest.raises(service.UnknownOwnership, match='worker_create_outcome_unknown'):
        adapter('CreateResource', {'project': service.PROJECT, 'run_id': '12345678-1234-1234-1234-123456789012',
            'kind': 'worker', 'expected_state': {'enabled': False, 'dispatch': 'disabled'}})


@pytest.mark.parametrize('kind,sql_fragment', [
    ('document', 'DELETE FROM ramosolo.patient_documents WHERE id=%s AND series=%s'),
    ('job', 'DELETE FROM ramosolo.pilot_jobs AS j WHERE j.document=%s'),
    ('worker', 'DELETE FROM ramosolo.pilot_workers WHERE id=%s AND institution=%s AND digest IS NULL'),
])
def test_database_cleanup_is_parameterized_and_kind_scoped(kind, sql_fragment):
    db = FakeDatabase(execute=lambda sql, params: {'id': 1})
    adapter = make_adapter(lambda *args, **kwargs: Response(200, {}), db)
    adapter('DeleteResource', {'project': service.PROJECT, 'run_id': '12345678-1234-1234-1234-123456789012',
        'kind': kind, 'id': '1', 'empty_only': False})
    sql, params = db.execute_calls[0]
    assert sql_fragment in sql and '%s' in sql
    assert params and sql.count('%s') == len(params)
