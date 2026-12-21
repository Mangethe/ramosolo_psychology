"""Local synthetic queue only. Never registered by the hosted app factory."""
from datetime import datetime, timedelta
from hashlib import sha256
from functools import wraps
from threading import Lock
import os
import secrets

from flask import Blueprint, abort, current_app, g, request
from sqlalchemy import select, update
from sqlalchemy.orm import DeclarativeBase, aliased

from access import audit
from document_services import verified_bytes, StorageUnavailable
from extensions import csrf, db
from models import Institution
from models.models_documents import PatientDocument as Document
from models.models_permissions import now

BACKOFF = (60, 300, 900, 3600, 14400)
LEASE = timedelta(minutes=5)
MAX_AGE = timedelta(hours=24)
api = Blueprint('synthetic_scan', __name__, url_prefix='/_pilot/scan')


class Base(DeclarativeBase):
    pass


class Worker(Base):
    __tablename__ = 'pilot_workers'
    id = db.Column(db.Integer, primary_key=True)
    institution = db.Column(db.Integer, nullable=False)
    digest = db.Column(db.String(64), unique=True)
    generation = db.Column(db.Integer, nullable=False, default=1)


class Job(Base):
    __tablename__ = 'pilot_jobs'
    document = db.Column(db.Integer, primary_key=True)
    institution = db.Column(db.Integer, nullable=False)
    version = db.Column(db.Integer, nullable=False)
    checksum = db.Column(db.String(64), nullable=False)
    worker = db.Column(db.Integer)
    generation = db.Column(db.Integer)
    lease = db.Column(db.String(64))
    expires = db.Column(db.DateTime)
    ready = db.Column(db.DateTime, nullable=False)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    state = db.Column(db.String(16), nullable=False, default='waiting')
    verdict = db.Column(db.String(12))
    signatures = db.Column(db.Integer)


def local_only():
    app = current_app
    if not (app.testing and app.config['SQLALCHEMY_DATABASE_URI'] == 'sqlite://'
            and not app.config['PRODUCTION'] and not app.config['RAMOSOLO_STAGING']
            and not os.getenv('RENDER') and not os.getenv('RENDER_SERVICE_ID')
            and 'document_storage' in app.extensions):
        abort(404)


def install(synthetic_hashes):
    local_only()
    Base.metadata.create_all(db.engine)
    current_app.extensions['pilot_hashes'] = frozenset(synthetic_hashes)
    current_app.register_blueprint(api)


# sqlite:// shares a single DBAPI connection across the test app's threads.
# Keep independent SQLAlchemy sessions from interleaving on that connection.
_gate = Lock()


def serialized(fn):
    @wraps(fn)
    def guarded(*args, **kwargs):
        with _gate:
            return fn(*args, **kwargs)
    return guarded


@serialized
def provision(institution):
    local_only()
    if not db.session.scalar(select(Institution.id).filter_by(id=institution, kind='medical')):
        abort(404)
    token = secrets.token_urlsafe(32)
    worker = Worker(institution=institution, digest=sha256(token.encode()).hexdigest())
    db.session.add(worker)
    db.session.commit()
    return worker.id, token


@serialized
def change_credential(institution, worker_id, *, revoke=False):
    local_only()
    token = None if revoke else secrets.token_urlsafe(32)
    changed = db.session.execute(update(Worker).filter_by(id=worker_id, institution=institution)
        .where(Worker.digest.is_not(None)).values(generation=Worker.generation + 1,
            digest=sha256(token.encode()).hexdigest() if token else None))
    if changed.rowcount != 1:
        db.session.rollback()
        abort(404)
    db.session.commit()
    return token


def current_version(institution):
    newer = aliased(Document)
    return (Document.institution_id == institution, Document.storage_status == 'stored',
            Document.review_status.in_(('pending', 'approved')),
            Document.checksum.in_(current_app.extensions['pilot_hashes']),
            ~select(newer.id).where(newer.institution_id == institution,
                newer.patient_id == Document.patient_id, newer.series == Document.series,
                newer.storage_status == 'stored', newer.version > Document.version).exists())


def eligible(institution):
    return (*current_version(institution), Document.scan_status == 'pending', Document.review_status == 'pending')


@serialized
def enqueue(document):
    local_only()
    institution = g.membership.institution_id
    if not db.session.scalar(select(Document.id).where(Document.id == document.id, *eligible(institution))):
        abort(409)
    if not db.session.scalar(select(Job).filter_by(document=document.id, institution=institution)):
        db.session.add(Job(document=document.id, institution=institution, version=document.version,
                           checksum=document.checksum, ready=now()))
        audit('document_scan_requested', 'patient_document', document.id)
    db.session.commit()


