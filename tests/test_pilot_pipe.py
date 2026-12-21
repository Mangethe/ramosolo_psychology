import sys
import json
from hashlib import sha256
from pathlib import Path

import pytest

from pilot_pipe import validate_ready
from verification.launcher_protocol import coordinate

if sys.platform == "win32":
    from verification.clamav_runtime import connect_with_retry
else:
    from verification.launcher_protocol import connect_with_retry


SESSION = '0123456789abcdef0123456789abcdef'
SID = 'S-1-5-21-1-2-3-1001'


def packet(session=SESSION, sid=SID):
    return json.dumps({'kind': 'ready', 'session': session, 'sid': sid}).encode('ascii')


def test_ready_handshake_accepts_exact_identity_and_session():
    validate_ready(packet(), SESSION, SID)


def test_runtime_package_manifest_matches_source_files():
    root = Path(__file__).resolve().parents[1]
    package = root / 'runtime-package' / '1.0.1'
    manifest = json.loads((package / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['version'] == 'ramosolo-local-clamav-1.0.1'
    assert manifest['third_party_dependencies'] == []
    for name, digest in manifest['files'].items():
        payload = (package / name).read_bytes()
        assert sha256(payload).hexdigest() == digest
    assert (package / 'clamav_runtime.py').read_bytes() == (root / 'verification' / 'clamav_runtime.py').read_bytes()
    assert (package / 'clamav_adapter.py').read_bytes() == (root / 'clamav_adapter.py').read_bytes()


@pytest.mark.parametrize('payload', [packet(session='f' * 32), packet(sid='S-1-5-21-9-8-7-1002'), b'not-json'])
def test_ready_handshake_rejects_wrong_session_or_identity(payload):
    with pytest.raises(PermissionError):
        validate_ready(payload, SESSION, SID)


class Child:
    def __init__(self, sequence=()):
        self.sequence = list(sequence)
        self.stopped = False
        self.killed = False

    def poll(self):
        if self.sequence:
            return self.sequence.pop(0)
        return None

    def terminate(self):
        self.stopped = True

    def wait(self, timeout):
        return None

    def kill(self):
        self.killed = True


def test_launcher_starts_test_before_scanner_and_waits_for_handshake_backed_test():
    events = []
    test, scanner = Child([None, None, 0]), Child([None, None, None])
    result = coordinate(lambda: events.append('test') or test,
                        lambda: events.append('scanner') or scanner,
                        interval=0, clock=iter([0, 0, 0, 0, 0, 0, 0, 0]).__next__, sleep=lambda _: None)
    assert events == ['test', 'scanner']
    assert result.code == 'passed'


def test_scanner_startup_before_pipe_server_retries_only_pipe_absence():
    attempts = iter([FileNotFoundError(), FileNotFoundError(), 'connected'])
    delays = []
    def connect():
        item = next(attempts)
        if isinstance(item, Exception):
            raise item
        return item
    result = connect_with_retry(connect, interval=0.25, sleep=delays.append,
                                clock=iter([0, 0, 0, 0, 0, 0]).__next__)
    assert result == 'connected'
    assert delays == [0.25, 0.25]


def test_pipe_authentication_or_permission_failure_is_not_retried():
    calls = []
    def denied():
        calls.append(1)
        raise PermissionError('access denied')
    with pytest.raises(PermissionError):
        connect_with_retry(denied, sleep=lambda _: pytest.fail('must not retry'))
    assert calls == [1]


def test_pipe_startup_retry_has_a_fixed_deadline():
    ticks = iter([0, 0, 1, 1])
    with pytest.raises(TimeoutError, match='pipe_startup_timeout'):
        connect_with_retry(lambda: (_ for _ in ()).throw(FileNotFoundError()),
                           deadline_seconds=0.5, clock=lambda: next(ticks),
                           sleep=lambda _: None, interval=1)


def test_launcher_times_out_and_terminates_only_its_owned_children():
    test, scanner = Child(), Child()
    ticks = iter([0, 0, 0, 2, 2])
    result = coordinate(lambda: test, lambda: scanner, deadline_seconds=1,
                        clock=lambda: next(ticks), sleep=lambda _: None)
    assert result.code == 'startup_timeout'
    assert test.stopped and scanner.stopped


def test_launcher_stops_test_if_scanner_exits_during_startup():
    test, scanner = Child(), Child([17])
    result = coordinate(lambda: test, lambda: scanner, interval=0, clock=lambda: 0, sleep=lambda _: None)
    assert result.code == 'scanner_exited_before_test'
    assert test.stopped
