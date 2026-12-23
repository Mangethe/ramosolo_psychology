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
    def __init__(self, status, body=None, *, content_type='application/json'):
        self.status_code = status
        self._body = body
        self.content = json.dumps(body).encode() if body is not None else b''
        self.headers = {'Content-Type': content_type} if content_type else {}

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


def test_inspect_storage_http_status_is_reported_without_response_body():
    adapter = make_adapter(lambda *args, **kwargs: Response(401, {'message': 'private-body-sentinel'}))
    with pytest.raises(service.AdapterError) as caught:
        adapter('InspectTarget', {'project': service.PROJECT, 'run_id': '12345678-1234-1234-1234-123456789012'})
    error = caught.value
    assert error.code == 'storage_credentials_rejected'
    assert error.stage == 'storage_http' and error.http_status == 401
    assert error.auth_state == 'rejected'
    assert 'private-body-sentinel' not in str(error)


def inspect_storage_response(response):
    adapter = make_adapter(lambda *args, **kwargs: response)
    with pytest.raises(service.AdapterError) as caught:
        adapter('InspectTarget', {'project': service.PROJECT, 'run_id': '12345678-1234-1234-1234-123456789012'})
    return caught.value, adapter


def test_only_documented_no_such_bucket_404_is_confirmed_absent():
    error, adapter = inspect_storage_response(Response(404, {'code': 'NoSuchBucket', 'message': 'private'}))
    # The bucket lookup may proceed to the database, so use a DB failure to prove
    # the 404 was interpreted as absence rather than as the final error.
    assert error.code == 'database_target_or_owner_mismatch'
    assert adapter.storage_auth_state == 'accepted'


@pytest.mark.parametrize(('status', 'body', 'expected'), [
    (401, {'code': 'unauthorized', 'message': 'private'}, 'storage_credentials_rejected'),
    (403, {'code': 'AccessDenied', 'message': 'private'}, 'storage_access_denied'),
    (400, {'code': 'InvalidRequest', 'message': 'private'}, 'storage_malformed_request'),
    (400, {'code': 'private-unrecognized-code', 'message': 'private'}, 'storage_unknown_bad_request'),
    (404, {'code': 'not_found', 'message': 'private'}, 'storage_resource_not_found_or_forbidden'),
])
def test_storage_http_error_codes_are_allowlisted_and_sanitized(status, body, expected):
    error, _ = inspect_storage_response(Response(status, body))
    assert error.stage == 'storage_http' and error.http_status == status
    assert error.code == expected
    assert 'private' not in str(error)


@pytest.mark.parametrize(('status', 'body', 'expected', 'envelope'), [
    (400, {'code': 'InvalidRequest', 'message': 'private'}, 'storage_malformed_request', 'current'),
    (400, {'httpStatusCode': 400, 'code': 'InvalidRequest', 'message': 'private'},
     'storage_malformed_request', 'legacy'),
    (400, {'httpStatusCode': 400, 'code': 'UnknownOldCode', 'message': 'private'},
     'storage_unknown_bad_request', 'legacy'),
    (404, {'httpStatusCode': 404, 'code': 'not_found', 'message': 'private'},
     'storage_resource_not_found_or_forbidden', 'legacy'),
    (404, {'code': 'NoSuchBucket', 'message': 'private'}, 'database_target_or_owner_mismatch', 'current'),
])
def test_current_and_legacy_storage_envelopes_are_recognized_without_body_leakage(
        status, body, expected, envelope):
    error, adapter = inspect_storage_response(Response(status, body))
    if expected == 'database_target_or_owner_mismatch':
        assert error.code == expected and adapter.storage_auth_state == 'accepted'
    else:
        assert error.code == expected
        assert error.stage in {'storage_http', 'storage_response_validation'}
        assert error.error_envelope == envelope
        assert error.content_type == 'application/json'
    assert 'private' not in str(error)


def test_legacy_not_found_never_marks_bucket_absent():
    adapter = make_adapter(lambda *args, **kwargs: Response(
        404, {'httpStatusCode': 404, 'code': 'not_found', 'message': 'private'}))
    with pytest.raises(service.AdapterError) as caught:
        adapter('InspectTarget', {'project': service.PROJECT,
                                  'run_id': '12345678-1234-1234-1234-123456789012'})
    assert caught.value.code == 'storage_resource_not_found_or_forbidden'
    assert adapter.storage_auth_state is None


