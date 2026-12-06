"""Private object storage and document policy for Flask-Login accounts."""
from hashlib import sha256
from io import BytesIO
from pathlib import PurePath
import re
from uuid import uuid4
from flask import abort, current_app, g
from flask_login import current_user
import requests
from sqlalchemy import func, select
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
        self.base = f'{project}/storage/v1/object'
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

    def put(self, key, data, mime):
        with self.request('POST', f'/{self.bucket}/{key}', data=data,
                          headers={'Content-Type': mime, 'x-upsert': 'false', 'Cache-Control': 'no-store'}):
            pass

    def get(self, key):
        try:
            with self.request('GET', f'/authenticated/{self.bucket}/{key}', stream=True) as response:
                payload = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    if len(payload) + len(chunk) > MAX_FILE:
                        raise StorageUnavailable()
                    payload.extend(chunk)
                return bytes(payload)
        except (requests.RequestException, OSError):
            raise StorageUnavailable() from None

    def remove(self, key):
        with self.request('DELETE', f'/{self.bucket}', json={'prefixes': [key]}):
            pass


def storage():
    if current_app.testing and 'document_storage' in current_app.extensions:
        return current_app.extensions['document_storage']
    return PrivateStorage(current_app.config['DOCUMENT_STORAGE_PROJECT'],
                          current_app.config['DOCUMENT_STORAGE_BUCKET'],
                          current_app.config['DOCUMENT_STORAGE_KEY'])


def uploads_enabled():
    return (current_app.config['DOCUMENT_UPLOADS_ENABLED']
            and callable(current_app.extensions.get('document_scanner'))
            and (current_app.testing or db.engine.dialect.name == 'postgresql'))


def validate_file(upload):
    from PIL import Image
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    extension = PurePath(upload.filename or '').suffix.lower()
    mime = {'.pdf': 'application/pdf', '.jpeg': 'image/jpeg', '.jpg': 'image/jpeg', '.png': 'image/png'}.get(extension)
    if mime is None:
        raise ValueError('Choose a PDF, JPEG or PNG file.')
    data = upload.stream.read(MAX_FILE + 1)
    if not data or len(data) > MAX_FILE:
        raise ValueError('Choose a file of up to 2 MB.')
    try:
        if mime == 'application/pdf':
            if not data.startswith(b'%PDF-') or not data.rstrip().endswith(b'%%EOF'):
                raise ValueError()
            reader = PdfReader(BytesIO(data), strict=True)
            if reader.is_encrypted or not 1 <= len(reader.pages) <= 100:
                raise ValueError()
            if any(key in reader.root_object for key in ('/OpenAction', '/AA', '/Names', '/AcroForm')):
                raise ValueError()
            if any('/Annots' in page or '/AA' in page for page in reader.pages):
                raise ValueError()
        else:
            expected = 'PNG' if mime == 'image/png' else 'JPEG'
            trailer = b'IEND\xaeB`\x82' if expected == 'PNG' else b'\xff\xd9'
            if not data.endswith(trailer):
                raise ValueError()
            with Image.open(BytesIO(data), formats=[expected]) as image:
                if image.width * image.height > 12_000_000 or getattr(image, 'n_frames', 1) != 1:
                    raise ValueError()
                image.verify()
            with Image.open(BytesIO(data), formats=[expected]) as image:
                image.load()
    except (ValueError, PyPdfError, Image.DecompressionBombError, OSError, SyntaxError, RecursionError, KeyError, TypeError, IndexError):
        raise ValueError('The file could not be validated. Use a static PDF, JPEG or PNG.') from None
    return data, mime


def allowed_categories(patient, *, write=False):
    role = g.membership.role
    if role == 'dr':
        return set(CATEGORIES)
    if role == 'patient':
        return set(CATEGORIES) if not write else set()
    allowed = set(ADMIN_CATEGORIES) if role in ('admin', 'dr_assist') else set()
    if role in ('admin', 'dr_assist') and not can_patient(patient.id, 'identification'):
        allowed.discard(IDENTITY_CATEGORY)
    if not write and role in ('admin', 'nurse') and can_patient(patient.id, 'clinical_documents'):
        allowed.update(set(CATEGORIES) - set(ADMIN_CATEGORIES))
    return allowed


def documents_query(patient):
    query = select(PatientDocument).where(*scope(PatientDocument, patient),
        PatientDocument.category.in_(allowed_categories(patient)))
    if g.membership.role == 'patient':
        query = query.where(PatientDocument.released.is_(True), *downloadable_conditions())
    return query


def downloadable_conditions():
    return (PatientDocument.storage_status == 'stored', PatientDocument.scan_status == 'clean',
            PatientDocument.review_status == 'approved')


def load_document(patient, document_id, *, content=False):
    query = documents_query(patient).where(PatientDocument.id == document_id)
    if content:
        query = query.where(*downloadable_conditions())
    document = db.session.scalar(query.execution_options(populate_existing=True))
    if document is None:
        abort(404)
    return document


def create_upload(patient, category, title, document_date, upload, replacement):
    backend = storage()
    data, mime = validate_file(upload)
    series, version = uuid4().hex, 1
    if replacement is not None:
        if replacement.category != category:
            abort(400)
        series = replacement.series
        last = db.session.scalar(select(func.max(PatientDocument.version)).where(*scope(PatientDocument, patient),
                                 PatientDocument.series == series))
        version = last + 1
    document = PatientDocument(institution_id=patient.institution_id, patient_id=patient.id, uploader_id=current_user.id,
        category=category, title=title, document_date=document_date, series=series, version=version,
        storage_key=f'quarantine/{uuid4().hex}', mime=mime, byte_size=len(data), checksum=sha256(data).hexdigest())
    db.session.add(document)
    db.session.flush()
    audit('document_upload_reserved', 'patient_document', document.id)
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


def scan_document(document):
    """Use an operator-installed private scanner. The result applies to the stored digest."""
    scanner = current_app.extensions.get('document_scanner')
    if not callable(scanner) or document.storage_status != 'stored' or document.scan_status != 'pending':
        abort(409)
    data = verified_bytes(document)
    try:
        clean, engine = scanner(data)
    except Exception:
        raise StorageUnavailable() from None
    if type(clean) is not bool or not isinstance(engine, str) or not 1 <= len(engine) <= 120:
        raise StorageUnavailable()
    document.scan_status = 'clean' if clean else 'blocked'
    document.scanned_at = now()
    document.scan_engine = engine
    audit('document_scan_' + document.scan_status, 'patient_document', document.id)
    db.session.commit()
