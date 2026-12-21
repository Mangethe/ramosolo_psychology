"""One bounded synthetic staging run. Never installs the local queue blueprint."""
from base64 import urlsafe_b64decode
from collections import deque
from datetime import datetime
from dataclasses import dataclass
from hashlib import sha256
import http.client
import json
import os
import re
import ssl
from threading import Lock
import time

from flask import abort, current_app, request
from sqlalchemy import select
from werkzeug.exceptions import HTTPException

from config import validate_staging_database
from document_services import MAX_FILE, StorageUnavailable
from extensions import csrf, db
from models import Institution
from pilot_https import STAGING_HOST
import pilot_queue as queue

PROJECT = 'bxymcfepyqoxenysayoo'
BUCKET = 'ramosolo-scan-synthetic'
BINDING = {'institution', 'document', 'version', 'checksum', 'lease'}
FIELDS = {'claim': set(), 'fetch': BINDING, 'heartbeat': BINDING,
          'result': BINDING | {'engine', 'verdict', 'signatures'}}


def require(condition):
    if not condition:
        raise RuntimeError('Invalid synthetic staging worker configuration')


def setting(name, pattern):
    value = os.getenv('STAGING_SCAN_' + name, '')
    require(re.fullmatch(pattern, value))
    return value


@dataclass(frozen=True)
class Run:
    institution: int
    worker_id: int
    start: int
    end: int
    hashes: frozenset
    reader: str
    reader_expiry: int
    prefix: str

    def read(self, doc):
        if (doc.institution_id != self.institution or doc.checksum not in self.hashes
                or doc.mime != 'application/pdf' or not 0 < doc.byte_size <= MAX_FILE
                or not re.fullmatch(re.escape(self.prefix) + '[a-f0-9]{32}', doc.storage_key)):
            raise StorageUnavailable()
        info = json.loads(storage_get('/bucket/' + BUCKET, 8192))
        if not isinstance(info, dict) or info.get('id') != BUCKET or info.get('public') is not False:
            raise StorageUnavailable()
        data = storage_get('/object/authenticated/' + BUCKET + '/' + doc.storage_key, doc.byte_size)
        if len(data) != doc.byte_size or sha256(data).hexdigest() != doc.checksum:
            raise StorageUnavailable()
        return data


def storage_get(path, limit):
    # No request tracing, redirects, ambient proxies or general-purpose Storage key.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    connection = http.client.HTTPSConnection(PROJECT + '.supabase.co', timeout=8, context=context)
    try:
        connection.request('GET', '/storage/v1' + path, headers={
            'apikey': os.environ['STAGING_SCAN_PUBLISHABLE_KEY'],
            'Authorization': 'Bearer ' + os.environ['STAGING_SCAN_READER_JWT']})
        response = connection.getresponse()
        if response.status != 200:
            raise StorageUnavailable()
        data = response.read(limit + 1)
        if len(data) > limit:
            raise StorageUnavailable()
        return data
    finally:
        connection.close()


def validate_reader():
    # Configuration check only. Storage must verify the JWT signature, expiry and RLS.
    reader = setting('READER_ID', '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}')
    token = setting('READER_JWT', r'[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+')
    try:
        claims = json.loads(urlsafe_b64decode(token.split('.')[1] + '==='))
    except (ValueError, RecursionError):
        raise RuntimeError('Invalid Storage reader configuration') from None
    require(isinstance(claims, dict) and claims.get('role') == 'authenticated'
            and claims.get('sub') == reader and claims.get('iss') == f'https://{PROJECT}.supabase.co/auth/v1'
            and type(claims.get('exp')) is int)
    return reader, claims['exp']


