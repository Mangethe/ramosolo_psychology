"""Bounded, single-job synthetic polling loop. Transport is injected, never a live URL."""
from hashlib import sha256
from tempfile import TemporaryFile
import time
import re

from cryptography.fernet import Fernet

from pilot_diagnostics import category, emit


class PilotWorker:
    def __init__(self, post, token, spool, signatures, scan, clock=time.time):
        self.post = post
        self.headers = {'Authorization': 'Bearer ' + token}
        self.spool = spool.resolve(strict=True)
        if any('onedrive' in part.casefold() for part in self.spool.parts):
            raise ValueError('Use an isolated local directory')
        self.signatures = signatures
        self.scan = scan
        self.clock = clock
        # Staging tokens bind their absolute deadline into the stored digest.
        match = re.fullmatch(r'([0-9]{10})\.[A-Za-z0-9_-]{32}', token)
        self.deadline = int(match[1]) if match else None
        self.adapter = None
        self.delay = 60
        self.stopped = False
        self.diagnostics = True
        self.stage = 'startup'

    def event(self, stage, reason='started', code=None):
        self.stage = stage
        if self.diagnostics:
            emit(stage, reason, code)

    @classmethod
    def with_clamav(cls, post, token, spool, adapter, *, exercise='scan'):
        worker = cls(post, token, spool, adapter.signatures,
                     lambda data: adapter.scan(data, exercise=exercise))
        worker.adapter = adapter
        return worker

    def available(self, reserve):
        if self.deadline is not None and self.clock() + reserve >= self.deadline:
            self.stopped = True
            self.event('budget', 'window')
        return not self.stopped

    def call(self, action, body):
        if not self.available(30):
            raise TimeoutError('Worker window closed')
        self.event(action)
        response = self.post('/_pilot/scan/' + action, json=body, headers=self.headers)
        if not self.available(0):
            raise TimeoutError('Worker window closed')
        expected = 200 if action in ('claim', 'fetch') else 204
        self.event(action, 'ok' if response.status_code == expected else 'http', response.status_code)
        if response.status_code in (401, 403):
            self.stopped = True
        return response

    def once(self):
        self.event('budget')
        try:
            return self._once()
        except Exception as exc:
            self.event(self.stage, category(exc))
            raise

    def _once(self):
        # Two 180s pipe waits and five HTTP calls of up to 30s each.
        if not self.available(510):
            return False
        self.event('signatures')
        stamp = self.signatures()
        if type(stamp) is not int or not 0 <= self.clock() - stamp <= 86400:
            self.event('signatures', 'unavailable')
            return False
        if not self.available(330):
            return False
        claim = self.call('claim', {})
        if claim.status_code != 200:
            return False
        self.event('decode')
        job = claim.get_json()
        fetched = self.call('fetch', job)
        if fetched.status_code != 200:
            return False
        self.event('checksum')
        data = fetched.data
        if len(data) > 2097152 or sha256(data).hexdigest() != job['checksum']:
            self.event('checksum', 'invalid')
            return False
        if self.call('heartbeat', job).status_code != 204:
            return False
        self.event('spool')
        cipher = Fernet(Fernet.generate_key())
        try:
            with TemporaryFile(dir=self.spool) as temp:
                temp.write(cipher.encrypt(data))
                temp.seek(0)
                if not self.available(240):
                    return False
                self.event('scan')
                verdict = self.scan(cipher.decrypt(temp.read()))
            if verdict not in ('clean', 'blocked'):
                verdict = 'error'
            if self.diagnostics:
                report = getattr(self.adapter, 'last', None)
                report = report if isinstance(report, dict) else {}
                outcome = {'clean': 'ok', 'blocked': 'blocked'}.get(verdict, 'scanner_error')
                if report.get('limit'):
                    outcome = 'limit'
                if report.get('cleanup') is False:
                    outcome = 'cleanup_failed'
                self.event('scan', outcome, report.get('code'))
        except Exception as exc:
            self.event(self.stage, category(exc))
            verdict = 'error'
        if not 0 <= self.clock() - stamp <= 86400:
            self.event('signatures', 'unavailable')
            verdict = 'error'
        result = dict(job, signatures=stamp, verdict=verdict)
        if self.adapter is not None:
            result['engine'] = self.adapter.engine
        for attempt in range(2):
            try:
                return self.call('result', result).status_code == 204 and verdict != 'error'
            except OSError:
                if attempt:
                    raise

    def run(self, polls=6, sleep=time.sleep):
        # One bounded session per explicit start. No timer that wakes the laptop.
        for index in range(min(6, polls)):
            if not self.available(510 + (self.delay if index else 0)):
                break
            if index:
                sleep(self.delay)
            try:
                completed = self.once()
            except OSError:
                completed = False
            self.delay = 60 if completed else min(900, self.delay * 2)
