"""One bounded synthetic staging run. Never installs the local queue blueprint."""
from base64 import urlsafe_b64decode
from collections import deque
from datetime import datetime
from dataclasses import dataclass, field
from hashlib import sha256
import http.client
import json
import os
import re
import ssl
from threading import Lock
import time

from flask import abort, g, current_app, request
from sqlalchemy import select
from werkzeug.exceptions import HTTPException

from config import validate_staging_database
from document_services import StorageUnavailable
from extensions import csrf, db
from models import Institution
from pilot_https import STAGING_HOST
import pilot_queue as queue

PROJECT = 'bxymcfepyqoxenysayoo'
BUCKET = 'ramosolo-scan-synthetic'
# This candidate still requires explicit staging opt-in and all policy checks.
ACTIVATION_APPROVED = True
READER = 'fa672a13-34cd-4bcf-916c-8cdea0c6d6b2'
CHECKSUM = '528e20e30856d0cf09f45359851a0ad552dc8a6f88b92d477366135c2e87711e'
OBJECT = 'quarantine/' + CHECKSUM[:32]
SIZE = 5012
ISSUER = f'https://{PROJECT}.supabase.co/auth/v1'
EPOCH = datetime(1970, 1, 1)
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
    reader_expiry: int
    session: str = field(repr=False)
    key: str = field(repr=False)
    token: str = field(repr=False)
    object_key = OBJECT
    checksum = CHECKSUM
    size = SIZE

    def authenticate(self, expiry):
        check_time(self, expiry)
        user = json.loads(upstream_get(self, '/auth/v1/user', 16384, expiry))
        if (not isinstance(user, dict) or user.get('id') != READER
                or user.get('role') != 'authenticated' or user.get('aud') != 'authenticated'
                or user.get('is_anonymous') is not False):
            abort(401)
        check_time(self, expiry)

    def read(self, doc):
        if (doc.institution_id != self.institution or doc.checksum != self.checksum
                or doc.mime != 'application/pdf' or doc.byte_size != self.size
                or doc.storage_key != self.object_key):
            raise StorageUnavailable()
        info = json.loads(storage_get('/bucket/' + BUCKET, 8192))
        if (not isinstance(info, dict) or info.get('id') != BUCKET or info.get('name') != BUCKET
                or info.get('public') is not False or info.get('file_size_limit') != 2097152
                or info.get('allowed_mime_types') != ['application/pdf']):
            raise StorageUnavailable()
        data = storage_get('/object/authenticated/' + BUCKET + '/' + self.object_key, self.size)
        if len(data) != self.size or sha256(data).hexdigest() != self.checksum:
            raise StorageUnavailable()
        return data


def storage_get(path, limit):
    run = current_app.extensions['staging_scan']
    return upstream_get(run, '/storage/v1' + path, limit, g.worker_expiry)


def upstream_get(run, path, limit, expiry):
    # No request tracing, redirects, ambient proxies or general-purpose Storage key.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    connection = http.client.HTTPSConnection(PROJECT + '.supabase.co', timeout=min(8, check_time(run, expiry)), context=context)
    try:
        connection.request('GET', path, headers={
            'apikey': run.key,
            'Authorization': 'Bearer ' + run.token})
        response = connection.getresponse()
        if response.status in (401, 403):
            abort(401)
        if response.status != 200:
            raise StorageUnavailable()
        data = response.read(limit + 1)
        check_time(run, expiry)
        if len(data) > limit:
            raise StorageUnavailable()
        return data
    finally:
        connection.close()


def reader_config():
    # Configuration check only. Storage must verify the JWT signature, expiry and RLS.
    require(setting('READER_ID', READER) == READER)
    session = setting('SESSION_ID', '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}')
    require(session.replace('-', '').strip('0'))
    token = setting('READER_JWT', r'[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+')
    try:
        claims = json.loads(urlsafe_b64decode(token.split('.')[1] + '==='))
    except (ValueError, RecursionError):
        raise RuntimeError('Invalid Storage reader configuration') from None
    require(isinstance(claims, dict) and claims.get('role') == 'authenticated'
            and claims.get('sub') == READER and claims.get('iss') == ISSUER
            and claims.get('session_id') == session and claims.get('aud') == 'authenticated'
            and claims.get('is_anonymous') is False
            and type(claims.get('exp')) is int)
    return token, session, claims['exp']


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
    key = setting('PUBLISHABLE_KEY', 'sb_publishable_[A-Za-z0-9_-]+')
    token, session, reader_expiry = reader_config()
    require(0 < end - start <= 900 and end <= reader_expiry)
    require(setting('HASHES', CHECKSUM) == CHECKSUM)
    return Run(inst, int(setting('WORKER_ID', '[1-9][0-9]{0,8}')), start, end,
               reader_expiry, session, key, token)


def configure(app):
    require(ACTIVATION_APPROVED)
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
            g.worker_expiry = expiry
            check_time(run, expiry)
            body = request.get_json()
            if not isinstance(body, dict) or set(body) != FIELDS[action]:
                abort(400)
            run.authenticate(expiry)
            response = current_app.make_response(queue.process(worker, action, body))
            run.authenticate(expiry)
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
    now = (queue.clock() - EPOCH).total_seconds()
    if not run.start <= now < expiry <= run.end <= run.reader_expiry:
        abort(401)
    return expiry - now
