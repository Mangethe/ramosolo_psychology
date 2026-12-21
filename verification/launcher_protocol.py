"""Synthetic coordinator for launcher protocol tests."""
from dataclasses import dataclass
import time


@dataclass
class Outcome:
    code: str
    test_process: object = None
    scanner_process: object = None


def coordinate(start_test, start_scanner, deadline_seconds=300, clock=time.monotonic,
               sleep=time.sleep, interval=0.05):
    """Start both children, await test completion (which requires pipe handshake).

    Callbacks return owned process handles. Handles are stopped only on failure.
    """
    test = scanner = None
    deadline = clock() + deadline_seconds
    try:
        test = start_test()
        scanner = start_scanner()
        while clock() < deadline:
            code = test.poll()
            if code is not None:
                return Outcome('passed' if code == 0 else 'test_failed', test, scanner)
            if scanner.poll() not in (None, 0):
                _stop(test)
                return Outcome('scanner_exited_before_test', test, scanner)
            sleep(min(interval, max(0, deadline - clock())))
        _stop(test)
        _stop(scanner)
        return Outcome('startup_timeout', test, scanner)
    except Exception:
        _stop(test)
        _stop(scanner)
        return Outcome('startup_error', test, scanner)


def _stop(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except Exception:
            process.kill()


def connect_with_retry(connect, deadline_seconds=240, clock=time.monotonic,
                       sleep=time.sleep, interval=1):
    """Retry only absence of the server pipe; auth/ACL errors fail immediately."""
    deadline = clock() + deadline_seconds
    while True:
        try:
            return connect()
        except FileNotFoundError:
            remaining = deadline - clock()
            if remaining <= 0:
                raise TimeoutError('pipe_startup_timeout') from None
            sleep(min(interval, remaining))
