"""Synthetic pilot bridge. The scanner receives no job identifiers or credentials."""
from hashlib import sha256
import json
import re
import time

ENGINE = re.compile(r'ClamAV \d{1,3}\.\d{1,3}\.\d{1,3} daily/\d{1,10} main/\d{1,10} bytecode/\d{1,10}')


def classify(code, output, version):
    """Require a single clean stdin result and an unambiguous complete summary."""
    if type(code) is not int or not isinstance(output, bytes) or len(output) > 65536:
        return 'error'
    if code == 1 and b'FOUND' in output:
        return 'blocked'
    if code != 0:
        return 'error'
    try:
        lines = [line.strip() for line in output.decode('ascii').splitlines() if line.strip()]
    except UnicodeError:
        return 'error'
    if lines[:2] != ['stdin: OK', '----------- SCAN SUMMARY -----------']:
        return 'error'
    fields = {}
    optional = {'Data scanned', 'Data read', 'Time', 'Start Date', 'End Date'}
    for line in lines[2:]:
        name, sep, value = line.partition(': ')
        if not sep or not value or name in fields:
            return 'error'
        fields[name] = value
    if not re.fullmatch(r'[1-9]\d*', fields.pop('Known viruses', '')):
        return 'error'
    expected = {'Engine version': version, 'Scanned directories': '0', 'Scanned files': '1',
                'Infected files': '0'}
    if any(fields.pop(k, None) != v for k, v in expected.items()):
        return 'error'
    if set(fields) != optional:
        return 'error'
    if (not re.fullmatch(r'[0-9: .()msec-]+', fields['Time'])
            or not re.fullmatch(r'[0-9:. /()-]+MB \(ratio [0-9:.]+\)', fields['Data read'])
            or not re.fullmatch(r'[0-9:. ]+ MB', fields['Data scanned'])
            or not re.fullmatch(r'[0-9]{4}:[0-9]{2}:[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}', fields['Start Date'])
            or not re.fullmatch(r'(?:  )?[0-9]{4}:[0-9]{2}:[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}', fields['End Date'])):
        return 'error'
    return 'clean'


class ClamAVAdapter:
    def __init__(self, connection, *, clock=time.time):
        self.pipe = connection
        self.clock = clock
        self.engine = self.stamp = None
        self.last = None

    def exchange(self, action, data=b''):
        self.pipe.send_bytes(action.encode('ascii') + b'\n' + data)
        if not self.pipe.poll(180):
            self.pipe.close()
            raise TimeoutError('Local scanner unavailable')
        reply = json.loads(self.pipe.recv_bytes(2048))
        if not isinstance(reply, dict):
            raise ValueError('Invalid scanner response')
        return reply

    def signatures(self):
        self.engine = self.stamp = None
        try:
            reply = self.exchange('info')
            stamp, engine = reply['stamp'], reply['engine']
            if type(stamp) is int and 0 <= self.clock() - stamp <= 86400 and ENGINE.fullmatch(engine):
                self.engine, self.stamp = engine, stamp
        except (OSError, EOFError, ValueError, TypeError, KeyError):
            pass
        return self.stamp

    def scan(self, data, *, exercise='scan'):
        if self.stamp is None or not 0 <= self.clock() - self.stamp <= 86400:
            return 'error'
        self.last = self.exchange(exercise, data)
        if (any(self.last.get(key) for key in ('limit','warning','skipped','terminated'))
                or self.last.get('digest') != sha256(data).hexdigest()
                or self.last.get('engine') != self.engine or self.last.get('stamp') != self.stamp
                or self.last.get('cleanup') is not True or not 0 <= self.clock() - self.stamp <= 86400):
            return 'error'
        verdict = self.last.get('verdict')
        if any(self.last.get(key) for key in ('limit','warning','skipped','terminated')):
            return 'error'
        if type(self.last.get('code')) is not int or self.last['code'] not in (0,1):
            return 'error'
        if verdict == 'clean' and self.last['code'] != 0:
            return 'error'
        if verdict == 'blocked' and self.last['code'] != 1:
            return 'error'
        if exercise != 'scan' or verdict not in ('clean', 'blocked'):
            return 'error'
        return verdict