def policy(app):
    c = app.config
    # Render staging uses production hardening. Only the pinned staging instance qualifies.
    require(os.getenv('STAGING_SCAN_ENABLED') == '1' and os.getenv('RAMOSOLO_STAGING') == '1'
            and c['RAMOSOLO_STAGING'] and c['PRODUCTION'] and not app.debug and not app.testing
            and not c['DOCUMENT_UPLOADS_ENABLED'] and os.getenv('DOCUMENT_UPLOADS_ENABLED', '0') == '0'
            and c['DB_SCHEMA'] == 'ramosolo' and os.getenv('STAGING_SUPABASE_PROJECT_REF') == PROJECT
            and os.getenv('RENDER_EXTERNAL_HOSTNAME') == STAGING_HOST
            and c['TRUSTED_HOSTS'] == [STAGING_HOST])
    validate_staging_database(db.engine.url)
    inst = int(setting('INSTITUTION', '[1-9][0-9]{0,8}'))
    require(inst == c['PUBLIC_INSTITUTION_ID'])
    start = int(setting('START', '[0-9]{10}'))
    end = int(setting('END', '[0-9]{10}'))
    require(0 < end - start <= 3600)
    hashes = setting('HASHES', '[a-f0-9]{64}(,[a-f0-9]{64}){0,7}')
    setting('PUBLISHABLE_KEY', 'sb_publishable_[A-Za-z0-9_-]+')
    reader, reader_expiry = validate_reader()
    require(start < reader_expiry <= end)
    return Run(inst, int(setting('WORKER_ID', '[1-9][0-9]{0,8}')), start, end,
               frozenset(hashes.split(',')), reader, reader_expiry, 'pilot/' + setting('RUN', '[a-f0-9]{16}') + '/')


def configure(app):
    with app.app_context():
        run = policy(app)
    app.extensions['staging_scan'] = run
    # One shared, bounded budget per serving process includes failed attempts.
    recent = deque()
    lock = Lock()

    @csrf.exempt
    def dispatch(action):
        with lock:
            now = time.monotonic()
            while recent and recent[0] <= now - 60:
                recent.popleft()
            if len(recent) >= 30:
                return '', 429, {'Retry-After': '60'}
            recent.append(now)
        try:
            if (not request.is_secure or request.host != STAGING_HOST or request.query_string
                    or request.headers.get('Cookie') or 'Origin' in request.headers
                    or policy(current_app) != run):
                abort(403)
            if request.mimetype != 'application/json' or not 0 < (request.content_length or 0) <= 2048:
                abort(413)
            match = re.fullmatch(r'Bearer ([0-9]{10})\.[A-Za-z0-9_-]{32}',
                                 request.headers.get('Authorization', ''))
            if not match:
                abort(401)
            expiry = int(match[1])
            digest = sha256(match[0].removeprefix('Bearer ').encode('ascii')).hexdigest()
            worker = db.session.scalar(select(queue.Worker).join(
                Institution, Institution.id == queue.Worker.institution).where(
                    queue.Worker.digest == digest, queue.Worker.id == run.worker_id,
                    queue.Worker.institution == run.institution, Institution.kind == 'medical')
                .with_for_update(of=queue.Worker).execution_options(populate_existing=True))
            if not worker:
                abort(401)
            check_time(run, expiry)
            body = request.get_json()
            if not isinstance(body, dict) or set(body) != FIELDS[action]:
                abort(400)
            response = current_app.make_response(queue.process(worker, action, body))
            check_time(run, expiry)
            db.session.commit()
            return response
        except HTTPException as error:
            db.session.rollback()
            return '', error.code
        except Exception:
            db.session.rollback()
            return '', 503

    for action in FIELDS:
        app.add_url_rule('/_pilot/scan/' + action, 'staging_scan_' + action, dispatch,
                         methods=['POST'], defaults={'action': action}, provide_automatic_options=False)


def check_time(run, expiry):
    # The expiry is covered by the stored token digest. Rotation cannot extend a lease.
    now = queue.clock()
    if not run.start <= (now - datetime(1970, 1, 1)).total_seconds() < expiry <= run.reader_expiry <= run.end:
        abort(401)
