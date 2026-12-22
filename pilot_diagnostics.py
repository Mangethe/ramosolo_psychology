"""Allowlisted one-shot worker diagnostics. Never forward child output or exceptions."""
import re
import socket
import ssl
import subprocess
import time


class ResponseFormatError(OSError):
    """The transport rejected the HTTP envelope before returning a reply."""


def category(error):
    for kind, label in ((ResponseFormatError, 'response_format'), (TimeoutError, 'timeout'),
                        (socket.gaierror, 'dns'), (ssl.SSLError, 'tls'),
                        (PermissionError, 'permission'), (EOFError, 'eof'), (OSError, 'io')):
        if isinstance(error, kind):
            return label
    return 'unexpected'


STAGES = ('startup', 'pipe', 'budget', 'signatures', 'claim', 'decode', 'fetch',
          'checksum', 'heartbeat', 'spool', 'scan', 'result', 'cleanup', 'complete')
CATEGORIES = ('started', 'ok', 'response_format', 'timeout', 'dns', 'tls', 'permission',
              'eof', 'io', 'unexpected', 'window', 'unavailable', 'http', 'invalid',
              'scanner_error', 'limit', 'blocked', 'cleanup_failed')


def emit(stage, reason, code=None):
    if stage not in STAGES or reason not in CATEGORIES:
        return
    value = code if type(code) is int and -2 <= code <= 599 else '-'
    try:
        print('pilot-event', stage, reason, value, flush=True)
    except OSError:
        pass  # Losing the parent stream cannot change a scan verdict.


def run_observed(command, *, timeout, **kwargs):
    """Parent of the one-shot worker. Return only parsed events and actual process status."""
    started = time.monotonic()
    try:
        proc = subprocess.run(command, capture_output=True, timeout=timeout, **kwargs)
        output, rc = proc.stdout, proc.returncode
        reason = 'exit' if rc else 'ok'
    except subprocess.TimeoutExpired as exc:
        output, rc, reason = exc.stdout or b'', None, 'timeout'
    except OSError as exc:
        output, rc, reason = b'', None, category(exc)
    events = []
    for line in output.splitlines():
        match = re.fullmatch(rb'pilot-event ([a-z]+) ([a-z_]+) (-|-?[0-9]{1,3})', line)
        if not match:
            continue
        stage, label, value = (field.decode('ascii') for field in match.groups())
        if stage in STAGES and label in CATEGORIES:
            events.append((stage, label, None if value == '-' else int(value)))
    stage = events[-1][0] if events else 'startup'
    if reason == 'exit':
        for point, label, _ in reversed(events):
            if label not in ('ok', 'started'):
                stage, reason = point, label
                break
    return dict(stage=stage, exit_code=rc, category=reason,
                elapsed_ms=int((time.monotonic() - started) * 1000), events=events)
