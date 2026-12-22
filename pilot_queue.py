"""Synthetic queue. Only the local harness registers the test blueprint."""
from datetime import datetime, timedelta
from hashlib import sha256
from functools import wraps
from threading import Lock
import os
import secrets

from flask import Blueprint, abort, current_app, g, request
from sqlalchemy import select, update, text
from sqlalchemy.orm import DeclarativeBase, aliased

from access import audit
from clamav_adapter import ENGINE
from document_services import verified_bytes, StorageUnavailable
from extensions import csrf, db
from models import Institution, Patient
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
    worker = db.Column(db.Integer)
    generation = db.Column(db.Integer)
    lease = db.Column(db.String(64))
    expires = db.Column(db.DateTime)
    ready = db.Column(db.DateTime, nullable=False)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    state = db.Column(db.String(16), nullable=False, default='waiting')
    fetched = db.Column(db.Boolean, nullable=False, default=False)
    signatures = db.Column(db.BigInteger)


def local_only():
    app = current_app
    url = db.engine.url
    isolated = (url.get_backend_name() == 'postgresql' and url.host == '127.0.0.1'
                and url.database and url.database.startswith('qa_') and not url.query)
    if not (app.testing and (app.config['SQLALCHEMY_DATABASE_URI'] == 'sqlite://' or isolated)
            and not app.config['PRODUCTION'] and not app.config['RAMOSOLO_STAGING']
            and not os.getenv('RENDER') and not os.getenv('RENDER_SERVICE_ID')
            and 'document_storage' in app.extensions):
        abort(404)


def install(synthetic_hashes, *, clamav=False):
    local_only()
    if db.engine.dialect.name == 'sqlite':
        Base.metadata.create_all(db.engine)
    current_app.extensions['pilot_hashes'] = frozenset(synthetic_hashes)
    current_app.extensions['pilot_clamav'] = clamav
    current_app.register_blueprint(api)


# sqlite:// shares a single DBAPI connection across the test app's threads.
# Keep independent SQLAlchemy sessions from interleaving on that connection.
_gate = Lock()


def serialized(fn):
    @wraps(fn)
    def guarded(*args, **kwargs):
        if db.engine.dialect.name == 'postgresql':
            return fn(*args, **kwargs)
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


def approved_documents():
    stage = current_app.extensions.get('staging_scan')
    if stage:
        return (Document.institution_id == stage.institution, Document.mime == 'application/pdf',
                Document.storage_key == stage.object_key, Document.byte_size == stage.size,
                Document.checksum == stage.checksum)
    return (Document.checksum.in_(current_app.extensions['pilot_hashes']),)


