from pathlib import Path
import subprocess
import sys
from datetime import date, timedelta
from io import BytesIO
from flask import Blueprint, abort, current_app, g, redirect, render_template, request, send_file, url_for
from sqlalchemy import select
from access import accessible_patient, audit, audit_views, require_roles
from document_services import (EXTENSIONS, MAX_FILE, StorageUnavailable, allowed_categories, create_upload,
    can_download, can_preview, can_replace, download_allowed, documents_query, load_document, scan_document, storage, uploads_enabled, verified_bytes)
from extensions import db
from models.models_documents import CATEGORIES, PatientDocument
from models.models_permissions import now
from overview_services import scope
from .overview import enabled, field, lock_patient, option

bp = Blueprint('documents', __name__, url_prefix='/med/patients/<int:patient_id>/documents')
READERS = ('dr', 'admin', 'dr_assist', 'nurse', 'patient')


def configure_upload_limit(app):
    @app.before_request
    def documents_limit():
        if request.endpoint == 'documents.upload' and app.config['PATIENT_OVERVIEW_ENABLED']:
            request.max_content_length = MAX_FILE + 32768
            request.max_form_memory_size = 131072
            request.max_form_parts = 16


def list_url(patient):
    return url_for('documents.index', patient_id=patient.id)


@bp.errorhandler(StorageUnavailable)
def storage_error(_):
    return render_template('medical/document_error.html', message='Document storage is temporarily unavailable.'), 503


@bp.get('')
@require_roles(*READERS)
def index(patient_id):
    enabled()
    patient = accessible_patient(patient_id)
    category = request.args.get('category', '')
    allowed = allowed_categories(patient)
    query = documents_query(patient, submissions=True)
    if category:
        if category not in allowed:
            abort(404)
        query = query.where(PatientDocument.category == category)
    page = max(1, min(request.args.get('page', default=1, type=int), 10000))
    rows = list(db.session.scalars(query.order_by(PatientDocument.document_date.desc(), PatientDocument.id.desc())
                                   .offset((page - 1) * 25).limit(26)))
    audit_views('patient_document', rows[:25])
    writable = allowed_categories(patient, write=True)
    return render_template('medical/documents.html', patient=patient, documents=rows[:25],
        categories=CATEGORIES, filters=allowed, writable=writable if uploads_enabled() else (),
        manageable=() if g.membership.role == 'patient' else writable,
        can_preview=can_preview, can_download=can_download, downloads=download_allowed(patient),
        can_replace=can_replace, scanner=callable(current_app.extensions.get('document_scanner')),
        category=category, page=page, more=len(rows) > 25)


@bp.post('')
@require_roles('dr', 'admin', 'dr_assist', 'patient')
def upload(patient_id):
    enabled()
    patient = accessible_patient(patient_id)
    category = option('category', allowed_categories(patient, write=True))
    if not uploads_enabled():
        abort(503)
    lock_patient(patient)
    replacement_id = request.form.get('replacement_id', type=int)
    replacement = None
    if request.form.get('replacement_id'):
        if replacement_id is None:
            abort(400)
        replacement = load_document(patient, replacement_id, replacing=True)
    try:
        document_date = date.fromisoformat(request.form.get('document_date', ''))
        file = request.files.get('file')
        if file is None:
            raise ValueError('Choose a file to upload.')
        create_upload(patient, category, field('title', 160, required=True), document_date, file, replacement)
    except ValueError as error:
        db.session.rollback()
        message = str(error) if str(error).startswith(('Choose ', 'The file ')) else 'Enter a valid document date.'
        return render_template('medical/document_error.html', message=message), 400
    return redirect(list_url(patient), code=303)


@bp.get('/<int:document_id>/preview')
@require_roles(*READERS)
def preview(patient_id, document_id):
    enabled()
    patient = accessible_patient(patient_id)
    document = load_document(patient, document_id, content='preview')
    page = request.args.get('page', 1, type=int)
    if not 1 <= page <= 100:
        abort(404)
    pages = 1
    if document.mime == 'application/pdf':
        from pypdf import PdfReader
        pages = len(PdfReader(BytesIO(verified_bytes(document)), strict=True).pages)
        if page > pages:
            abort(404)
    audit_views('patient_document', [document])
    return render_template('medical/document_preview.html', patient=patient, document=document,
        categories=CATEGORIES, download=can_download(document, download_allowed(patient)),
        page=page, pages=pages, embedded=request.args.get('embedded') == '1')


