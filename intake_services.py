"""Private intake idempotency and candidate matching."""
import hashlib
import hmac
import json
import re
from uuid import uuid4

from flask import abort, current_app, request
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from access import patient_scope
from extensions import db
from models import IntakeSubmission, Patient


def enabled():
    return current_app.config['PATIENT_INTAKE_ENABLED']


def form_key():
    return uuid4().hex if enabled() else None


def claim_submission(institution_id, purpose, actor, *payload):
    if not enabled():
        return True
    nonce = request.form.get('submission_key', '')
    if not re.fullmatch(r'[0-9a-f]{32}', nonce):
        abort(400)
    key = hashlib.sha256(f'{purpose}:{actor}:{nonce}'.encode()).hexdigest()
    secret = current_app.secret_key
    if isinstance(secret, str):
        secret = secret.encode()
    fingerprint = hmac.digest(secret, json.dumps([institution_id, key, *payload]).encode(), 'sha256').hex()
    table = IntakeSubmission.__table__
    insert = postgres_insert if db.session.get_bind().dialect.name == 'postgresql' else sqlite_insert
    statement = insert(table).values(institution_id=institution_id, key=key, fingerprint=fingerprint)
    result = db.session.scalar(statement.on_conflict_do_nothing(index_elements=table.primary_key.columns)
                               .returning(table.c.key))
    if result is not None:
        return True
    stored = db.session.scalar(select(table.c.fingerprint).where(
        table.c.institution_id == institution_id, table.c.key == key))
    if stored is None or not hmac.compare_digest(stored, fingerprint):
        abort(409)
    return False


def duplicate_candidates(name, email, phone, exclude=None):
    matches = [func.lower(func.trim(Patient.name)) == name.strip().lower()]
    if email and email.strip():
        matches.append(func.lower(func.trim(Patient.email)) == email.strip().lower())
    separators = ' ()-.'
    normalized = (phone or '').translate(str.maketrans('', '', separators))
    if re.fullmatch(r'\+?[0-9]{7,15}', normalized):
        column = Patient.phone
        for separator in separators:
            column = func.replace(column, separator, '')
        matches.append(column == normalized)
    return list(db.session.scalars(patient_scope().where(or_(*matches), Patient.id != (exclude or -1))
                                   .order_by(Patient.id).limit(20)))
