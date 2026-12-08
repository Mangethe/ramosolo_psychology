
"""Synthetic rehearsal of the staging upgrade under its restricted web role."""
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
import re

from cryptography.fernet import Fernet
import psycopg
import pyotp
import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url
from werkzeug.security import generate_password_hash

from app import create_app
from extensions import db
from models import AccountVerification, CareAssignment, Membership, User
from test_independent_postgres import PATIENT_RELEASE_TABLES, isolated_database, local_pg
from test_intake import local_future
from test_release_candidate import csrf

ROOT = Path(__file__).resolve().parents[1]
REVIEW = 'supabase/review/'
RESTRICTED_ROLES = ('anon', 'authenticated', 'service_role', 'authenticator', 'ramosolo_mail_worker')


def reviewed_sql(path):
    manifest = (ROOT / 'docs/release-candidate-manifest.md').read_text(encoding='utf-8')
    overview = (ROOT / 'docs/patient-overview-release-review.md').read_text(encoding='utf-8')
    # Windows text checkouts may have CRLF. Match the reviewed canonical Git bytes.
    raw = (ROOT / path).read_text(encoding='utf-8').encode('utf-8')
    entries = (line for line in (manifest + overview).splitlines() if Path(path).name in line)
    recorded = {digest.lower() for line in entries for digest in re.findall(r'[a-fA-F0-9]{64}', line)}
    assert {sha256(raw).hexdigest()} == recorded, path
    return raw.decode('utf-8')


def app_for(connection_url, cleanup, auth_key):
    app = create_app({
        'TESTING': True, 'SECRET_KEY': 'synthetic-staging-integration',
        'SQLALCHEMY_DATABASE_URI': connection_url.set(drivername='postgresql+psycopg').render_as_string(),
        'SQLALCHEMY_ENGINE_OPTIONS': {}, 'DB_SCHEMA': 'ramosolo', 'RAMOSOLO_STAGING': True,
        'PUBLIC_INSTITUTION_ID': 1, 'AUTH_MFA_KEY': auth_key,
        'AUTH_REQUIRE_STAFF_MFA': True, 'WTF_CSRF_ENABLED': True, 'AUTH_SSO_ENABLED': False,
        'PATIENT_INTAKE_ENABLED': False, 'CLINICAL_INTEGRITY_ENABLED': False,
        'OWNED_FOLLOWUP_ENABLED': False, 'PATIENT_OVERVIEW_ENABLED': False,
        'DOCUMENT_UPLOADS_ENABLED': False, 'DOCUMENT_STORAGE_PROJECT': None,
        'DOCUMENT_STORAGE_BUCKET': None, 'DOCUMENT_STORAGE_KEY': None,
        'MEDICAL_FINANCIAL_SUMMARY_ENABLED': False, 'BOOKING_TERMS': {},
        'MAIL_PROVIDER': 'fake', 'MAIL_LIVE_ENABLED': False, 'GMAIL_DAILY_LIMIT': 0,
        'APPOINTMENT_EMAIL_ENABLED': False, 'SMS_PROVIDER': 'disabled',
    })
    with app.app_context():
        cleanup.callback(db.engine.dispose)
    return app


def stage_logins(owner_app, web_app):
    accounts = {'dr': 'fixture-doctor-a', 'nurse': 'fixture-nurse',
                'dr_assist': 'fixture-assistant', 'admin': 'fixture-admin', 'patient': 'fixture-patient'}
    password = 'Synthetic staging rehearsal password 8!'
    with owner_app.app_context():
        encoded = generate_password_hash(password)
        for role in ('nurse', 'admin'):
            user = User(name='Synthetic fixture ' + role, email=accounts[role] + '@example.test',
                        password_hash=encoded)
            db.session.add(user)
            db.session.flush()
            db.session.add(Membership(user_id=user.id, role=role, institution_id=1))
            if role == 'nurse':
                db.session.flush()
                db.session.add(CareAssignment(patient_id=1, nurse_id=user.id))
        for user in db.session.scalars(select(User).where(User.email.in_(
                [name + '@example.test' for name in accounts.values()]))):
            user.password_hash = encoded
            db.session.add(AccountVerification(user_id=user.id, verified_email=user.email, verified_at=1))
        db.session.commit()
    clients = {}
    for role, account in accounts.items():
        client = web_app.test_client()
        response = client.post('/auth/login', data={'csrf_token': csrf(client.get('/auth/login')),
                               'email': account + '@example.test', 'password': password})
        assert response.status_code == 302
        if role != 'patient':
            assert response.location.endswith('/auth/mfa')
            assert client.get('/med').status_code == 302
            enrollment = client.get('/auth/mfa')
            secret = re.search(rb'<code>([A-Z2-7]+)</code>', enrollment.data)[1].decode()
            verified = client.post('/auth/mfa', data={'csrf_token': csrf(enrollment),
                                   'code': pyotp.TOTP(secret).now()})
            assert b'Save your recovery codes' in verified.data
        clients[role] = client
    return clients