def render_page(data):
    # PDFium is not thread safe. Give each page a short-lived process.
    page = request.args.get('page', 1, type=int)
    if not 1 <= page <= 100:
        abort(404)
    try:
        result = subprocess.run([sys.executable, str(Path(__file__).with_name('pdf_page.py')), str(page)],
                                input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        raise StorageUnavailable() from None
    if result.returncode == 2:
        abort(404)
    if result.returncode or not result.stdout.startswith(b'\x89PNG'):
        raise StorageUnavailable()
    return result.stdout


def serve_document(patient_id, document_id, inline=False, pdf=False):
    enabled()
    patient = accessible_patient(patient_id)
    document = load_document(patient, document_id, content='preview' if inline else 'download')
    if inline and (document.mime == 'application/pdf') != pdf:
        abort(404)
    if inline and not pdf and not can_download(document, download_allowed(patient)):
        abort(404)
    data = verified_bytes(document)
    if pdf:
        data = render_page(data)
    load_document(patient, document_id, content='preview' if inline else 'download')
    action = ('preview_pdf' if pdf else 'preview_image') if inline else 'download'
    audit(action, 'patient_document', document.id)
    db.session.commit()
    mime = 'image/png' if pdf else document.mime
    return send_file(BytesIO(data), mimetype=mime, as_attachment=not inline, conditional=False,
                     download_name='document.' + EXTENSIONS[mime])


@bp.get('/<int:document_id>/download')
@require_roles(*READERS)
def download(patient_id, document_id):
    return serve_document(patient_id, document_id, inline=False)


@bp.get('/<int:document_id>/image')
@require_roles(*READERS)
def image(patient_id, document_id):
    return serve_document(patient_id, document_id, inline=True)


@bp.get('/<int:document_id>/pdf')
@require_roles(*READERS)
def pdf(patient_id, document_id):
    return serve_document(patient_id, document_id, inline=True, pdf=True)


@bp.post('/<int:document_id>/reconcile-upload')
@require_roles('dr', 'admin', 'dr_assist')
def reconcile_upload(patient_id, document_id):
    enabled()
    patient = accessible_patient(patient_id)
    lock_patient(patient)
    document = load_document(patient, document_id)
    if document.category not in allowed_categories(patient, write=True):
        abort(404)
    if document.storage_status not in ('uploading', 'failed') or document.created_at > now() - timedelta(minutes=15):
        abort(409)
    storage().remove(document.storage_key)
    document.storage_status = 'failed'
    audit('reconcile_failed_upload', 'patient_document', document.id)
    db.session.commit()
    return redirect(list_url(patient), code=303)


@bp.post('/<int:document_id>/review')
@require_roles('dr', 'admin', 'dr_assist')
def review(patient_id, document_id):
    enabled()
    patient = accessible_patient(patient_id)
    lock_patient(patient)
    document = load_document(patient, document_id)
    if document.category not in allowed_categories(patient, write=True):
        abort(404)
    action = option('action', ('scan', 'approve', 'reject', 'release', 'withhold', 'revoke'))
    if action == 'scan':
        scan_document(document)
        return redirect(list_url(patient), code=303)
    if action == 'approve':
        if document.scan_status != 'clean' or document.storage_status != 'stored' or document.review_status != 'pending':
            abort(409)
        related = list(db.session.scalars(select(PatientDocument).where(*scope(PatientDocument, patient),
            PatientDocument.series == document.series, PatientDocument.review_status.in_(('approved', 'revoked')))))
        if any(other.version >= document.version for other in related):
            abort(409)
        for other in related:
            other.released = False
            other.review_status = 'superseded'
            audit('supersede_document', 'patient_document', other.id)
        document.review_status = 'approved'
    elif action == 'reject':
        if document.review_status != 'pending':
            abort(409)
        document.review_status = 'rejected'
    else:
        if document.review_status != 'approved':
            abort(409)
        document.released = action == 'release'
        if action == 'revoke':
            document.review_status = 'revoked'
    audit(action + '_document', 'patient_document', document.id)
    db.session.commit()
    return redirect(list_url(patient), code=303)
