"""Bounded, single-job synthetic polling loop. Transport is injected, never a live URL."""
from hashlib import sha256
from tempfile import TemporaryFile
import time

from cryptography.fernet import Fernet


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
        self.adapter = None
        self.delay = 60
        self.stopped = False

    @classmethod
    def with_clamav(cls, post, token, spool, adapter, *, exercise='scan'):
        worker = cls(post, token, spool, adapter.signatures,
                     lambda data: adapter.scan(data, exercise=exercise))
        worker.adapter = adapter
        return worker

    def call(self, action, body):
        response = self.post('/_pilot/scan/' + action, json=body, headers=self.headers)
        if response.status_code in (401, 403):
            self.stopped = True
        return response

    def once(self):
        stamp = self.signatures()
        if type(stamp) is not int or not 0 <= self.clock() - stamp <= 86400:
            return False
        claim = self.call('claim', {})
        if claim.status_code != 200:
            return False
        job = claim.get_json()
        fetched = self.call('fetch', job)
        if fetched.status_code != 200:
            return False
        data = fetched.data
        if len(data) > 2097152 or sha256(data).hexdigest() != job['checksum']:
            return False
        if self.call('heartbeat', job).status_code != 204:
            return False
        cipher = Fernet(Fernet.generate_key())
        try:
            with TemporaryFile(dir=self.spool) as temp:
                temp.write(cipher.encrypt(data))
                temp.seek(0)
                verdict = self.scan(cipher.decrypt(temp.read()))
            if verdict not in ('clean', 'blocked'):
                verdict = 'error'
        except Exception:
            verdict = 'error'
        if not 0 <= self.clock() - stamp <= 86400:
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
            if self.stopped:
                break
            if index:
                sleep(self.delay)
            try:
                completed = self.once()
            except OSError:
                completed = False
            self.delay = 60 if completed else min(900, self.delay * 2)
