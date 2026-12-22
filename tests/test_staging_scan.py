"""PYTEST_DONT_REWRITE
Local Flask simulation only. No hosted connections or account creation.
"""
from datetime import datetime, timedelta
from hashlib import sha256
import ssl
import json

import pytest
from sqlalchemy.engine import make_url

from app import create_app
from document_services import uploads_enabled
from extensions import db
import pilot_queue as queue
from pilot_https import STAGING_HOST, StagingHTTPS
import staging_scan as stage
from test_medical import env
from test_render_staging import staging_settings

DATA = b'%PDF-synthetic-staging-only'
CHECKSUM = sha256(DATA).hexdigest()
START = 1800000000
TOKEN = str(START + 300) + '.' + 't' * 32
BASE = 'https://' + STAGING_HOST


@pytest.fixture
def approved(staging_settings, monkeypatch):
    from base64 import urlsafe_b64encode
    reader = stage.READER
    monkeypatch.setattr(stage, 'CHECKSUM', CHECKSUM)
    monkeypatch.setattr(stage.Run, 'checksum', CHECKSUM)
    monkeypatch.setattr(stage.Run, 'size', len(DATA))
    monkeypatch.setattr(stage.http.client, 'HTTPSConnection', FakeConnection)
    session = '00000000-0000-4000-8000-000000000001'
    claims = dict(role='authenticated', sub=reader, session_id=session, aud='authenticated',
                  is_anonymous=False, exp=START + 600,
                  iss=f'https://{stage.PROJECT}.supabase.co/auth/v1')
    payload = urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')
    values = {
        'AUTH_MFA_KEY': urlsafe_b64encode(b'x' * 32).decode(),
        'AUTH_PUBLIC_URL': BASE, 'AUTH_VERIFICATION_KEY': 'synthetic-only',
        'STAGING_SUPABASE_PROJECT_REF': stage.PROJECT,
        'DATABASE_URL': staging_settings['DATABASE_URL'].replace('s' * 20, stage.PROJECT),
        'RENDER_EXTERNAL_HOSTNAME': STAGING_HOST, 'APP_TRUSTED_HOSTS': STAGING_HOST,
        'PUBLIC_INSTITUTION_ID': '1', 'DOCUMENT_UPLOADS_ENABLED': '0',
        'STAGING_SCAN_ENABLED': '1', 'STAGING_SCAN_INSTITUTION': '1',
        'STAGING_SCAN_WORKER_ID': '1', 'STAGING_SCAN_HASHES': CHECKSUM,
        'STAGING_SCAN_START': str(START), 'STAGING_SCAN_END': str(START + 600),
        'STAGING_SCAN_SESSION_ID': session, 'STAGING_SCAN_READER_ID': reader,
        'STAGING_SCAN_READER_JWT': 'fake.' + payload + '.test',
        'STAGING_SCAN_PUBLISHABLE_KEY': 'sb_publishable_test',
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return values


def test_default_off_and_explicit_staging_factory(approved, monkeypatch):
    monkeypatch.delenv('STAGING_SCAN_ENABLED')
    assert not any('/_pilot/' in rule.rule for rule in create_app().url_map.iter_rules())
    monkeypatch.setenv('STAGING_SCAN_ENABLED', '1')
    app = create_app()
    rules = [r for r in app.url_map.iter_rules() if '/_pilot/' in r.rule]
    assert len(rules) == 4 and all(r.methods == {'POST'} for r in rules)
    assert 'pilot_hashes' not in app.extensions
    with app.app_context():
        assert not uploads_enabled()


@pytest.mark.parametrize('key,value', [
    ('RAMOSOLO_STAGING', '0'), ('APP_ENV', 'development'),
    ('PRACTICE_SUPABASE_PROJECT_REF', stage.PROJECT),
    ('STAGING_SUPABASE_PROJECT_REF', 'x' * 20),
    ('RENDER_EXTERNAL_HOSTNAME', 'practice.example.test'),
    ('APP_TRUSTED_HOSTS', STAGING_HOST + ',other.test'),
    ('STAGING_SCAN_INSTITUTION', '2'), ('STAGING_SCAN_HASHES', '*'),
    ('STAGING_SCAN_READER_ID', '00000000-0000-0000-0000-000000000002'),
    ('STAGING_SCAN_PUBLISHABLE_KEY', 'sb_secret_invalid'),
    ('STAGING_SCAN_END', str(START + 3601)), ('DOCUMENT_UPLOADS_ENABLED', '1'),
])
def test_unsafe_activation(approved, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError):
        create_app()


@pytest.fixture
def simulated(env, approved, monkeypatch):
    app, users, patients, _ = env[:4]
    # Emulate the factory identity only. Queries still use the in-memory fixture.
    app.config.update(TESTING=False, PRODUCTION=True, RAMOSOLO_STAGING=True,
                      PUBLIC_INSTITUTION_ID=1, TRUSTED_HOSTS=[STAGING_HOST], DB_SCHEMA='ramosolo',
                      DOCUMENT_UPLOADS_ENABLED=False, WTF_CSRF_ENABLED=True)
    monkeypatch.setattr(db.engine, 'url', make_url(approved['DATABASE_URL']).set(drivername='postgresql+psycopg'))
    stage.configure(app)
    queue.Base.metadata.create_all(db.engine)
    clock = [datetime(1970, 1, 1) + timedelta(seconds=START + 1)]
    monkeypatch.setattr(queue, 'now', lambda: clock[0])
    run = app.extensions['staging_scan']
    worker = queue.Worker(institution=1, digest=sha256(TOKEN.encode()).hexdigest())
    doc = queue.Document(patient_id=patients[0].id, institution_id=1, uploader_id=users['dr'].id,
                         category='prescription', title='Synthetic', document_date=clock[0].date(),
                         series='b' * 32, version=1, storage_key=run.object_key,
                         mime='application/pdf', byte_size=len(DATA), checksum=CHECKSUM,
                         storage_status='stored')
    db.session.add_all([worker, doc])
    db.session.flush()
    db.session.add(queue.Job(document=doc.id, ready=clock[0]))
    db.session.commit()
    client = app.test_client(use_cookies=False)
    def post(action='claim', body=None, token=TOKEN, base=BASE, **headers):
        return client.post('/_pilot/scan/' + action, base_url=base, json=body or {},
                           headers={'Authorization': 'Bearer ' + token, **headers})
    return post, worker, doc, clock


def test_bound_workflow(simulated, caplog):
    post, worker, doc, clock = simulated
    job = post().get_json()
    assert post('fetch', dict(job, checksum='0' * 64)).status_code == 404
    assert post('fetch', job).data == DATA
    assert post('fetch', job).status_code == 409
    assert post('heartbeat', job).status_code == 204
    result = dict(job, verdict='clean', signatures=START, engine='ClamAV 1.4.7 daily/1 main/1 bytecode/1')
    assert post('result', dict(result, version=2)).status_code == 404
    assert post('result', result).status_code == post('result', result).status_code == 204
    assert doc.scan_status == 'clean' and doc.review_status == 'pending' and not doc.released
    assert not uploads_enabled()
    for private in (TOKEN, DATA.decode(), job['lease'], doc.storage_key, CHECKSUM):
        assert private not in caplog.text


@pytest.mark.parametrize('action', stage.FIELDS)
def test_revoke_and_limits(simulated, action):
    post, worker, doc, clock = simulated
    job = post().get_json()
    worker.digest = None
    worker.generation += 1
    db.session.commit()
    assert post(action, job, token='').status_code == 401
    assert post(action, job).status_code == 401
    assert post(action, {'junk': 'z' * 2049}).status_code == 413
    for _ in range(26):
        assert post(action, job).status_code == 401
    assert post(action, job).status_code == 429


def test_limits_and_window(simulated):
    post, worker, doc, clock = simulated
    assert post(base='https://wrong.test').status_code == 400
    assert post(base='http://' + STAGING_HOST).status_code == 400
    assert post(Cookie='synthetic=1').status_code == 403
    assert post('claim?x=1').status_code == 403
    clock[0] -= timedelta(seconds=2)
    assert post().status_code == 401
    clock[0] += timedelta(seconds=301)
    assert post().status_code == 401
    clock[0] += timedelta(seconds=300)
    assert post().status_code == 401


def test_scope(simulated):
    post, worker, doc, _ = simulated
    worker.institution = 2
    db.session.commit()
    assert post().status_code == 401
    worker.institution = 1
    doc.checksum = 'd' * 64
    db.session.commit()
    assert post().status_code == 204
    doc.checksum = CHECKSUM
    doc.storage_key = 'other/' + 'd' * 32
    db.session.commit()
    assert post().status_code == 204


def test_storage_failures(simulated, monkeypatch, caplog):
    post, _, doc, clock = simulated
    job = post().get_json()
    monkeypatch.setattr(stage, 'storage_get', lambda *_: b'{"id":"ramosolo-scan-synthetic","public":true}')
    assert post('fetch', job).status_code == 409
    def fail(*args):
        raise OSError(doc.storage_key)
    monkeypatch.setattr(stage, 'storage_get', fail)
    assert post('fetch', job).status_code == 503
    assert doc.storage_key not in caplog.text
    assert doc.scan_status == 'pending' and not doc.released


def test_client_pins_exact_host_and_does_not_follow_redirects(monkeypatch):
    for bad in ('', 'localhost', '127.0.0.1', BASE, STAGING_HOST + ':443', STAGING_HOST + '.test',
                STAGING_HOST + '@example.test', STAGING_HOST + '/path'):
        with pytest.raises(ValueError):
            StagingHTTPS(bad)
    calls = []
    class Redirect:
        status = 307
        def __init__(self, host, port, context, timeout):
            assert host == STAGING_HOST and port == 443
            assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        def request(self, method, path, body, headers):
            calls.append((method, path))
        def getresponse(self):
            return self
        def close(self):
            pass
    monkeypatch.setattr('pilot_https.http.client.HTTPSConnection', Redirect)
    client = StagingHTTPS(STAGING_HOST)
    assert client.post('/_pilot/scan/claim', json={}, headers={'Authorization': 'Bearer ' + TOKEN}).status_code == 307
    assert calls == [('POST', '/_pilot/scan/claim')]


def test_rotation_cannot_inherit_old_lease(simulated):
    post, worker, doc, _ = simulated
    job = post().get_json()
    rotated = TOKEN.replace('t', 'u')
    worker.digest = sha256(rotated.encode()).hexdigest()
    worker.generation += 1
    db.session.commit()
    assert post('fetch', job).status_code == 401
    assert post('fetch', job, rotated).status_code == 404
    assert post('claim', token=rotated).status_code == 204
    assert doc.scan_status == 'pending'


def test_expiry_during_storage_read_rolls_back(simulated, monkeypatch):
    post, worker, doc, clock = simulated
    job = post().get_json()
    get = stage.storage_get
    def slow(path, limit):
        if path.startswith('/object/'):
            clock[0] += timedelta(seconds=299)
        return get(path, limit)
    monkeypatch.setattr(stage, 'storage_get', slow)
    response = post('fetch', job)
    assert response.status_code == 401 and not response.data
    assert not db.session.get(queue.Job, doc.id).fetched


def test_private_object_integrity(simulated, monkeypatch):
    post, worker, doc, clock = simulated
    job = post().get_json()
    get = stage.storage_get
    monkeypatch.setattr(stage, 'storage_get', lambda path, size:
                        DATA[::-1] if path.startswith('/object/') else get(path, size))
    assert post('fetch', job).status_code == 409
    assert not db.session.get(queue.Job, doc.id).fetched
    doc.checksum = 'b' * 64
    db.session.commit()
    assert post('fetch', job).status_code == 409


USER = dict(id=stage.READER, aud='authenticated', role='authenticated', is_anonymous=False)
META = dict(id=stage.BUCKET, name=stage.BUCKET, public=False, file_size_limit=2097152,
            allowed_mime_types=['application/pdf'])
AUTH = '/auth/v1/user'
BUCKET = '/storage/v1/bucket/' + stage.BUCKET
OBJECT = '/storage/v1/object/authenticated/' + stage.BUCKET + '/' + stage.OBJECT


class FakeConnection:
    status = 200

    def __init__(self, host, timeout, context):
        assert host == stage.PROJECT + '.supabase.co' and 0 < timeout <= 8
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED

    def request(self, method, path, headers):
        assert method == 'GET'
        self.path = path

    def getresponse(self):
        return self

    def read(self, limit):
        return {AUTH: json.dumps(USER).encode(), BUCKET: json.dumps(META).encode(),
                OBJECT: DATA}[self.path][:limit]

    def close(self):
        pass


def test_restoring_lock_rejects_explicit_opt_in(approved, monkeypatch):
    monkeypatch.setattr(stage, 'ACTIVATION_APPROVED', False)
    with pytest.raises(RuntimeError):
        create_app()


def test_activation_candidate_pins_fixture():
    assert stage.ACTIVATION_APPROVED is True
    assert stage.Run.size == 5012 and stage.Run.checksum == stage.CHECKSUM
    assert stage.OBJECT == 'quarantine/' + stage.CHECKSUM[:32]


@pytest.mark.parametrize('key,value', [
    ('END', START + 601), ('START', START - 301),
    ('SESSION_ID', '00000000-0000-4000-8000-000000000002'),
    ('HASHES', 'a' * 64), ('READER_JWT', 'fake.broken.test'),
])
def test_reader_bounds(approved, monkeypatch, key, value):
    monkeypatch.setenv('STAGING_SCAN_' + key, str(value))
    with pytest.raises(RuntimeError):
        create_app()


def test_separate_headers_and_worker_boundary(simulated, approved, monkeypatch, caplog):
    calls = []
    original = FakeConnection.request

    def record(self, method, path, headers):
        assert headers == {'apikey': approved['STAGING_SCAN_PUBLISHABLE_KEY'],
                           'Authorization': 'Bearer ' + approved['STAGING_SCAN_READER_JWT']}
        calls.append(path)
        original(self, method, path, headers)

    monkeypatch.setattr(FakeConnection, 'request', record)
    post, _, doc, _ = simulated
    job = post().get_json()
    assert set(job) == stage.BINDING
    assert db.session.get(queue.Job, doc.id).expires == stage.EPOCH + timedelta(seconds=START + 300)
    response = post('fetch', job)
    assert response.data == DATA
    assert calls == [AUTH, AUTH, AUTH, BUCKET, OBJECT, AUTH]
    visible = str(job) + str(response.headers) + caplog.text
    for secret in (stage.PROJECT, stage.OBJECT, approved['STAGING_SCAN_PUBLISHABLE_KEY'],
                   approved['STAGING_SCAN_READER_JWT']):
        assert secret not in visible


@pytest.mark.parametrize('path,status', [(AUTH, 401), (AUTH, 302), (BUCKET, 307),
                                         (OBJECT, 308), (OBJECT, 403), (AUTH, 503)])
def test_denied_without_retry(simulated, monkeypatch, path, status):
    post, _, doc, _ = simulated
    job = post().get_json()
    calls = []

    def reply(self):
        calls.append(self.path)
        if self.path == path:
            self.status = status
        return self

    monkeypatch.setattr(FakeConnection, 'getresponse', reply)
    result = post('fetch', job)
    assert result.status_code in (401, 409, 503) and not result.data
    assert calls == [AUTH, BUCKET, OBJECT][:1 + [AUTH, BUCKET, OBJECT].index(path)]
    assert not db.session.get(queue.Job, doc.id).fetched


@pytest.mark.parametrize('changes', [dict(id='other'), dict(role='service_role'),
                                     dict(aud='other'), dict(is_anonymous=True)])
def test_untrusted_identity(simulated, monkeypatch, changes):
    monkeypatch.setattr(FakeConnection, 'read', lambda *_: json.dumps(dict(USER, **changes)))
    assert simulated[0]().status_code == 401


def test_session_revoked_during_fetch(simulated, monkeypatch):
    post, _, doc, _ = simulated
    job = post().get_json()
    original = FakeConnection.read

    def revoke(self, limit):
        if self.path == OBJECT:
            monkeypatch.setattr(FakeConnection, 'status', 401)
        return original(self, limit)

    monkeypatch.setattr(FakeConnection, 'read', revoke)
    result = post('fetch', job)
    assert result.status_code == 401 and not result.data
    assert not db.session.get(queue.Job, doc.id).fetched


def test_wrong_object_never_claimed(simulated):
    post, _, doc, _ = simulated
    doc.storage_key = 'quarantine/' + 'c' * 32
    db.session.commit()
    assert post().status_code == 204


def test_laptop_budget(tmp_path):
    from pilot_worker import PilotWorker
    worker = PilotWorker(None, TOKEN, tmp_path, None, None, clock=lambda: START)
    assert worker.once() is False and worker.stopped
