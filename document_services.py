"""Private object storage and document policy for Flask-Login accounts."""
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore
from hashlib import sha256
import os
import subprocess
import sys
from pathlib import Path
from pathlib import PurePath
import re
from uuid import uuid4
from flask import abort, current_app, g
from flask_login import current_user
import requests
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from access import audit, can_patient
from extensions import db
from models.models_documents import ADMIN_CATEGORIES, CATEGORIES, PatientDocument
from models.models_permissions import now
from overview_services import scope

MAX_FILE = 2 * 1024 * 1024
EXTENSIONS = {'application/pdf': 'pdf', 'image/jpeg': 'jpg', 'image/png': 'png'}
IDENTITY_CATEGORY = 'identity_copy'


class StorageUnavailable(Exception):
    pass


class PrivateStorage:
    def __init__(self, project, bucket, key):
        if not re.fullmatch(r'https://[a-z0-9]{20}\.supabase\.co', project or '') or not (
                key and re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', bucket or '')):
            raise StorageUnavailable()
        self.base = f'{project}/storage/v1'
        self.bucket = bucket
        self.headers = {'apikey': key}
        if key.startswith('sb_secret_'):
            return
        if not re.fullmatch(r'[\w-]+\.[\w-]+\.[\w-]+', key):
            raise StorageUnavailable()
        self.headers['Authorization'] = f'Bearer {key}'

    def request(self, method, route, **kwargs):
        try:
            response = requests.request(method, self.base + route, timeout=(3, 12),
                allow_redirects=False, headers={**self.headers, **kwargs.pop('headers', {})}, **kwargs)
            if not 200 <= response.status_code < 300:
                response.close()
                raise StorageUnavailable()
            return response
        except requests.RequestException:
            raise StorageUnavailable() from None

    def require_private(self):
        try:
            with self.request('GET', f'/bucket/{self.bucket}') as response:
                info = response.json()
        except ValueError:
            raise StorageUnavailable() from None
        if not isinstance(info, dict) or info.get('id') != self.bucket or info.get('public') is not False:
            raise StorageUnavailable()

    def put(self, key, data, mime):
        with self.request('POST', f'/object/{self.bucket}/{key}', data=data,
                          headers={'Content-Type': mime, 'x-upsert': 'false', 'Cache-Control': 'no-store'}):
            pass

    def get(self, key):
        try:
            with self.request('GET', f'/object/authenticated/{self.bucket}/{key}', stream=True) as response:
                payload = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    if len(payload) + len(chunk) > MAX_FILE:
                        raise StorageUnavailable()
                    payload.extend(chunk)
                return bytes(payload)
        except (requests.RequestException, OSError):
            raise StorageUnavailable() from None

    def remove(self, key):
        with self.request('DELETE', f'/object/{self.bucket}', json={'prefixes': [key]}):
            pass


def storage():
    if current_app.testing and 'document_storage' in current_app.extensions:
        return current_app.extensions['document_storage']
    backend = PrivateStorage(current_app.config['DOCUMENT_STORAGE_PROJECT'],
                             current_app.config['DOCUMENT_STORAGE_BUCKET'],
                             current_app.config['DOCUMENT_STORAGE_KEY'])
    backend.require_private()
    return backend


def scanner_available():
    return (callable(current_app.extensions.get('document_scanner'))
            or (current_app.testing and 'pilot_hashes' in current_app.extensions))


def uploads_enabled():
    return (not current_app.config['PRODUCTION'] and not current_app.config['RAMOSOLO_STAGING']
            and not os.environ.get('RENDER') and not os.environ.get('RENDER_SERVICE_ID')
            and current_app.config['DOCUMENT_UPLOADS_ENABLED']
            and scanner_available()
            and (current_app.testing or db.engine.dialect.name == 'postgresql'))


_pdf_slot = BoundedSemaphore(1)
PDF_WORKER = Path(__file__).parent / 'Med/MedWebsite/controllers/pdf_page.py'


def pdf_operation(data, operation, page=1):
    """One short-lived parser per web process. Never queue unbounded file buffers."""
    if not 1 <= page <= 100:
        abort(404)
    if not _pdf_slot.acquire(blocking=False):
        raise StorageUnavailable()
    try:
        result = subprocess.run([sys.executable, str(PDF_WORKER), operation, str(page)],
                                input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=8, env={k: os.environ[k] for k in
                                    ('PATH', 'SYSTEMROOT', 'PYTHONPATH', 'TEMP', 'TMP', 'LANG')
                                    if k in os.environ})
    except (OSError, subprocess.TimeoutExpired, MemoryError):
        raise StorageUnavailable() from None
    finally:
        _pdf_slot.release()
    if result.returncode == 2:
        abort(404)
    if result.returncode == 3 and operation == 'validate':
        raise ValueError('The file could not be validated. Use a static PDF.')
    if result.returncode or not result.stdout:
        raise StorageUnavailable()
    if operation == 'image' and not result.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
        raise StorageUnavailable()
    return result.stdout


def validate_file(upload):
    extension = PurePath(upload.filename or '').suffix.lower()
    mime = 'application/pdf'
    if extension != '.pdf' or upload.mimetype != mime:
        raise ValueError('Choose a PDF file.')
    data = upload.stream.read(MAX_FILE + 1)
    if not data or len(data) > MAX_FILE:
        raise ValueError('Choose a file of up to 2 MiB.')
    if not data.startswith(b'%PDF-') or not data.rstrip().endswith(b'%%EOF'):
        raise ValueError('The file could not be validated. Use a static PDF.')
    if pdf_operation(data, 'validate') != b'valid':
        raise StorageUnavailable()
    return data, mime


PATIENT_UPLOADS = {'prescription', IDENTITY_CATEGORY, 'medical_aid_card'}


def allowed_categories(patient, *, write=False):
    role = g.membership.role
    if role == 'dr':
        return set(CATEGORIES)
    if role == 'patient':
        return set(CATEGORIES) if not write else PATIENT_UPLOADS.copy()
    allowed = set(ADMIN_CATEGORIES) if role in ('admin', 'dr_assist') else set()
    if role in ('admin', 'dr_assist') and not can_patient(patient.id, 'identification'):
        allowed.discard(IDENTITY_CATEGORY)
    if not write and role in ('admin', 'nurse') and can_patient(patient.id, 'clinical_documents'):
        allowed.update(set(CATEGORIES) - set(ADMIN_CATEGORIES))
    return allowed


def documents_query(patient, *, submissions=False):
    query = select(PatientDocument).where(*scope(PatientDocument, patient),
        PatientDocument.category.in_(allowed_categories(patient)))
    if g.membership.role == 'patient':
        visible = and_(PatientDocument.released.is_(True), *downloadable_conditions())
        if submissions:
            visible = or_(visible, and_(PatientDocument.uploader_id == current_user.id,
                                        PatientDocument.category.in_(PATIENT_UPLOADS)))
        query = query.where(visible)
    return query


def downloadable_conditions():
    return (PatientDocument.storage_status == 'stored', PatientDocument.scan_status == 'clean',
            PatientDocument.review_status == 'approved')


def can_replace(document):
    return g.membership.role != 'patient' or document.uploader_id == current_user.id


def download_allowed(patient):
    role = g.membership.role
    return role in ('dr', 'patient') or (role == 'admin' and can_patient(patient.id, 'export'))


def can_download(document, allowed):
    return (allowed
            and (g.membership.role != 'patient' or document.released)
            and document.storage_status == 'stored' and document.scan_status == 'clean'
            and document.review_status == 'approved')


def can_preview(document, manageable):
    if document.storage_status != 'stored' or document.scan_status != 'clean':
        return False
    if document.review_status == 'pending':
        return document.category in manageable and g.membership.role != 'patient'
    return document.review_status == 'approved' and (g.membership.role != 'patient' or document.released)


def load_document(patient, document_id, *, content=None, replacing=False):
    query = documents_query(patient, submissions=replacing).where(PatientDocument.id == document_id)

    document = db.session.scalar(query.execution_options(populate_existing=True))
    if document is None:
        abort(404)
    if replacing and not can_replace(document):
        abort(404)
    if content not in (None, 'preview', 'download'):
        abort(404)
    if content == 'preview' and not can_preview(document, allowed_categories(patient, write=True)):
        abort(404)
    if content == 'download' and not can_download(document, download_allowed(patient)):
        abort(404)
    return document


def create_upload(patient, category, title, document_date, upload, replacement):
    data, mime = validate_file(upload)
    backend = storage()
    series, version = uuid4().hex, 1
    if replacement is not None:
        if replacement.category != category:
            abort(400)
        series = replacement.series
        last = db.session.scalar(select(func.max(PatientDocument.version)).where(*scope(PatientDocument, patient),
                                 PatientDocument.series == series))
        if g.membership.role == 'patient' and last != replacement.version:
            abort(409)
        version = last + 1
    document = PatientDocument(institution_id=patient.institution_id, patient_id=patient.id, uploader_id=current_user.id,
        category=category, title=title, document_date=document_date, series=series, version=version,
        storage_key=f'quarantine/{uuid4().hex}', mime=mime, byte_size=len(data), checksum=sha256(data).hexdigest())
    db.session.add(document)
    db.session.flush()
    audit('patient_submission' if g.membership.role == 'patient' else 'document_upload_reserved', 'patient_document', document.id)
    db.session.commit()
    try:
        backend.put(document.storage_key, data, mime)
    except StorageUnavailable:
        document.storage_status = 'failed'
        audit('document_upload_failed', 'patient_document', document.id)
        db.session.commit()
        try:
            backend.remove(document.storage_key)
        except StorageUnavailable:
            pass  # The persisted key remains available for reconciliation.
        raise
    if 'pilot_hashes' in current_app.extensions:
        # The reservation commit released the earlier patient lock.
        from Med.MedWebsite.controllers.overview import lock_patient
        lock_patient(patient)
    document.storage_status = 'stored'
    audit('document_quarantined', 'patient_document', document.id)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise StorageUnavailable() from None
    return document


def verified_bytes(document):
    data = storage().get(document.storage_key)
    if len(data) != document.byte_size or sha256(data).hexdigest() != document.checksum:
        raise StorageUnavailable()
    return data


SCAN_TIMEOUT = 10
_scan_slot = BoundedSemaphore()
_scan_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='document-scan')