def test_documented_bucket_not_found_text_on_http_400_is_not_absence():
    adapter = make_adapter(lambda *args, **kwargs: Response(
        400, {'code': 'NoSuchBucket', 'message': 'Bucket not found'}))
    with pytest.raises(service.AdapterError) as caught:
        adapter._get_bucket()
    error = caught.value
    assert error.code == 'storage_unknown_bad_request'
    assert error.stage == 'storage_http' and error.http_status == 400
    assert error.content_type == 'application/json' and error.error_envelope == 'current'
    assert adapter.storage_auth_state is None


def test_documented_no_such_bucket_404_is_the_only_bucket_absence_result():
    adapter = make_adapter(lambda *args, **kwargs: Response(
        404, {'code': 'NoSuchBucket', 'message': 'Bucket not found'}))
    assert adapter._get_bucket() is None
    assert adapter.storage_auth_state == 'accepted'


def test_storage_request_construction_is_pinned_and_uses_only_required_headers():
    calls = []
    adapter = make_adapter(lambda method, url, **kwargs: calls.append((method, url, kwargs)) or Response(200, {}))
    assert adapter._get_bucket() == {}
    assert adapter._object_info() == {}
    assert len(calls) == 2
    method, url, kwargs = calls[0]
    assert method == 'GET'
    assert url == 'https://bxymcfepyqoxenysayoo.supabase.co/storage/v1/bucket/ramosolo-scan-synthetic'
    assert kwargs['headers'] == {'apikey': 'sb_secret_x', 'Accept': 'application/json'}
    assert kwargs['allow_redirects'] is False and kwargs['stream'] is True
    assert 'Authorization' not in kwargs['headers']
    method, url, kwargs = calls[1]
    assert method == 'GET'
    assert url == ('https://bxymcfepyqoxenysayoo.supabase.co/storage/v1/object/info/'
                   'ramosolo-scan-synthetic/quarantine/528e20e30856d0cf09f45359851a0ad5')
    assert kwargs['headers'] == {'apikey': 'sb_secret_x', 'Accept': 'application/json'}
    assert 'Authorization' not in kwargs['headers']


@pytest.mark.parametrize('content', [b'{bad-json private-sentinel}', b'x' * 4097])
def test_malformed_or_oversized_storage_error_response_is_not_interpreted(content):
    response = Response(400)
    response.content = content
    error, _ = inspect_storage_response(response)
    assert error.code == 'storage_error_response_invalid'
    assert error.stage == 'storage_response_validation' and error.http_status == 400
    assert error.error_envelope == ('oversized' if len(content) > 4096 else 'invalid')
    assert 'private-sentinel' not in str(error)


def test_streamed_storage_error_body_read_is_bounded_and_closed():
    class Raw:
        requested = None
        def read(self, size, decode_content=False):
            self.requested = size
            return b'x' * size

    class StreamResponse:
        status_code = 400
        headers = {'Content-Type': 'application/json; charset=utf-8'}
        def __init__(self):
            self.raw = Raw()
            self.closed = False
        def close(self):
            self.closed = True

    response = StreamResponse()
    error, _ = inspect_storage_response(response)
    assert error.code == 'storage_error_response_invalid'
    assert error.error_envelope == 'oversized'
    assert error.content_type == 'application/json'
    assert response.raw.requested == 4097 and response.closed


def test_upstream_content_type_is_reduced_to_safe_allowlist():
    error, _ = inspect_storage_response(Response(
        400, {'code': 'UnknownPrivateCode', 'message': 'private'},
        content_type='application/json; private=sentinel'))
    assert error.content_type == 'application/json'
    assert 'sentinel' not in str(error)


def test_inspect_storage_connection_error_is_categorized_and_redacted():
    def failed(*args, **kwargs):
        raise RuntimeError('private-connection-sentinel')

    adapter = make_adapter(failed)
    with pytest.raises(service.AdapterError) as caught:
        adapter('InspectTarget', {'project': service.PROJECT, 'run_id': '12345678-1234-1234-1234-123456789012'})
    error = caught.value
    assert error.code == 'storage_connection_failed' and error.stage == 'storage_connection'
    assert error.http_status is None and 'private-connection-sentinel' not in str(error)


def test_inspect_storage_invalid_response_reports_status_without_body():
    response = Response(200, {'message': 'private-body-sentinel'})
    response.content = b'{private-body-sentinel'
    adapter = make_adapter(lambda *args, **kwargs: response)
    with pytest.raises(service.AdapterError) as caught:
        adapter('InspectTarget', {'project': service.PROJECT, 'run_id': '12345678-1234-1234-1234-123456789012'})
    error = caught.value
    assert error.code == 'storage_api_invalid_response'
    assert error.stage == 'storage_response_validation' and error.http_status == 200
    assert adapter.storage_auth_state == 'accepted'
    assert 'private-body-sentinel' not in str(error)