def portal_checks(app, clients, overview):
    app.config['PATIENT_OVERVIEW_ENABLED'] = overview
    result = app.test_cli_runner().invoke(args=['check-connections'])
    assert result.exit_code == 0, result.output
    for role, client in clients.items():
        response = client.get('/med')
        assert response.status_code == 200, role
        assert b'Synthetic fixture patient C' not in response.data
        appointments = client.get('/med/appointments')
        assert appointments.status_code == 200 and b'Synthetic fixture service' in appointments.data
        assert client.get('/med/patients/3').status_code == (403 if role == 'patient' else 404)
        if role in ('dr', 'nurse', 'dr_assist'):
            assert client.get('/med/patients/2').status_code == 404
        docs = '/med/patients/1/documents'
        assert client.get(docs).status_code == (200 if overview else 404)
        overview_path = '/med/patients/1/overview'
        overview_response = client.get(overview_path)
        assert overview_response.status_code == 200
        if not overview:
            assert b'patient overview is currently disabled' in overview_response.data
            assert b'No diagnosis or other clinical information is shown' in overview_response.data
        if role != 'admin':
            assert client.get('/med/patients/2/overview').status_code == 404
        if overview and role == 'dr':
            assert client.post(docs, data={'csrf_token': csrf(client.get(docs)),
                                          'category': 'prescription'}).status_code == 503
    guest = app.test_client()
    booking = {'full_name': f'Synthetic staging enquiry {int(overview)}', 'email': 'staging@example.test',
               'phone': '0200000000', 'service_type': 'Individual therapy', 'preferred_at': local_future(),
               'consent': 'on', 'csrf_token': csrf(guest.get('/book'))}
    assert guest.post('/book', data=booking).status_code == 302
    assert booking['full_name'].encode() in clients['admin'].get('/admin/requests').data


def booking_guards(connection):
    return connection.execute("""
        SELECT tgname, pg_get_triggerdef(oid), tgenabled, tgfoid::regprocedure::text
        FROM pg_trigger WHERE tgrelid='ramosolo.appointments'::regclass AND NOT tgisinternal
        ORDER BY tgname
    """).fetchall()