def current_version(institution):
    newer = aliased(Document)
    return (Document.institution_id == institution, Document.storage_status == 'stored',
            Document.review_status.in_(('pending', 'approved')),
            *approved_documents(),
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
    if not db.session.scalar(scoped_jobs(institution).where(Job.document == document.id)):
        db.session.add(Job(document=document.id, ready=clock()))
        audit('document_scan_requested', 'patient_document', document.id)
    db.session.commit()


def clock():
    if db.engine.dialect.name == 'postgresql':
        return db.session.scalar(text("SELECT clock_timestamp() AT TIME ZONE 'UTC'"))
    return now()


def scoped_jobs(institution):
    return select(Job).join(Document, Document.id == Job.document).where(
        Document.institution_id == institution).execution_options(populate_existing=True)


def binding(job, doc):
    return dict(institution=doc.institution_id, document=doc.id, version=doc.version,
                checksum=doc.checksum, lease=job.lease)


def retry(job, at):
    if job.attempts > len(BACKOFF):
        job.state = 'exhausted'
    else:
        job.state = 'waiting'
        job.ready = at + timedelta(seconds=BACKOFF[job.attempts - 1])


def lease_deadline(at):
    if current_app.extensions.get('staging_scan'):
        return min(at + LEASE, datetime(1970, 1, 1) + timedelta(seconds=g.worker_expiry))
    return at + LEASE


def claim(worker, at):
    jobs = scoped_jobs(worker.institution).where(*approved_documents())
    expired = jobs.where(Job.state == 'leased', Job.expires <= at).order_by(Job.expires).limit(64)
    for job in db.session.scalars(expired.with_for_update(of=Job, skip_locked=True)):
        retry(job, job.expires)
    db.session.flush()
    if db.session.scalar(jobs.where(Job.state == 'leased', Job.worker == worker.id)):
        return '', 204
    pending = jobs.where(Job.state == 'waiting', Job.ready <= at, *eligible(worker.institution))
    job = db.session.scalar(pending.order_by(Job.ready, Job.document).limit(1)
                            .with_for_update(of=Job, skip_locked=True))
    if not job:
        return '', 204
    job.state = 'leased'
    job.worker, job.generation = worker.id, worker.generation
    job.attempts += 1
    job.lease = secrets.token_urlsafe(32)
    job.ready = at  # Fixed start for the renewal cap until retry schedules a new attempt.
    job.expires = lease_deadline(at)
    job.fetched = False
    job.signatures = None
    doc = db.session.scalar(select(Document).where(Document.id == job.document, *eligible(worker.institution)))
    if not doc:
        abort(409)
    return binding(job, doc)


def process(worker, action, body):
    at = clock()
    if action == 'claim':
        return claim(worker, at)
    if action not in ('fetch', 'heartbeat', 'result') or type(body.get('document')) is not int:
        abort(400)
    if not 0 < body['document'] < 2**63:
        abort(400)
    # Lock the same patient as upload/review, then re-read the current version
    # in a fresh READ COMMITTED statement after any competing writer finishes.
    if not isinstance(body.get('lease'), str):
        abort(400)
    patient = db.session.scalar(select(Patient.id).join(Document, Document.patient_id == Patient.id)
        .join(Job, Job.document == Document.id).where(Patient.institution_id == worker.institution,
            Document.institution_id == worker.institution, Job.document == body['document'],
            Job.worker == worker.id, Job.generation == worker.generation,
            Job.lease == body.get('lease')).with_for_update(of=Patient))
    if patient is None:
        abort(404)
    job = db.session.scalar(scoped_jobs(worker.institution).where(
        Job.document == body['document'], Job.worker == worker.id, Job.generation == worker.generation)
        .with_for_update(of=Job))
    if not job:
        abort(404)
    at = clock()
    if job.expires is None or job.expires <= at:
        abort(409)
    verdict, signatures = body.get('verdict'), body.get('signatures')
    if action == 'result' and (verdict not in ('clean', 'blocked', 'error') or type(signatures) is not int
                               or not 0 <= signatures < 2**63):
        abort(400)
    doc = db.session.scalar(select(Document).where(*current_version(worker.institution),
        Document.id == job.document, Document.patient_id == patient).with_for_update(of=Document)
        .execution_options(populate_existing=True))
    if not doc:
        abort(409)
    if any(type(body.get(k)) is not type(v) or body[k] != v for k, v in binding(job, doc).items()):
        abort(404)
    engine = body.get('engine', 'synthetic-pilot')
    if action == 'result':
        if current_app.extensions.get('staging_scan') or current_app.extensions['pilot_clamav']:
            if not isinstance(engine, str) or not ENGINE.fullmatch(engine):
                abort(400)
        elif engine != 'synthetic-pilot':
            abort(400)
    if job.state != 'leased':
        if job.state == 'done' and (engine != doc.scan_engine or signatures != job.signatures):
            abort(409)
        previous = doc.scan_status if job.state == 'done' else 'error'
        if action == 'result' and previous == verdict and job.signatures == signatures:
            return '', 204  # lost acknowledgement, no state transition
        abort(409)
    if doc.scan_status != 'pending' or doc.review_status != 'pending':
        abort(409)
    if action == 'heartbeat':
        if not job.fetched:
            abort(409)
        at = clock()
        if job.expires <= at:
            abort(409)
        renewed = min(lease_deadline(at), job.ready + 2 * LEASE)
        if renewed <= at:
            abort(409)
        job.expires = renewed
        return '', 204
    try:
        stage = current_app.extensions.get('staging_scan')
        data = stage.read(doc) if stage else verified_bytes(doc)
    except (StorageUnavailable, KeyError):
        abort(409)
    at = clock()
    if job.expires <= at:
        abort(409)
    if action == 'fetch':
        if job.fetched:
            abort(409)
        job.fetched = True
        return current_app.response_class(data, mimetype='application/octet-stream')
    if not job.fetched:
        abort(409)
    if verdict == 'error':
        retry(job, at)
    else:
        age = int((at - datetime(1970, 1, 1)).total_seconds()) - signatures
        if not 0 <= age <= MAX_AGE.total_seconds():
            abort(409)
        job.state = 'done'
        doc.scan_status, doc.scan_engine, doc.scanned_at = verdict, engine, at
    job.signatures = signatures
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
        worker = db.session.scalar(select(Worker).filter_by(digest=digest).with_for_update()
                                   .execution_options(populate_existing=True))
        if worker is None:
            abort(401)
        response = current_app.make_response(process(worker, action, body))
        response.cache_control.no_store = True
        db.session.commit()
        return response
    except Exception:
        db.session.rollback()
        raise
