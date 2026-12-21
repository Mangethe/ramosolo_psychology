"""Synthetic scanner responses only. No ClamAV installation needed."""
from hashlib import sha256
import json
import pytest
import re

from clamav_adapter import ClamAVAdapter, classify

REPORT = b"""stdin: OK

----------- SCAN SUMMARY -----------
Known viruses: 3600000
Engine version: 1.4.7
Scanned directories: 0
Scanned files: 1
Infected files: 0
Data scanned: 0.00 MB
Data read: 0.01 MB (ratio 0.00:1)
Time: 10.000 sec (0 m 10 s)
Start Date: 2026:12:21 09:00:00
End Date: 2026:12:21 09:00:10
"""
LABEL = 'ClamAV 1.4.7 daily/28218 main/63 bytecode/339'


def test_windows_147_aligned_end_date():
    aligned = REPORT.replace(b'End Date: ', b'End Date:   ').replace(b'\n', b'\r\n')
    assert classify(0, aligned, '1.4.7') == 'clean'
    for bad in (b'End Date:  ', b'End Date:    ', b'End Date: \t', b'End Date:   invalid'):
        assert classify(0, REPORT.replace(b'End Date: ', bad), '1.4.7') == 'error'
    assert classify(0, aligned + b'WARNING: skipped\r\n', '1.4.7') == 'error'


def test_simulated_report():
    assert classify(0, REPORT, '1.4.7') == 'clean'
    assert classify(1, b'stdin: Synthetic.Test FOUND', '1.4.7') == 'blocked'


@pytest.mark.parametrize('status,data', [
    (0, REPORT + b'WARNING: skipped\n'), (0, REPORT + b'Unknown: 1\n'),
    (0, REPORT.replace(b'files: 1', b'files: 0')), (0, REPORT.replace(b'viruses: 3600000', b'viruses: 0')),
    (0, REPORT.replace(b'1.4.7', b'1.5.5')), (0, REPORT.replace(b'OK', b'FOUND')),
    (0, REPORT.replace(b'Infected files: 0', b'Infected files: 1')),
    (0, REPORT + b'Scanned files: 1\n'), (0, REPORT.split(b'Time:')[0]),
    (0, REPORT + b'\xff'), (2, REPORT), (-1, REPORT), (True, REPORT), (0, b'stdin: OK'),
    (1, b'Heuristics.Limits.Exceeded FOUND'), (1, b'UNKNOWN'),
])
def test_never_clean_on_uncertain_result(status, data):
    assert classify(status, data, '1.4.7') != 'clean'


class FakePipe:
    def __init__(self):
        self.response = dict(engine=LABEL, stamp=100000)
        self.closed = False

    def send_bytes(self, payload):
        self.packet = payload

    def poll(self, timeout):
        return not self.closed

    def recv_bytes(self, limit):
        return json.dumps(self.response).encode()

    def close(self):
        self.closed = True


@pytest.mark.parametrize('stamp', [0, 100002, None, True, '100000'])
def test_invalid_or_stale_metadata(stamp):
    pipe = FakePipe()
    pipe.response['stamp'] = stamp
    assert ClamAVAdapter(pipe, clock=lambda: 100001).signatures() is None


def test_receipt_must_match():
    pipe = FakePipe()
    av = ClamAVAdapter(pipe, clock=lambda: 100001)
    assert av.signatures() == 100000
    data = b'%PDF-fixture'
    original = dict(pipe.response, digest=sha256(data).hexdigest(), cleanup=True, verdict='clean', code=0)
    pipe.response = original
    assert av.scan(data) == 'clean'
    assert pipe.packet == b'scan\n' + data
    for changes in [dict(digest='wrong'), dict(engine='other'), dict(stamp=99999), dict(cleanup=False),
                    dict(verdict='unknown'), dict(code=1), dict(code=None), dict(limit=True,verdict='error')]:
        pipe.response = dict(original, **changes)
        assert av.scan(data) == 'error'
    pipe.closed = True
    assert av.signatures() is None and av.engine is None
