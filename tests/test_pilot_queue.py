"""PYTEST_DONT_REWRITE keeps ephemeral bearer values out of assertion reports."""
from datetime import datetime, timedelta
from hashlib import sha256

import pytest

from extensions import db
import pilot_queue as q
from pilot_worker import PilotWorker
from test_medical import env, as_user
from test_patient_overview_release import (release, path, synthetic_file, send_document,
                                           recent_document, decide)


@pytest.fixture
def pilot(release, monkeypatch, tmp_path):
    app = release[0]
    data = synthetic_file()
    q.install([sha256(data).hexdigest()])
    app.extensions.pop('document_scanner')
    institution = release[2][0].institution_id
    identity, token = q.provision(institution)
    clock = [datetime(2026, 12, 20)]
    monkeypatch.setattr(q, 'now', lambda: clock[0])
    root = path(release, 'documents')
    dr = as_user(release, 'dr')
    assert send_document(dr, root, data=data).status_code == 303
    doc = recent_document()
    decide(dr, root, doc, 'scan')
    client = app.test_client(use_cookies=False)

    def post(action, body=None, key=token):
        return client.post('/_pilot/scan/' + action, json=body or {},
                           headers={'Authorization': 'Bearer ' + key})

    def seconds():
        return int((clock[0] - datetime(1970, 1, 1)).total_seconds())

    worker = PilotWorker(client.post, token, tmp_path, seconds,
                         lambda b: 'clean' if b == data else 'blocked', seconds)
    return post, doc, clock, worker, identity


def result(worker, job, **changes):
    return dict(dict(job, verdict='clean', signatures=worker.clock()), **changes)


def test_workflow_and_lost_ack(pilot, release):
    post, doc, _, worker, _ = pilot
    root = path(release, 'documents')
    url = f'{root}/{doc.id}'
    dr, patient = as_user(release, 'dr'), as_user(release, 'patient')
    assert dr.get(url + '/preview').status_code == 404
    assert dr.post(url + '/review', data={'action': 'approve'}).status_code == 409
    transport = worker.post
    attempts = []

    def disconnect(route, **kw):
        response = transport(route, **kw)
        if route.endswith('/result'):
            attempts.append(kw['json'])
            if len(attempts) == 1:
                raise ConnectionResetError()
        return response

    worker.post = disconnect
    assert worker.once()
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert post('result', dict(attempts[0], verdict='blocked')).status_code == 409
    assert doc.scan_status == 'clean' and doc.review_status == 'pending' and not doc.released
    assert dr.get(url + '/preview').status_code == 200
    assert dr.post(url + '/review', data={'action': 'release'}).status_code == 409
    decide(dr, root, doc, 'approve')
    assert patient.get(url + '/download').status_code == 404
    decide(dr, root, doc, 'release')
    assert patient.get(url + '/download').status_code == 200


def test_sleep_and_reclaim(pilot):
    post, doc, clock, worker, _ = pilot
    old = post('claim').json
    assert post('claim').status_code == 204
    clock[0] += timedelta(minutes=5)
    assert post('fetch', old).status_code == 409
    assert post('result', result(worker, old)).status_code == 409
    assert post('claim').status_code == 204
    clock[0] += timedelta(hours=12)
    new = post('claim').json
    assert new['lease'] != old['lease']
    assert post('fetch', new).status_code == 200
    assert post('result', result(worker, old)).status_code == 404
    assert post('result', result(worker, new, verdict='blocked')).status_code == 204
    assert doc.scan_status == 'blocked' and not doc.released


