"""PYTEST_DONT_REWRITE
Disposable loopback PostgreSQL only. No external URL or scanner."""
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
import multiprocessing
import os
import time

import psycopg
import pytest
from sqlalchemy.engine import make_url

from app import create_app
from extensions import db
from models import User
import pilot_queue as queue
from test_independent_postgres import isolated_database, local_pg, migration, ROOT
from test_medical import login_fixture
from test_patient_overview_release import MemoryStorage, synthetic_file, send_document, recent_document
from test_staging_overview_integration import booking_guards, REVIEW, RESTRICTED_ROLES

ROOT_URL = '/med/patients/1/documents'


def prepare(owner):
    number = owner.execute('SHOW server_version_num').fetchone()[0]
    print('Isolated scan rehearsal server_version_num', number)
    if os.getenv('RAMOSOLO_SCAN_REQUIRE_1712'):
        assert number == '170012'
    owner.execute((ROOT / 'tests/fixtures/ramosolo_live_fixture.sql').read_text(encoding='utf-8'))
    owner.execute((ROOT / REVIEW / 'reconciliation_constraints_preflight.sql').read_text(encoding='utf-8'))
    owner.execute('SET ROLE postgres')
    for n in range(10, 18):
        owner.execute(migration(n))
    owner.execute('RESET ROLE')
    owner.execute('CREATE ROLE service_role NOLOGIN; CREATE ROLE authenticator NOLOGIN')
    for name in ('verification/runtime_roles.sql', REVIEW + 'runtime_permissions_followup.sql',
                 REVIEW + 'clinical_integrity_draft.sql'):
        owner.execute((ROOT / name).read_text(encoding='utf-8'))
    for n in range(18, 22):
        owner.execute(migration(n))
    owner.execute('''INSERT INTO ramosolo.account_verifications(user_id,verified_email,verified_at)
                     SELECT id,email,1 FROM ramosolo.users WHERE id IN (1,4)''')
    owner.execute('CREATE ROLE scan_web LOGIN INHERIT NOBYPASSRLS; GRANT ramosolo_app_runtime TO scan_web')


def snapshot(owner):
    tables = ('patients', 'appointments', 'admissions', 'booking_requests', 'users',
              'clinical_records', 'patient_permissions', 'patient_documents')
    records = [owner.execute(f'SELECT * FROM ramosolo.{name} ORDER BY id').fetchall() for name in tables]
    grants = owner.execute("""SELECT relname, relacl::text, relrowsecurity FROM pg_class
        WHERE relnamespace='ramosolo'::regnamespace AND relname NOT LIKE 'pilot_%'
        AND relkind IN ('r','S') ORDER BY relname""").fetchall()
    return records, grants, booking_guards(owner)


def rehearse(owner):
    sql = migration(22)
    before = snapshot(owner)
    assert before[0][-1] and {'appointment_capacity_guard', 'appointment_assignment_scope'} <= {
        row[0] for row in before[-1]}
    with pytest.raises(psycopg.errors.DivisionByZero):
        owner.execute(sql.replace('COMMIT;', 'SELECT 1/0; COMMIT;'))
    owner.execute('ROLLBACK')
    assert owner.execute("""SELECT to_regclass('ramosolo.pilot_workers'),
                         to_regclass('ramosolo.pilot_jobs')""").fetchone() == (None, None)
    assert snapshot(owner) == before
    owner.execute(sql)
    owner.execute(sql)
    assert snapshot(owner) == before
    with pytest.raises(psycopg.Error) as rejected:
        owner.execute('UPDATE ramosolo.appointments SET institution_id=2 WHERE id=1')
    assert rejected.value.sqlstate in ('23503', '23514', 'P0001')
    assert snapshot(owner) == before
    for table in ('ramosolo.pilot_workers', 'ramosolo.pilot_jobs'):
        assert owner.execute("""SELECT relrowsecurity,has_table_privilege('scan_web',oid,'SELECT'),
            has_table_privilege('scan_web',oid,'DELETE,TRUNCATE') FROM pg_class
            WHERE oid=to_regclass(%s)""", (table,)).fetchone() == (True, True, False)
        for role in RESTRICTED_ROLES:
            assert not owner.execute("""SELECT has_table_privilege(%s,%s,
                'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')""", (role, table)).fetchone()[0]
    assert owner.execute("""SELECT has_column_privilege('scan_web','ramosolo.pilot_workers','digest','UPDATE'),
        has_table_privilege('scan_web','ramosolo.pilot_workers','INSERT')""").fetchone() == (False, False)


@contextmanager
def portal(url, objects, data, *, clamav=False):
    assert url.host == '127.0.0.1' and url.database.startswith('qa_')
    app = create_app(dict(TESTING=True, SECRET_KEY='synthetic-queue-only',
        SQLALCHEMY_DATABASE_URI=url.set(drivername='postgresql+psycopg').render_as_string(),
        SQLALCHEMY_ENGINE_OPTIONS={'hide_parameters': True}, DB_SCHEMA='ramosolo',
        WTF_CSRF_ENABLED=False, AUTH_REQUIRE_STAFF_MFA=False, PATIENT_OVERVIEW_ENABLED=True,
        DOCUMENT_UPLOADS_ENABLED=True, RAMOSOLO_STAGING=False, PRODUCTION=False))
    store = MemoryStorage()
    store.objects = objects
    app.extensions['document_storage'] = store
    with app.app_context():
        queue.install([sha256(data).hexdigest()], clamav=clamav)
        try:
            yield app
        finally:
            db.session.remove()
            db.engine.dispose()


def browser(app, uid):
    from flask import g
    g.pop("_login_user", None)
    client = app.test_client()
    login_fixture(client, db.session.get(User, uid), institution_id=1)
    return client