def test_staging_overview_additive_cutover(isolated_database):
    url = make_url(isolated_database)
    assert url.host == '127.0.0.1' and url.database.startswith('qa_')
    with ExitStack() as cleanup, psycopg.connect(isolated_database, autocommit=True) as owner:
        version = owner.execute("SELECT current_setting('server_version')").fetchone()[0]
        print(f'Staging integration rehearsal database: PostgreSQL {version}')
        owner.execute((ROOT / 'tests/fixtures/ramosolo_live_fixture.sql').read_text(encoding='utf-8'))
        owner.execute(reviewed_sql(REVIEW + 'reconciliation_constraints_preflight.sql'))
        owner.execute('SET ROLE postgres')
        for number in range(10, 18):
            path, = (ROOT / 'migrations').glob(f'{number:03}_*.sql')
            owner.execute(reviewed_sql(path.relative_to(ROOT).as_posix()))
        owner.execute('RESET ROLE')
        for role in ('service_role', 'authenticator'):
            owner.execute(psycopg.sql.SQL('CREATE ROLE {} NOLOGIN').format(psycopg.sql.Identifier(role)))
        owner.execute(reviewed_sql('verification/runtime_roles.sql'))
        owner.execute(reviewed_sql(REVIEW + 'runtime_permissions_followup.sql'))
        owner.execute('CREATE ROLE ramosolo_staging_web LOGIN INHERIT NOBYPASSRLS')
        owner.execute('GRANT ramosolo_app_runtime TO ramosolo_staging_web')

        auth_key = Fernet.generate_key()
        owner_app = app_for(url, cleanup, auth_key)
        web_app = app_for(url.set(username='ramosolo_staging_web'), cleanup, auth_key)
        clients = stage_logins(owner_app, web_app)
        portal_checks(web_app, clients, False)
        web_app.config['PATIENT_OVERVIEW_ENABLED'] = True
        missing = web_app.test_cli_runner().invoke(args=['check-connections'])
        assert missing.exit_code == 1
        assert all(name + ' (table)' in missing.output for name in PATIENT_RELEASE_TABLES | {'clinical_workflows'})
        assert 'intake_cases (table)' not in missing.output

        guards = booking_guards(owner)
        assert {'appointment_capacity_guard', 'appointment_assignment_scope'} <= {row[0] for row in guards}
        existing = ('patients', 'appointments', 'admissions', 'booking_requests', 'users', 'clinical_records',
                    'external_practitioners', 'patient_permissions')
        before = {name: owner.execute(f'SELECT * FROM ramosolo.{name} ORDER BY id').fetchall() for name in existing}
        for path in (REVIEW + 'clinical_integrity_draft.sql', 'migrations/018_patient_overview_draft.sql',
                     'migrations/019_private_documents_draft.sql', 'migrations/020_medications_resources_draft.sql'):
            owner.execute(reviewed_sql(path))
        for name in existing:
            assert owner.execute(f'SELECT * FROM ramosolo.{name} ORDER BY id').fetchall() == before[name]
        assert booking_guards(owner) == guards
        with pytest.raises(psycopg.Error) as rejected:
            owner.execute('UPDATE ramosolo.appointments SET institution_id=2 WHERE id=1')
        assert rejected.value.sqlstate in ('23503', '23514', 'P0001')
        assert owner.execute('SELECT * FROM ramosolo.appointments ORDER BY id').fetchall() == before['appointments']

        for name in PATIENT_RELEASE_TABLES | {'clinical_workflows'}:
            assert owner.execute("""
                SELECT relrowsecurity, has_table_privilege('ramosolo_staging_web', oid, 'SELECT'),
                       has_table_privilege('ramosolo_staging_web', oid, 'DELETE,TRUNCATE')
                FROM pg_class WHERE oid=to_regclass(%s)
            """, (f'ramosolo.{name}',)).fetchone() == (True, True, False)
            assert all(owner.execute('SELECT NOT has_table_privilege(%s,%s,%s)',
                (role, f'ramosolo.{name}', 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')).fetchone()[0]
                for role in RESTRICTED_ROLES)
        assert owner.execute("""
            SELECT pg_has_role('ramosolo_staging_web','ramosolo_app_runtime','USAGE'),
                   pg_has_role('ramosolo_staging_web','ramosolo_mail_worker','USAGE'),
                   has_schema_privilege('ramosolo_staging_web','ramosolo','CREATE'),
                   has_table_privilege('ramosolo_staging_web','ramosolo.security_emails','UPDATE'),
                   has_column_privilege('ramosolo_staging_web','ramosolo.security_emails','state','UPDATE')
        """).fetchone() == (True, False, False, False, True)
        assert owner.execute("""
            SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal AND tgenabled='O'
              AND tgname IN ('validate_clinical_workflow', 'preserve_signed_clinical_record')
              AND tgrelid IN ('ramosolo.clinical_workflows'::regclass, 'ramosolo.clinical_records'::regclass)
        """).fetchone() == (2,)
        portal_checks(web_app, clients, True)
        assert [row[0] for row in owner.execute('SELECT version FROM ramosolo.schema_versions ORDER BY version')] == list(range(1, 10))