def test_database_connection_failure_reports_only_sqlstate_and_query_category():
    class SafeSqlFailure(Exception):
        sqlstate = '08001'

    def failed_connect(**kwargs):
        raise SafeSqlFailure('private-dsn-sentinel')

    db = service.PostgresBoundary(failed_connect)
    with pytest.raises(service.AdapterError) as caught:
        db.fetch_one('SELECT synthetic', (), query_category='inspect_target_state')
    error = caught.value
    assert error.code == 'database_connection_failed' and error.stage == 'database_connection'
    assert error.sqlstate == '08001' and error.query_category == 'inspect_target_state'
    assert 'private-dsn-sentinel' not in str(error)


def test_database_query_failure_reports_sqlstate_and_static_category():
    class SafeSqlFailure(Exception):
        sqlstate = '57014'

    class Cursor:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, sql, params=()):
            if sql.startswith('SELECT'):
                raise SafeSqlFailure('private-query-sentinel')
        def fetchone(self): return None

    class Transaction:
        def __enter__(self): return self
        def __exit__(self, *args): return False

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def transaction(self): return Transaction()
        def cursor(self): return Cursor()

    db = service.PostgresBoundary(lambda **kwargs: Connection())
    with pytest.raises(service.AdapterError) as caught:
        db.fetch_one('SELECT synthetic', (), query_category='inspect_target_state')
    error = caught.value
    assert error.code == 'database_query_failed' and error.stage == 'database_query'
    assert error.sqlstate == '57014' and error.query_category == 'inspect_target_state'
    assert 'private-query-sentinel' not in str(error)


def test_inspect_database_failure_carries_storage_auth_state_safely():
    class SafeSqlFailure(Exception):
        sqlstate = '57014'

    db = FakeDatabase(fetch=lambda sql, params: (_ for _ in ()).throw(SafeSqlFailure('private-query-sentinel')))
    adapter = make_adapter(lambda *args, **kwargs: Response(404, {'code': 'NoSuchBucket', 'message': 'private'}), db)
    with pytest.raises(service.AdapterError) as caught:
        adapter('InspectTarget', {'project': service.PROJECT, 'run_id': '12345678-1234-1234-1234-123456789012'})
    assert caught.value.stage == 'database_query'
    assert caught.value.sqlstate == '57014' and caught.value.query_category == 'inspect_target_state'
    assert adapter.storage_auth_state == 'accepted'
    assert 'private-query-sentinel' not in str(caught.value)


def test_binding_errors_have_a_safe_validation_stage():
    with pytest.raises(service.AdapterError) as caught:
        service.StagingServiceAdapter(credential_provider=lambda: 'sb_secret_x',
                                      binding={'project': 'practice-project', 'synthetic': True})
    assert caught.value.stage == 'binding_validation'
    assert caught.value.code == 'binding_wrong_target_or_not_synthetic'


def test_stdio_reports_only_safe_binding_diagnostic(monkeypatch, tmp_path, capsys):
    import builtins
    envelope = {'operation': 'InspectTarget', 'diagnostic_mode': 'inspect_target',
                'request': {'project': service.PROJECT, 'run_id': '12345678-1234-1234-1234-123456789012'},
                'binding_manifest': str(tmp_path / 'missing-binding.json'),
                'artifact_manifest': str(tmp_path / 'missing-artifacts.json'),
                'storage_key': 'sb_secret_synthetic_test'}
    monkeypatch.setattr(builtins, 'input', lambda: json.dumps(envelope))
    assert service._stdio_main() == 1
    output = capsys.readouterr().out
    payload = json.loads(output)
    assert payload['error'] == {'code': 'binding_manifest_unavailable_or_invalid', 'stage': 'binding_validation'}
    assert 'sb_secret_synthetic_test' not in output


def test_stdio_inspect_diagnostic_mode_rejects_mutating_operation(monkeypatch, capsys):
    import builtins
    envelope = {'operation': 'CreateResource', 'diagnostic_mode': 'inspect_target',
                'request': {'project': service.PROJECT, 'run_id': '12345678-1234-1234-1234-123456789012'},
                'binding_manifest': 'unused', 'artifact_manifest': 'unused', 'storage_key': 'sb_secret_synthetic_test'}
    monkeypatch.setattr(builtins, 'input', lambda: json.dumps(envelope))
    assert service._stdio_main() == 1
    output = capsys.readouterr().out
    payload = json.loads(output)
    assert payload['error'] == {'code': 'diagnostic_mode_operation_not_allowed', 'stage': 'diagnostic_guard'}
    assert 'sb_secret_synthetic_test' not in output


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
