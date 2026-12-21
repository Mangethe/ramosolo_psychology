"""PYTEST_DONT_REWRITE
Opt-in only. Requires a matching restricted local runtime and ephemeral PostgreSQL.
"""
import os
import sys
import time

import psycopg
import pytest
from sqlalchemy.engine import make_url

from clamav_adapter import ClamAVAdapter
from extensions import db
from scan_https_server import network
from pilot_pipe import scanner_connection
from pilot_worker import PilotWorker
import pilot_queue as queue
from test_independent_postgres import isolated_database, local_pg
from test_patient_overview_release import synthetic_file, send_document, recent_document
from test_scan_postgres import ROOT_URL, prepare, rehearse, portal, browser, review


@pytest.mark.skipif(sys.platform != 'win32' or not os.getenv('RAMOSOLO_CLAM_SESSION'),
                    reason='Needs an explicitly launched restricted Windows ClamAV process')
def test_real_adapter(isolated_database, tmp_path):
    url = make_url(isolated_database)
    web = url.set(username='scan_web')
    data, objects = synthetic_file(), {}
    with psycopg.connect(isolated_database, autocommit=True) as owner:
        assert owner.execute('SHOW server_version_num').fetchone()[0] == '170012'
        assert int(owner.execute('SHOW server_version_num').fetchone()[0]) == 170012
        prepare(owner)
        with portal(web, objects, data, clamav=True) as app:
            dr = browser(app, 1)
            assert send_document(dr, ROOT_URL, data=data).status_code == 303
        rehearse(owner)
        with portal(url, objects, data, clamav=True):
            identity, token = queue.provision(1)
        with scanner_connection(os.environ['RAMOSOLO_CLAM_SESSION'], os.environ['RAMOSOLO_CLAM_SID']) as pipe:
            adapter = ClamAVAdapter(pipe)
            for mode in ('interrupt', 'timeout', 'limit', 'scan'):
                with portal(web, objects, data, clamav=True) as app:
                    dr, patient = browser(app, 1), browser(app, 4)
                    assert send_document(dr, ROOT_URL, data=data).status_code == 303
                    doc = recent_document()
                    index = doc.id
                    link = f'{ROOT_URL}/{index}'
                    assert review(dr, index, 'scan') == 303
                    assert patient.get(link + '/download').status_code == 404
                    adapter.last = None
                    with network(web, objects, data, clamav=True) as (client, _):
                        worker = PilotWorker.with_clamav(client.post, token, tmp_path, adapter, exercise=mode)
                        done = worker.once()
                    reply = adapter.last or {}
                    print(mode, adapter.engine, adapter.stamp, 'exit', reply.get('code'),
                          'cleanup', reply.get('cleanup'), 'verdict', reply.get('verdict'),
                          'reason', reply.get('reason'), flush=True)
                    assert reply.get('cleanup') and not list(tmp_path.iterdir())
                    assert 0 <= time.time() - adapter.stamp <= 86400
                    db.session.expire_all()
                    assert doc.review_status == 'pending' and not doc.released
                    assert review(dr, index, 'release') == 409
                    if mode != 'scan':
                        assert reply['code'] == {'interrupt': -2, 'timeout': -1, 'limit': 1}[mode]
                        assert mode != 'limit' or reply['limit']
                        assert not done and doc.scan_status == 'pending'
                        assert db.session.get(queue.Job, index).state == 'waiting'
                        assert dr.get(link + '/preview').status_code == 404
                        assert review(dr, index, 'approve') == 409
                        assert patient.get(link + '/download').status_code == 404
                        assert review(dr, index, 'reject') == 303
                        continue
                    assert done and doc.scan_status == 'clean' and doc.scan_engine == adapter.engine
                    assert db.session.get(queue.Job, index).signatures == adapter.stamp
                    assert dr.get(link + '/preview').status_code == 200
                    assert patient.get(link + '/download').status_code == 404
                    if os.getenv('RAMOSOLO_STOP_AT_REVIEW') == '1':
                        assert doc.review_status == 'pending' and not doc.released
                        return
                    assert review(dr, index, 'approve') == 303
                    assert patient.get(link + '/download').status_code == 404
                    assert review(dr, index, 'release') == 303
                    assert patient.get(link + '/download').data == data
