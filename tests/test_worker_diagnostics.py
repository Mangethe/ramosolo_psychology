"""Offline fixtures only. No network, real files, tokens or scanner sessions."""
from hashlib import sha256
import http.client
from io import BytesIO
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from pilot_diagnostics import run_observed
from pilot_https import Reply, StagingHTTPS, STAGING_HOST
from pilot_worker import PilotWorker


def synthetic_child(mode, spool):
    # Force the same boundary as the private launcher: a failed child exits 1.
    # An actual HTTP parser sees a valid chunked reply with no Content-Length.
    from pilot_diagnostics import emit
    emit('pipe', 'started')
    data = b'%PDF-local-only'
    job = {'checksum': sha256(b'{}').hexdigest() if mode == 'chunked' else sha256(data).hexdigest()}

    def request(path, **kwargs):
        if mode == 'dns':
            import socket
            raise socket.gaierror('must-not-escape')
        if mode == 'chunked' and path.endswith('/claim'):
            wire = BytesIO(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
                           b'Transfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n')
            response = http.client.HTTPResponse(SimpleNamespace(makefile=lambda *_: wire))
            response.begin()
            assert response.chunked and response.length is None
            with patch('pilot_https.http.client.HTTPSConnection') as connection:
                connection.return_value.getresponse.return_value = response
                return StagingHTTPS(STAGING_HOST).post(path, **kwargs)
        if path.endswith('/claim'):
            return SimpleNamespace(status_code=200, get_json=lambda: job)
        if path.endswith('/fetch'):
            return Reply(200, data)
        return Reply(204, b'')

    def scan(_):
        if mode == 'scan_timeout':
            raise TimeoutError('must-not-escape')
        return 'clean'

    worker = PilotWorker(request, 'synthetic', spool, lambda: 123, scan, clock=lambda: 123)
    worker.diagnostics = True
    return worker.once()


@pytest.mark.parametrize('mode,point,reason,rc', [
    ('chunked', 'checksum', 'unexpected', 1),
    ('dns', 'claim', 'dns', 1),
    ('scan_timeout', 'scan', 'timeout', 1),
    ('success', 'result', 'ok', 0),
])
def test_synthetic_process(mode, point, reason, rc, tmp_path):
    report = run_observed([sys.executable, '-I', '-B', __file__, mode, str(tmp_path)], timeout=20)
    assert (report['stage'], report['category'], report['exit_code']) == (point, reason, rc)
    assert report['elapsed_ms'] >= 0
    assert not list(tmp_path.iterdir())
    assert 'must-not-escape' not in repr(report)
    if mode == 'chunked':
        assert ('claim', 'started', None) in report['events']
        assert ('fetch', 'started', None) in report['events']
        assert not any(stage == 'scan' for stage, _, _ in report['events'])


def test_timeout_discards_untrusted_output(monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(['private'], 1, output=(
            b'pilot-event scan started -\nprivate\npilot-event private ok 200\n'
            b'pilot-event result private -\npilot-event claim http 403 private\n'),
            stderr=b'private')

    monkeypatch.setattr(subprocess, 'run', timeout)
    report = run_observed([], timeout=1)
    assert report['exit_code'] is None and report['category'] == 'timeout'
    assert report['events'] == [('scan', 'started', None)]
    assert 'private' not in repr(report)


if __name__ == '__main__':
    try:
        passed = synthetic_child(sys.argv[1], Path(sys.argv[2]))
    except Exception:
        passed = False
    sys.exit(0 if passed else 1)
