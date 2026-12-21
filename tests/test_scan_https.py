"""PYTEST_DONT_REWRITE
HTTPS and PostgreSQL are real. This test uses a deterministic synthetic verdict.
"""
import ssl
import time

import psycopg
import pytest
from sqlalchemy.engine import make_url

from extensions import db
import pilot_queue as queue
from pilot_https import LocalHTTPS
from pilot_worker import PilotWorker
from scan_https_server import certificate, network
from test_independent_postgres import isolated_database, local_pg
from test_patient_overview_release import synthetic_file, send_document, recent_document
from test_scan_postgres import ROOT_URL, prepare, rehearse, portal, browser, review


def test_worker_network(isolated_database, tmp_path):
    url = make_url(isolated_database)
    web = url.set(username='scan_web')
    data, objects = synthetic_file(), {}
    with psycopg.connect(isolated_database, autocommit=True) as owner:
        prepare(owner)
        with portal(web, objects, data) as app:
            assert send_document(browser(app, 1), ROOT_URL, data=data).status_code == 303
            index = recent_document().id
        rehearse(owner)
        with portal(url, objects, data):
            identity, token = queue.provision(1)
        with portal(web, objects, data) as app:
            assert review(browser(app, 1), index, 'scan') == 303

        def call(client, key, action, body=None):
            return client.post('/_pilot/scan/' + action, json=body or {},
                               headers={'Authorization': 'Bearer ' + key})

        with network(web, objects, data) as (client, pem):
            port = client.port
            with pytest.raises(ssl.SSLCertVerificationError):
                call(LocalHTTPS(port, pem), token, 'claim')
            with pytest.raises(ssl.SSLCertVerificationError):
                call(LocalHTTPS(port, certificate()[0], host='localhost'), token, 'claim')
            old = call(client, token, 'claim').get_json()
            assert call(client, token, 'heartbeat', old).status_code == 409
            assert call(client, token, 'fetch', dict(old, version=99)).status_code == 404
            assert call(client, token, 'fetch', old).data == data
            assert call(client, token, 'fetch', old).status_code == 409

        with pytest.raises(OSError):
            call(client, token, 'heartbeat', old)
        with network(web, objects, data, port=port) as (client, pem):
            before = owner.execute('SELECT expires FROM ramosolo.pilot_jobs WHERE document=%s', (index,)).fetchone()
            assert call(client, token, 'heartbeat', old).status_code == 204
            after = owner.execute('SELECT expires FROM ramosolo.pilot_jobs WHERE document=%s', (index,)).fetchone()
            assert after[0] > before[0]
            with portal(url, objects, data):
                rotated = queue.change_credential(1, identity)
            assert call(client, token, 'heartbeat', old).status_code == 401
            assert call(client, rotated, 'heartbeat', old).status_code == 404
            assert call(client, rotated, 'result', old).status_code == 404
            owner.execute("UPDATE ramosolo.pilot_jobs SET expires=timezone('UTC',now())-interval '2 minutes' WHERE document=%s", (index,))

        with network(web, objects, data, fault='delay') as (client, pem):
            slow = LocalHTTPS(client.port, pem, host='localhost', timeout=0.25)
            with pytest.raises(TimeoutError):
                call(slow, rotated, 'heartbeat', old)
            time.sleep(1.1)

        with network(web, objects, data, fault='drop') as (client, pem):
            attempts = []
            def post(path, **kw):
                if path.endswith('/result'):
                    attempts.append(kw['json'])
                return client.post(path, **kw)
            worker = PilotWorker(post, rotated, tmp_path, lambda: int(time.time()),
                                 lambda content: 'clean' if content == data else 'error')
            assert worker.once()
            assert len(attempts) == 2 and attempts[0] == attempts[1]
            result = attempts[0]
            assert result['lease'] != old['lease']
            assert call(client, rotated, 'result', dict(result, verdict='blocked')).status_code == 409
            assert call(client, rotated, 'result', dict(result, lease=old['lease'])).status_code == 404
            assert call(client, rotated, 'heartbeat', result).status_code == 409
            assert call(client, rotated, 'claim').status_code == 204
            assert call(client, rotated, 'result', result).status_code == 204
            with portal(url, objects, data):
                queue.change_credential(1, identity, revoke=True)
            assert call(client, rotated, 'result', result).status_code == 401
        with portal(web, objects, data) as app:
            doc = db.session.get(queue.Document, index)
            assert doc.scan_status == 'clean' and doc.review_status == 'pending' and not doc.released
            assert db.session.get(queue.Job, index).attempts == 2
            assert review(browser(app, 1), index, 'release') == 409
            assert browser(app, 4).get(f'{ROOT_URL}/{index}/download').status_code == 404
        assert not list(tmp_path.iterdir())