def test_restricted_rotation_and_revocation(pilot, release):
    post, doc, clock, worker, identity = pilot
    foreign = q.provision(release[2][2].institution_id)[1]
    job = post('claim').json
    assert post('claim', key=foreign).status_code == 204
    assert post('fetch', job, foreign).status_code == 404
    assert post('result', result(worker, job), foreign).status_code == 404
    rotated = q.change_credential(doc.institution_id, identity)
    assert post('fetch', job).status_code == 401
    assert post('result', result(worker, job), rotated).status_code == 404
    clock[0] += timedelta(hours=1)
    new = post('claim', key=rotated).json
    q.change_credential(doc.institution_id, identity, revoke=True)
    assert post('result', result(worker, new), rotated).status_code == 401
    assert post('fetch', new, rotated).status_code == 401
    assert doc.scan_status == 'pending'


def test_binding_and_corruption(pilot, release):
    post, doc, _, worker, _ = pilot
    job = post('claim').json
    for field in job:
        changed = dict(job, **{field: 999 if isinstance(job[field], int) else 'wrong'})
        assert post('fetch', changed).status_code == 404
        assert post('result', result(worker, changed)).status_code == 404
    release[0].extensions['document_storage'].objects[doc.storage_key] = b'tamper'
    assert post('fetch', job).status_code == 409
    assert post('result', result(worker, job)).status_code == 409
    assert doc.scan_status == 'pending'


def test_replaced_while_leased(pilot, release):
    post, doc, _, worker, _ = pilot
    job = post('claim').json
    assert send_document(as_user(release, 'dr'), path(release, 'documents'),
                         replacement=doc.id).status_code == 303
    assert post('fetch', job).status_code == 409
    assert post('result', result(worker, job)).status_code == 409


def test_signature_age(pilot):
    post, doc, _, worker, _ = pilot
    worker.signatures = lambda: worker.clock() - 86401
    assert not worker.once()
    job = post('claim').json
    assert post('fetch', job).status_code == 200
    for stamp in [worker.signatures(), worker.clock() + 1]:
        assert post('result', result(worker, job, signatures=stamp)).status_code == 409
    assert doc.scan_status == 'pending'


def test_interrupt_and_bounded_retries(pilot, tmp_path):
    post, doc, clock, worker, _ = pilot

    def interrupt(data):
        assert data.startswith(b'%PDF')
        raise InterruptedError()

    worker.scan = interrupt
    for delay in (*q.BACKOFF, 86400):
        assert not worker.once()
        assert not list(tmp_path.iterdir())
        assert post('claim').status_code == 204
        clock[0] += timedelta(seconds=delay)
    assert post('claim').status_code == 204
    job = db.session.get(q.Job, doc.id)
    assert job.attempts == 6 and job.state == 'exhausted' and doc.scan_status == 'pending'


def test_disconnect_poll_budget(pilot):
    _, _, _, worker, _ = pilot
    waits = []

    def offline(*args, **kw):
        raise TimeoutError()

    worker.post = offline
    worker.run(100, waits.append)
    assert waits == [120, 240, 480, 900, 900]


def test_hosted_guard(pilot, release):
    post, _, _, _, _ = pilot
    release[0].config['RAMOSOLO_STAGING'] = True
    assert post('claim').status_code == 404
    from document_services import uploads_enabled
    assert not uploads_enabled()


def test_competing_claims(pilot, release):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    _, doc, _, _, _ = pilot
    tokens = [q.provision(doc.institution_id)[1] for _ in range(2)]
    barrier = Barrier(2)

    def claim(token):
        client = release[0].test_client(use_cookies=False)
        barrier.wait(timeout=5)
        return client.post('/_pilot/scan/claim', json={},
                           headers={'Authorization': 'Bearer ' + token}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, tokens)) == [200, 204]
    assert db.session.get(q.Job, doc.id).attempts == 1


def test_superseded_replay(pilot, release):
    post, doc, _, worker, _ = pilot
    body = result(worker, post('claim').json)
    assert post('fetch', body).status_code == 200
    assert post('result', body).status_code == 204
    assert post('fetch', body).status_code == 409
    assert send_document(as_user(release, 'dr'), path(release, 'documents'),
                         replacement=doc.id).status_code == 303
    assert post('result', body).status_code == 409