def request(app, token, action, body=None):
    return app.test_client(use_cookies=False).post('/_pilot/scan/' + action,
        json=body or {}, headers={'Authorization': 'Bearer ' + token})


def child(url, objects, data, token, action, body, barrier):
    # Spawn arguments pass through multiprocessing pipes, never a command line.
    with portal(url, objects, data) as app:
        barrier.wait(timeout=45)
        response = request(app, token, action, body)
        return os.getpid(), response.status_code, response.get_json(silent=True) if action == 'claim' else None


def race(url, objects, data, tokens, action, body=None):
    ctx = multiprocessing.get_context('spawn')
    with ctx.Manager() as manager, ProcessPoolExecutor(2, mp_context=ctx) as pool:
        barrier = manager.Barrier(2)
        futures = [pool.submit(child, url, objects, data, key, action, body, barrier) for key in tokens]
        results = [f.result(timeout=90) for f in futures]
    assert results[0][0] != results[1][0]
    return results


def review(client, doc_id, action):
    return client.post(f'{ROOT_URL}/{doc_id}/review', data={'action': action}).status_code


def test_durable_queue(isolated_database):
    url = make_url(isolated_database)
    web = url.set(username='scan_web')
    objects, data = {}, synthetic_file()
    with psycopg.connect(isolated_database, autocommit=True) as owner:
        prepare(owner)
        with portal(web, objects, data) as app:
            dr = browser(app, 1)
            assert send_document(dr, ROOT_URL, data=data).status_code == 303
            first = recent_document().id
        rehearse(owner)
        with portal(url, objects, data):
            workers = [queue.provision(1) for _ in range(2)]
            foreign = queue.provision(2)[1]
            for ident, token in workers:
                verifier = owner.execute('SELECT digest FROM ramosolo.pilot_workers WHERE id=%s',
                                         (ident,)).fetchone()[0]
                assert verifier == sha256(token.encode()).hexdigest()
        with portal(web, objects, data) as app:
            dr = browser(app, 1)
            assert review(dr, first, 'scan') == 303
            assert review(dr, first, 'approve') == 409
            assert dr.get(f'{ROOT_URL}/{first}/preview').status_code == 404
        tokens = [w[1] for w in workers]
        claims = race(web, objects, data, tokens, 'claim')
        assert sorted(row[1] for row in claims) == [200, 204]
        index = next(i for i, row in enumerate(claims) if row[1] == 200)
        job = claims[index][2]
        ident, token = workers[index]
        other = tokens[1-index]
        owner.execute(migration(22))  # rerun with an outstanding lease
        assert owner.execute('SELECT state, attempts FROM ramosolo.pilot_jobs').fetchall() == [('leased', 1)]
        reads = race(web, objects, data, [token, token], 'fetch', job)
        assert sorted(row[1] for row in reads) == [200, 409]
        old = dict(job, signatures=int(time.time()), verdict='clean')
        with portal(web, objects, data) as app:
            assert request(app, foreign, 'claim').status_code == 204
            assert request(app, foreign, 'fetch', job).status_code == 404
            assert request(app, foreign, 'result', old).status_code == 404
            owner.execute("UPDATE ramosolo.pilot_jobs SET expires=timezone('UTC',now())-interval '2 minutes'")
            assert request(app, token, 'result', old).status_code == 409
            new = request(app, token, 'claim').json
            assert new['lease'] != job['lease']
            assert request(app, token, 'result', old).status_code == 404
            assert request(app, token, 'fetch', new).data == data
        with portal(url, objects, data):
            queue.change_credential(1, ident, revoke=True)
        with portal(web, objects, data) as app:
            assert request(app, token, 'result', dict(old, **new)).status_code == 401
            owner.execute("UPDATE ramosolo.pilot_jobs SET expires=timezone('UTC',now())-interval '6 minutes'")
            current = request(app, other, 'claim').json
            assert request(app, other, 'fetch', current).data == data
            dr = browser(app, 1)
            assert send_document(dr, ROOT_URL, replacement=first, data=data).status_code == 303
            second = recent_document().id
            assert request(app, other, 'result', dict(old, **current)).status_code == 409
            assert review(dr, first, 'approve') == 409
            assert review(dr, second, 'scan') == 303
            owner.execute("UPDATE ramosolo.pilot_jobs SET expires=timezone('UTC',now())-interval '1 hour' WHERE document=%s", (first,))
            job = request(app, other, 'claim').json
            assert job['document'] == second and job['version'] == 2
            assert request(app, other, 'fetch', job).data == data
        body = dict(job, verdict='clean', signatures=int(time.time()))
        results = race(web, objects, data, [other, other], 'result', body)
        assert [row[1] for row in results] == [204, 204]
        with portal(web, objects, data) as app:
            state = """SELECT xmin::text, scan_status,review_status,released FROM ramosolo.patient_documents
                       WHERE id=%s"""
            row = owner.execute(state, (second,)).fetchone()
            assert row[1:] == ('clean', 'pending', False)
            assert request(app, other, 'result', body).status_code == 204
            assert request(app, other, 'result', dict(body, verdict='blocked')).status_code == 409
            assert owner.execute(state, (second,)).fetchone() == row
            dr, patient = browser(app, 1), browser(app, 4)
            download = f'{ROOT_URL}/{second}/download'
            assert review(dr, second, 'release') == 409
            assert review(dr, second, 'approve') == 303
            assert patient.get(download).status_code == 404
            assert review(dr, second, 'release') == 303
            assert patient.get(download).data == data
            assert owner.execute(state, (first,)).fetchone()[1:] == ('pending', 'pending', False)
