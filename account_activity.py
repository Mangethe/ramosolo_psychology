"""Sanitised, idempotent account activity on the existing institution audit log."""
import hashlib
from datetime import datetime, timezone

from sqlalchemy import insert, inspect, select, text

from extensions import db
from models import AuditEvent, Membership, Institution


DETAILS = {
    'account_sign_in_success': ('Sign-in', 'Successful'),
    'account_logout_success': ('Sign-out', 'Successful'),
    'account_password_change_success': ('Password change', 'Successful'),
    'account_authenticator_enrolled_success': ('Authenticator enrolment', 'Successful'),
    'account_authenticator_replaced_success': ('Authenticator replacement', 'Successful'),
    'account_authenticator_removed_success': ('Authenticator removal', 'Successful'),
    'account_recovery_codes_issued_success': ('Recovery codes', 'Issued'),
    'account_recovery_codes_regenerated_success': ('Recovery codes', 'Regenerated'),
    'account_recovery_code_used_success': ('Recovery code use', 'Successful'),
    'account_email_change_requested_success': ('Email change request', 'Successful'),
    'account_email_change_success': ('Email change', 'Successful'),
    'account_phone_change_success': ('Phone change', 'Successful'),
    'account_identity_provider_linked_success': ('Identity provider link', 'Successful'),
    'account_session_revoked_success': ('Session revocation', 'Successful'),
    'account_session_expiry_observed': ('Session expiry', 'Observed'),
    'account_sign_in_failure': ('Sign-in', 'Failed'),
    'account_authentication_failure': ('Authentication check', 'Failed'),
    'account_security_change_failure': ('Security change', 'Failed'),
}

DESCRIPTIONS = {
    'account_sign_in_success': 'A portal sign-in completed.',
    'account_logout_success': 'This portal session was signed out.',
    'account_sign_in_failure': 'A sign-in attempt was not accepted.',
    'account_authentication_failure': 'An account authentication check was not accepted.',
    'account_security_change_failure': 'An account security change did not complete.',
    'account_password_change_success': 'The sign-in password was changed.',
    'account_authenticator_enrolled_success': 'An authenticator was enrolled.',
    'account_authenticator_replaced_success': 'The authenticator was replaced.',
    'account_authenticator_removed_success': 'The authenticator was removed.',
    'account_recovery_codes_issued_success': 'Recovery codes were issued after authenticator enrolment.',
    'account_recovery_codes_regenerated_success': 'Recovery codes were regenerated after authenticator replacement.',
    'account_recovery_code_used_success': 'A single-use recovery code was accepted.',
    'account_email_change_requested_success': 'An email address change was requested.',
    'account_email_change_success': 'The sign-in email address was changed.',
    'account_phone_change_success': 'The verified account phone number was changed.',
    'account_identity_provider_linked_success': 'An identity provider was linked to the account.',
    'account_session_revoked_success': 'One or more portal sessions were revoked.',
    'account_session_expiry_observed': 'An expired portal session was observed during a request.',
}


def detail(action):
    label, outcome = DETAILS.get(action, ('Account activity', 'Recorded'))
    return label, outcome, DESCRIPTIONS.get(action, 'A sanitised account event was recorded.')


def memberships_for(user_id):
    return list(db.session.scalars(select(Membership).join(Institution).where(
        Membership.user_id == user_id, Membership.enabled.is_(True),
        Institution.kind == 'medical').order_by(Membership.institution_id)))


def record(user, action, event_id, *, actor_id=None, memberships=None):
    """Record statically named facts; event_id is hashed before it reaches storage."""
    memberships = memberships if memberships is not None else memberships_for(user.id)
    if not memberships:
        return
    for membership in memberships:
        digest = hashlib.sha256(
            f'ramosolo-account-v1:{membership.institution_id}:{user.id}:{action}:{event_id}'.encode()
        ).hexdigest()
        values = dict(institution_id=membership.institution_id,
            actor_id=actor_id or user.id, action=action, resource_type='account',
            resource_id=user.id, created_at=datetime.now(timezone.utc).replace(tzinfo=None))
        engine = db.session.get_bind()
        supported = getattr(engine, '_ramosolo_account_activity_key_supported', None)
        if supported is None:
            inspector = inspect(db.session.connection())
            columns = {column['name'] for column in inspector.get_columns('audit_events')}
            indexes = inspector.get_indexes('audit_events')
            key_index = next((index for index in indexes
                              if index['name'] == 'uq_audit_events_event_key'), None)
            index_options = key_index.get('dialect_options', {}) if key_index else {}
            predicate = ' '.join(str(value) for name, value in index_options.items()
                                 if name.endswith('_where')).lower()
            supported = bool(
                'event_key' in columns and key_index and key_index.get('unique')
                and key_index.get('column_names') == ['event_key']
                and 'event_key is not null' in predicate
            )
            setattr(engine, '_ramosolo_account_activity_key_supported', supported)
        if supported:
            values['event_key'] = digest
            db.session.execute(text("""
                INSERT INTO audit_events
                    (institution_id, actor_id, action, resource_type, resource_id, created_at, event_key)
                VALUES
                    (:institution_id, :actor_id, :action, :resource_type, :resource_id, :created_at, :event_key)
                ON CONFLICT (event_key) WHERE event_key IS NOT NULL DO NOTHING
            """), values)
        else:
            # Preserve sign-in and existing audit paths before draft 021 exists.
            # This compatibility write is intentionally not deduplicated; the
            # reviewed column and unique index enable atomic retry suppression.
            db.session.execute(insert(AuditEvent).values(**values))


def current_user_events(user_id, institution_id, limit=100):
    return list(db.session.execute(select(AuditEvent.id, AuditEvent.action,
        AuditEvent.created_at).where(
        AuditEvent.institution_id == institution_id, AuditEvent.resource_type == 'account',
        AuditEvent.resource_id == user_id,
        AuditEvent.action.in_(DETAILS)).order_by(AuditEvent.created_at.desc(),
                                                  AuditEvent.id.desc()).limit(limit)))