def binding(job):
    return {key: getattr(job, key) for key in ('institution', 'document', 'version', 'checksum', 'lease')}


def retry(job, at):
    if job.attempts > len(BACKOFF):
        job.state = 'exhausted'
    else:
        job.state = 'waiting'
        job.ready = at + timedelta(seconds=BACKOFF[job.attempts - 1])


def claim(worker, at):
    # The worker write in dispatch holds SQLite's single writer lock through commit.
    scope = Job.institution == worker.institution
    for job in db.session.scalars(select(Job).where(scope, Job.state == 'leased', Job.expires <= at)):
        retry(job, job.expires)
    db.session.flush()
    if db.session.scalar(select(Job).where(scope, Job.state == 'leased', Job.worker == worker.id)):
        return '', 204
    job = db.session.scalar(select(Job).join(Document, Document.id == Job.document).where(
        scope, Job.state == 'waiting', Job.ready <= at, Job.version == Document.version,
        Job.checksum == Document.checksum, *eligible(worker.institution))
        .order_by(Job.ready, Job.document).limit(1))
    if not job:
        return '', 204
    job.state = 'leased'
    job.worker, job.generation = worker.id, worker.generation
    job.attempts += 1
    job.lease = secrets.token_urlsafe(32)
    job.expires = at + LEASE
    job.verdict = job.signatures = None
    return binding(job)


def process(worker, action, body):
    at = now()
    if action == 'claim':
        return claim(worker, at)
    if action not in ('fetch', 'result') or type(body.get('document')) is not int:
        abort(400)
    if not 0 < body['document'] < 2**63:
        abort(400)
    job = db.session.scalar(select(Job).filter_by(document=body['document'], institution=worker.institution,
                                                 worker=worker.id, generation=worker.generation))
    if not job or any(type(body.get(k)) is not type(v) or body[k] != v for k, v in binding(job).items()):
        abort(404)
    if job.expires is None or job.expires <= at:
        abort(409)
    verdict, signatures = body.get('verdict'), body.get('signatures')
    if action == 'result' and (verdict not in ('clean', 'blocked', 'error') or type(signatures) is not int):
        abort(400)
    doc = db.session.scalar(select(Document).where(*current_version(worker.institution),
        Document.id == job.document, Document.version == job.version, Document.checksum == job.checksum)
        .execution_options(populate_existing=True))
    if not doc:
        abort(409)
    if job.state != 'leased':
        if action == 'result' and job.verdict == verdict and job.signatures == signatures:
            return '', 204  # lost acknowledgement, no state transition
        abort(409)
    if doc.scan_status != 'pending' or doc.review_status != 'pending':
        abort(409)
    try:
        data = verified_bytes(doc)
    except (StorageUnavailable, KeyError):
        abort(409)
    at = now()
    if job.expires <= at:
        abort(409)
    if action == 'fetch':
        return current_app.response_class(data, mimetype='application/octet-stream')
    if verdict == 'error':
        retry(job, at)
    else:
        age = int((at - datetime(1970, 1, 1)).total_seconds()) - signatures
        if not 0 <= age <= MAX_AGE.total_seconds():
            abort(409)
        job.state = 'done'
        doc.scan_status, doc.scan_engine, doc.scanned_at = verdict, 'synthetic-pilot', at
    job.verdict, job.signatures = verdict, signatures
    return '', 204


@api.post('/<action>')
@csrf.exempt
@serialized
def dispatch(action):
    local_only()
    auth = request.authorization
    if request.cookies or not auth or auth.type != 'bearer' or not auth.token or len(auth.token) != 43:
        abort(401)
    if not request.is_json or not request.content_length or request.content_length > 2048:
        abort(400)
    body = request.get_json()
    if not isinstance(body, dict):
        abort(400)
    digest = sha256(auth.token.encode()).hexdigest()
    try:
        # Authenticate and serialize with rotation/revocation before reading jobs.
        locked = db.session.execute(update(Worker).filter_by(digest=digest)
                                    .values(generation=Worker.generation).returning(Worker.id)).scalar()
        if locked is None:
            abort(401)
        worker = db.session.get(Worker, locked, populate_existing=True)
        response = current_app.make_response(process(worker, action, body))
        response.cache_control.no_store = True
        db.session.commit()
        return response
    except Exception:
        db.session.rollback()
        raise