def scan_document(document):
    """Use an operator-installed private scanner. The result applies to the stored digest."""
    if 'pilot_hashes' in current_app.extensions:
        from pilot_queue import enqueue
        return enqueue(document)
    scanner = current_app.extensions.get('document_scanner')
    if not callable(scanner) or document.storage_status != 'stored' or document.scan_status != 'pending':
        abort(409)
    data = verified_bytes(document)
    if not _scan_slot.acquire(blocking=False):
        raise StorageUnavailable()
    try:
        job = _scan_pool.submit(scanner, data)
    except RuntimeError:
        _scan_slot.release()
        raise StorageUnavailable() from None
    job.add_done_callback(lambda _: _scan_slot.release())
    try:
        clean, engine, signatures_current = job.result(timeout=SCAN_TIMEOUT)
    except Exception:
        raise StorageUnavailable() from None
    if (signatures_current is not True or type(clean) is not bool
            or not isinstance(engine, str) or not re.fullmatch(r'[A-Za-z0-9_. -]{1,120}', engine)
            or not engine.strip()):
        raise StorageUnavailable()
    document.scan_status = 'clean' if clean else 'blocked'
    document.scanned_at = now()
    document.scan_engine = engine
    audit('document_scan_' + document.scan_status, 'patient_document', document.id)
    db.session.commit()