def test_no_browser_auth_or_anonymous_access(pilot, release):
    route = '/_pilot/scan/claim'
    assert release[0].test_client().post(route, json={}).status_code == 401
    assert as_user(release, 'dr').post(route, json={}).status_code == 401
    assert release[0].test_client().get(route).status_code == 405


def test_cleanup_on_unwind(pilot, tmp_path, monkeypatch):
    import pilot_worker
    _, _, _, worker, _ = pilot
    handles = []
    temporary = pilot_worker.TemporaryFile

    def tracked(**kwargs):
        handle = temporary(**kwargs)
        handles.append(handle)
        return handle

    # Linux can unlink an open TemporaryFile immediately.
    monkeypatch.setattr(pilot_worker, 'TemporaryFile', tracked)

    def interrupt(data):
        assert len(handles) == 1 and not handles[0].closed
        raise KeyboardInterrupt()

    worker.scan = interrupt
    with pytest.raises(KeyboardInterrupt):
        worker.once()
    assert handles[0].closed
    assert not list(tmp_path.iterdir())


def test_credential_and_spool_separation(pilot, monkeypatch, caplog):
    import pilot_worker
    from cryptography.fernet import Fernet

    _, _, _, worker, _ = pilot
    secret = worker.headers['Authorization'].removeprefix('Bearer ').encode()
    key = Fernet.generate_key()
    monkeypatch.setattr(Fernet, 'generate_key', staticmethod(lambda: key))
    transport, temporary = worker.post, pilot_worker.TemporaryFile
    writes = []

    def inspect_post(route, **kwargs):
        assert '?' not in route and secret not in route.encode()
        assert secret not in str(kwargs['json']).encode()
        return transport(route, **kwargs)

    def scratch(**kwargs):
        handle = temporary(**kwargs)
        write = handle.write

        def capture(blob):
            writes.append(blob)
            return write(blob)

        handle.write = capture
        return handle

    monkeypatch.setattr(pilot_worker, 'TemporaryFile', scratch)
    worker.post = inspect_post
    assert worker.once()
    assert len(writes) == 1 and Fernet(key).decrypt(writes[0]).startswith(b'%PDF')
    for material in (secret, key):
        assert material not in writes[0] and material not in caplog.text.encode()


def test_synthetic_and_real_engine_labels_are_separate(pilot):
    post, doc, _, worker, _ = pilot
    job = post('claim').json
    assert post('result', dict(job, engine='ClamAV 1.4.7 daily/28218 main/63 bytecode/339',
                               signatures=worker.clock(), verdict='clean')).status_code == 400


def test_heartbeat_only_extends_a_live_fetched_lease(pilot):
    post, doc, clock, worker, _ = pilot
    job = post('claim').json
    start = clock[0]
    assert post('heartbeat', job).status_code == 409
    assert post('fetch', job).status_code == 200
    clock[0] += timedelta(minutes=4)
    assert post('heartbeat', dict(job, checksum='0' * 64)).status_code == 404
    assert post('heartbeat', job).status_code == 204
    db.session.expire_all()
    assert db.session.get(q.Job, doc.id).expires == start + timedelta(minutes=9)
    clock[0] += timedelta(minutes=4)
    assert post('heartbeat', job).status_code == 204
    db.session.expire_all()
    assert db.session.get(q.Job, doc.id).expires == start + 2 * q.LEASE
    clock[0] = start + 2 * q.LEASE
    assert post('heartbeat', job).status_code == 409
    assert post('result', result(worker, job)).status_code == 409
    assert doc.scan_status == 'pending' and not doc.released


def test_heartbeat_denial_stops_before_scanning(pilot):
    _, doc, _, worker, _ = pilot
    transport = worker.post
    def deny(path, **kw):
        if path.endswith('/heartbeat'):
            kw['headers'] = {}
        return transport(path, **kw)
    worker.post = deny
    worker.scan = lambda _: pytest.fail('unexpected scan')
    assert not worker.once() and worker.stopped
    assert doc.scan_status == 'pending' and not doc.released
