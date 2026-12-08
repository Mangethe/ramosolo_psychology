"""Real local PostgreSQL tests. Never accepts a live URL or imports credentials."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
import os
import socket
import subprocess
import tempfile
import threading
import uuid
import json
import pytest
import psycopg
from psycopg import sql
from sqlalchemy import select, func, create_engine, inspect, text
from sqlalchemy.exc import ProgrammingError
from app import create_app
from extensions import db
from models import (AccountVerification, User, Institution, Membership, Patient, CareAssignment, CarePlan,
                    Appointment, ContinuityEvent, ContinuityHistory, ClinicalRecord)
from medical_services import utcnow, TZ
from continuity_services import KINDS

ROOT=Path(__file__).resolve().parents[1]
BIN=Path(os.environ.get('RAMOSOLO_POSTGRES_BIN', 'C:/Program Files/PostgreSQL/18/bin'))
AUTH_TABLES = {'portal_sessions', 'account_verifications', 'security_emails', 'authenticators',
               'auth_recovery_codes', 'pending_authentications', 'federated_identities', 'oidc_exchanges',
               'account_recoveries'}
DELIVERY_TABLES = {'appointment_emails', 'delivery_limits', 'verified_phones', 'phone_challenges'}
PIPELINE_TABLES = {'email_delivery_runs'}
INTAKE_TABLES = {'intake_cases', 'intake_submissions'}
CLINICAL_INTEGRITY_TABLES = {'clinical_workflows'}
PATIENT_RELEASE_TABLES = {'patient_overviews', 'diagnosis_reviews', 'practitioner_disciplines',
    'appointment_classifications', 'external_visits', 'patient_documents', 'medication_records', 'resource_approvals'}
POST_RECONCILIATION_TABLES = (AUTH_TABLES | DELIVERY_TABLES | PIPELINE_TABLES | INTAKE_TABLES
                              | CLINICAL_INTEGRITY_TABLES | PATIENT_RELEASE_TABLES)


def test_factory_cli_schema_after_rollback_and_connection_reuse(isolated_database):
    from flask import has_app_context
    assert not has_app_context()
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        connection.execute('CREATE SCHEMA ramosolo')
    app = create_app({'TESTING': True, 'SECRET_KEY': 'synthetic-startup',
        'SQLALCHEMY_DATABASE_URI': isolated_database.replace('postgresql://', 'postgresql+psycopg://', 1),
        'SQLALCHEMY_ENGINE_OPTIONS': {'pool_size': 1, 'max_overflow': 0},
        'DB_SCHEMA': 'ramosolo'})
    assert not has_app_context()
    try:
        with app.app_context():
            engine = db.engine
            db.create_all()  # Only the isolated synthetic database.
            with engine.connect() as connection:
                physical = connection.connection.driver_connection
                assert connection.scalar(text('SELECT current_schema()')) == 'ramosolo'
                connection.rollback()
                assert connection.scalar(text('SELECT current_schema()')) == 'ramosolo'
            with engine.connect() as connection:
                assert connection.connection.driver_connection is physical
                assert connection.scalar(text('SELECT current_schema()')) == 'ramosolo'
                # Commit a different session setting to prove checkout restores it.
                connection.execute(text('SET SESSION search_path TO public'))
                connection.commit()
        for _ in range(2):
            result = app.test_cli_runner().invoke(args=['check-connections', '--only', 'database'])
            assert result.exit_code == 0, result.output
            assert 'schema ramosolo. No records changed.' in result.output
            assert not has_app_context()
        with app.app_context():
            with engine.connect() as connection:
                assert connection.connection.driver_connection is physical
                assert connection.scalar(text('SELECT current_schema()')) == 'ramosolo'
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()


def test_reconciliation_draft_aborts_atomically_on_incompatible_catalog(isolated_database):
    """The new production draft must refuse an incomplete synthetic baseline."""
    from psycopg.errors import RaiseException
    draft=(ROOT/'migrations'/'010_ramosolo_live_reconciliation_draft.sql').read_text(encoding='utf-8')
    with psycopg.connect(isolated_database,autocommit=True) as connection:
        connection.execute('CREATE SCHEMA ramosolo')
        connection.execute('CREATE TABLE ramosolo.schema_versions(version integer PRIMARY KEY)')
        connection.execute('INSERT INTO ramosolo.schema_versions VALUES (1),(2),(3),(4),(5),(6)')
        with pytest.raises(RaiseException):
            connection.execute(draft)
        connection.rollback()
        assert connection.execute('SELECT version FROM ramosolo.schema_versions ORDER BY version').fetchall()==[(1,),(2,),(3,),(4,),(5,),(6,)]
        assert connection.execute("SELECT to_regclass('ramosolo.care_plans')").fetchone()[0] is None
        assert connection.execute("SELECT to_regclass('ramosolo.appointment_proposals')").fetchone()[0] is None


def test_reconciliation_draft_applies_to_reconstructed_production_fixture(isolated_database):
    """Apply the actual checked-in draft to a metadata-reconstructed clone."""
    fixture = (ROOT/'tests'/'fixtures'/'ramosolo_live_fixture.sql').read_text(encoding='utf-8')
    draft = (ROOT/'migrations'/'010_ramosolo_live_reconciliation_draft.sql').read_text(encoding='utf-8')
    snapshot = json.loads((ROOT/'tests'/'fixtures'/'ramosolo_live_catalog.json').read_text(encoding='utf-8'))['snapshot']
    ledger_write = "INSERT INTO ramosolo.schema_versions(version) VALUES (7),(8),(9);"
    assert draft.count(ledger_write) == 1
    ledger_position = draft.index(ledger_write)
    for required_postcondition in (
        'Target table postcondition failed', 'ORM column postcondition failed',
        'Trigger inventory postcondition failed', 'Coordination trigger postcondition failed',
        'Target table or sequence owner postcondition failed',
        'Coordination routine grants postcondition failed',
        'Existing trigger changed during reconciliation: appointments.appointment_capacity_guard',
    ):
        assert draft.index(required_postcondition) < ledger_position
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        connection.execute(fixture)
        assert connection.execute('SELECT count(*) FROM ramosolo.schema_versions').fetchone()[0] == 6
        assert connection.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='ramosolo' AND c.relkind='r'").fetchone()[0] == len(snapshot['tables'])
        assert connection.execute("SELECT count(*) FROM information_schema.columns WHERE table_schema='ramosolo'").fetchone()[0] == len(snapshot['columns'])
        assert connection.execute("SELECT count(*) FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace WHERE n.nspname='ramosolo' AND c.contype <> 'n'").fetchone()[0] == len(snapshot['constraints'])
        assert connection.execute("SELECT count(*) FROM pg_indexes WHERE schemaname='ramosolo'").fetchone()[0] == len(snapshot['indexes'])
        assert connection.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='ramosolo' AND c.relkind='S'").fetchone()[0] == len(snapshot['sequences'])
        assert connection.execute("SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='ramosolo' AND NOT t.tgisinternal").fetchone()[0] == len(snapshot['triggers'])
        assert connection.execute("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='ramosolo'").fetchone()[0] == len(snapshot['functions'])
        # pg_get_* definitions include schema qualification only when ramosolo is outside search_path.
        connection.execute('SET search_path TO public')
        actual_columns = connection.execute("SELECT t.relname,a.attnum::text,a.attname,format_type(a.atttypid,a.atttypmod),coalesce(pg_get_expr(d.adbin,d.adrelid),''),coalesce(a.attidentity::text,''),coalesce(a.attgenerated::text,''),a.attnotnull::text FROM pg_attribute a JOIN pg_class t ON t.oid=a.attrelid JOIN pg_namespace n ON n.oid=t.relnamespace LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum WHERE n.nspname='ramosolo' AND t.relkind IN ('r','p') AND a.attnum>0 AND NOT a.attisdropped ORDER BY t.relname,a.attnum").fetchall()
        expected_columns = [(c['table'],str(c['position']),c['name'],c['type'],c['default'] or '',c['identity'] or '',c['generated'] or '',str(bool(c['not_null'])).lower()) for c in sorted(snapshot['columns'],key=lambda c:(c['table'],c['position']))]
        if actual_columns != expected_columns:
            print('Fixture column signature mismatches:',[(expected,actual) for expected,actual in zip(expected_columns,actual_columns) if expected!=actual][:20])
        assert actual_columns == expected_columns
        actual_functions = dict(connection.execute("SELECT p.proname,md5(p.prosrc) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='ramosolo'").fetchall())
        assert actual_functions == {row['name']:row['source_md5'] for row in snapshot['functions']}
        actual_function_security = {name: (owner, config, security_definer, acl)
            for name, owner, config, security_definer, acl in connection.execute("""
                SELECT p.proname,pg_get_userbyid(p.proowner),p.proconfig,p.prosecdef,p.proacl::text
                FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='ramosolo'
            """).fetchall()}
        assert actual_function_security == {row['name']: (row['owner'], row['config'],
            row['security_definer'], row['acl']) for row in snapshot['functions']}
        actual_triggers = {(table,name):definition for table,name,definition in connection.execute("SELECT c.relname,t.tgname,pg_get_triggerdef(t.oid) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='ramosolo' AND NOT t.tgisinternal").fetchall()}
        assert actual_triggers == {(row['table'],row['name']):row['definition'] for row in snapshot['triggers']}
        actual_trigger_states = {(table,name):state for table,name,state in connection.execute("SELECT c.relname,t.tgname,t.tgenabled::text FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='ramosolo' AND NOT t.tgisinternal").fetchall()}
        assert actual_trigger_states == {(row['table'],row['name']):row['enabled'] for row in snapshot['triggers']}
        actual_constraints = {(table,name):(kind,deferrable,deferred,validated) for table,name,kind,deferrable,deferred,validated in connection.execute("SELECT t.relname,c.conname,c.contype::text,c.condeferrable,c.condeferred,c.convalidated FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace WHERE n.nspname='ramosolo' AND c.contype <> 'n'").fetchall()}
        assert actual_constraints == {(row['table'],row['name']):(row['type'],row['deferrable'],row['initially_deferred'],row['validated']) for row in snapshot['constraints']}
        production_constraints = {(row['table'],row['name']):row['definition'] for row in snapshot['constraints']}
        for key in (('appointments','appointment_identity'),('appointments','appointment_interval')):
            actual = connection.execute("SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid WHERE t.relname=%s AND c.conname=%s",key).fetchone()[0]
            assert actual == production_constraints[key]
        actual_indexes = dict(connection.execute("SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='ramosolo'").fetchall())
        assert actual_indexes == {row['name']:row['definition'] for row in snapshot['indexes']}
        actual_tables = {name: (owner, rls, force_rls, acl) for name,owner,rls,force_rls,acl in connection.execute("""
            SELECT c.relname,pg_get_userbyid(c.relowner),c.relrowsecurity,c.relforcerowsecurity,c.relacl::text
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='ramosolo' AND c.relkind='r'
        """).fetchall()}
        expected_table_grants = {row['table']: row for row in snapshot['table_grants']}
        assert actual_tables == {row['name']:(row['owner'],row['rls'],row['force_rls'],expected_table_grants[row['name']]['acl'])
            for row in snapshot['tables']}
        actual_sequences = {name:(owner,seqtype,increment,minimum,maximum,start,cache,cycle,acl)
            for name,owner,seqtype,increment,minimum,maximum,start,cache,cycle,acl in connection.execute("""
                SELECT c.relname,pg_get_userbyid(c.relowner),format_type(s.seqtypid,NULL),s.seqincrement,s.seqmin,s.seqmax,
                    s.seqstart,s.seqcache,s.seqcycle,c.relacl::text
                FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_sequence s ON s.seqrelid=c.oid
                WHERE n.nspname='ramosolo'
            """).fetchall()}
        assert actual_sequences == {row['name']:(row['owner'],row['type'],row['increment'],row['min'],row['max'],
            row['start'],row['cache'],row['cycle'],row['acl']) for row in snapshot['sequences']}
        schema_owner, schema_acl = connection.execute("SELECT pg_get_userbyid(nspowner),nspacl::text FROM pg_namespace WHERE nspname='ramosolo'").fetchone()
        assert (schema_owner, schema_acl) == ('postgres', '{postgres=UC/postgres}')
        assert connection.execute("SELECT count(*) FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace WHERE d.defaclrole='postgres'::regrole AND (d.defaclnamespace=0 OR n.nspname='ramosolo')").fetchone()[0] == 0
        before = connection.execute("SELECT to_jsonb(a) FROM ramosolo.appointments a WHERE id=1").fetchone()[0]
        connection.execute('SET ROLE postgres')
        connection.execute(draft)
        connection.execute('RESET ROLE')
        assert connection.execute('SELECT version FROM ramosolo.schema_versions ORDER BY version').fetchall() == [(n,) for n in range(1, 10)]
        assert connection.execute("SELECT name FROM ramosolo.institutions ORDER BY id").fetchall() == [
            ('Synthetic fixture practice A',), ('Synthetic fixture practice B',)]
        after = connection.execute("SELECT to_jsonb(a) FROM ramosolo.appointments a WHERE id=1").fetchone()[0]
        assert after == before
        with pytest.raises(psycopg.errors.RaiseException):
            connection.execute(draft)
        connection.rollback()
        assert connection.execute('SELECT version FROM ramosolo.schema_versions ORDER BY version').fetchall() == [
            (n,) for n in range(1, 10)]
        orm_columns = {(table.name, column.name) for table in db.metadata.tables.values()
            if table.name not in POST_RECONCILIATION_TABLES
            for column in table.columns}
        fixture_columns = set(connection.execute("SELECT table_name,column_name FROM information_schema.columns WHERE table_schema='ramosolo'").fetchall())
        assert orm_columns <= fixture_columns
        assert connection.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='ramosolo' AND table_type='BASE TABLE'").fetchone()[0] == 51
        assert connection.execute("SELECT to_jsonb(a) FROM ramosolo.appointments a WHERE id=1").fetchone()[0] == before


def _reconstructed_fixture_and_draft(connection):
    fixture = (ROOT/'tests'/'fixtures'/'ramosolo_live_fixture.sql').read_text(encoding='utf-8')
    draft = (ROOT/'migrations'/'010_ramosolo_live_reconciliation_draft.sql').read_text(encoding='utf-8')
    connection.execute(fixture)
    connection.execute('SET ROLE postgres')
    connection.execute(draft)
    connection.execute('RESET ROLE')


def test_constraint_fingerprint_is_order_stable_and_rejects_definition_drift(isolated_database):
    """Equivalent metadata order hashes identically; a changed check is rejected."""
    from psycopg.errors import RaiseException
    from verification.constraint_fingerprint import (
        constraint_fingerprint,
        sql_constraint_fingerprint_expression,
    )

    snapshot = json.loads(
        (ROOT/'tests'/'fixtures'/'ramosolo_live_catalog.json').read_text(encoding='utf-8')
    )['snapshot']
    fixture_profile = json.loads(
        (ROOT/'tests'/'fixtures'/'ramosolo_pg17_fixture_profile.json').read_text(encoding='utf-8')
    )
    constraints = snapshot['constraints']
    expected = constraint_fingerprint(constraints)
    assert constraint_fingerprint(list(reversed(constraints))) == expected

    fixture = (ROOT/'tests'/'fixtures'/'ramosolo_live_fixture.sql').read_text(encoding='utf-8')
    draft = (ROOT/'migrations'/'010_ramosolo_live_reconciliation_draft.sql').read_text(encoding='utf-8')
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        connection.execute(fixture)
        connection.execute('SET search_path TO public')
        actual = connection.execute(
            f'SELECT {sql_constraint_fingerprint_expression()}'
        ).fetchone()[0]
        actual_rows = connection.execute('''
            SELECT t.relname,c.conname,c.contype::text,pg_get_constraintdef(c.oid),
                   c.condeferrable,c.condeferred,c.convalidated
            FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid
            JOIN pg_namespace n ON n.oid=t.relnamespace
            WHERE n.nspname='ramosolo' AND c.contype <> 'n'
        ''').fetchall()
        expected_rows = {
            (row['table'],row['name']):(
                row['type'],row['definition'],row['deferrable'],
                row['initially_deferred'],row['validated'],
            ) for row in constraints
        }
        actual_map = {(table,name):(kind,definition,deferrable,deferred,validated)
            for table,name,kind,definition,deferrable,deferred,validated in actual_rows}
        assert set(actual_map) == set(expected_rows)
        fixture_constraint_rows = [
            {
                'table':table,'name':name,'type':kind,'definition':definition,
                'deferrable':deferrable,'initially_deferred':deferred,'validated':validated,
            }
            for table,name,kind,definition,deferrable,deferred,validated in actual_rows
        ]
        definition_differences = [
            (key, expected_rows[key], actual_map.get(key))
            for key in expected_rows if expected_rows[key] != actual_map.get(key)
        ]
        assert len(definition_differences) == fixture_profile['definition_render_differences']
        assert all(
            expected_rows[key][0] == actual_map[key][0]
            and expected_rows[key][2:] == actual_map[key][2:]
            for key, _, _ in definition_differences
        )
        fixture_fingerprint = constraint_fingerprint(fixture_constraint_rows)
        assert actual == fixture_fingerprint == fixture_profile['constraint_fingerprint']
        assert fixture_fingerprint != expected

        preflight = (ROOT/'supabase/review/reconciliation_constraints_preflight.sql').read_text(encoding='utf-8')
        connection.execute(preflight)
        connection.execute('''
            ALTER TABLE ramosolo.appointments DROP CONSTRAINT appointments_status_check;
            ALTER TABLE ramosolo.appointments
              ADD CONSTRAINT appointments_status_check CHECK (status <> 'synthetic_drift');
        ''')
        connection.execute('SET ROLE postgres')
        with pytest.raises(RaiseException, match='Existing constraint definition drift'):
            connection.execute(preflight)
        connection.rollback()
        # The immutable migration checks the definition fingerprint itself on PostgreSQL 17.
        if connection.info.server_version // 10000 == 17:
            with pytest.raises(RaiseException, match='Existing constraint definition drift'):
                connection.execute(draft)
            connection.rollback()
        connection.execute('RESET ROLE')
        assert connection.execute(
            'SELECT version FROM ramosolo.schema_versions ORDER BY version'
        ).fetchall() == [(n,) for n in range(1, 7)]
        assert connection.execute(
            "SELECT to_regclass('ramosolo.care_plans')"
        ).fetchone()[0] is None
        assert connection.execute(
            "SELECT to_regclass('ramosolo.appointment_proposals')"
        ).fetchone()[0] is None


def test_reconciliation_draft_rejects_observed_schema_drift_atomically(isolated_database):
    """A full fixture with an unexpected definition must not get partial DDL."""
    from psycopg.errors import RaiseException
    fixture = (ROOT/'tests'/'fixtures'/'ramosolo_live_fixture.sql').read_text(encoding='utf-8')
    draft = (ROOT/'migrations'/'010_ramosolo_live_reconciliation_draft.sql').read_text(encoding='utf-8')
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        connection.execute(fixture)
        connection.execute("ALTER TABLE ramosolo.appointments ALTER COLUMN schedule_version SET DEFAULT 2")
        sentinel = connection.execute("SELECT to_jsonb(a) FROM ramosolo.appointments a WHERE id=1").fetchone()[0]
        connection.execute('SET ROLE postgres')
        with pytest.raises(RaiseException, match='Existing column definition drift'):
            connection.execute(draft)
        connection.rollback()
        connection.execute('RESET ROLE')
        assert connection.execute('SELECT version FROM ramosolo.schema_versions ORDER BY version').fetchall() == [
            (n,) for n in range(1, 7)]
        assert connection.execute("SELECT to_regclass('ramosolo.care_plans')").fetchone()[0] is None
        assert connection.execute("SELECT to_regclass('ramosolo.appointment_proposals')").fetchone()[0] is None
        assert connection.execute("SELECT to_jsonb(a) FROM ramosolo.appointments a WHERE id=1").fetchone()[0] == sentinel
        assert connection.execute("SELECT column_default FROM information_schema.columns WHERE table_schema='ramosolo' AND table_name='appointments' AND column_name='schedule_version'").fetchone()[0] == '2'


def test_reconciliation_draft_rolls_back_after_midflight_failure(isolated_database):
    """A post-apply DDL failure rolls back earlier objects and ledger writes."""
    from psycopg.errors import RaiseException
    fixture = (ROOT/'tests'/'fixtures'/'ramosolo_live_fixture.sql').read_text(encoding='utf-8')
    draft = (ROOT/'migrations'/'010_ramosolo_live_reconciliation_draft.sql').read_text(encoding='utf-8')
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        connection.execute(fixture)
        connection.execute('''
            CREATE FUNCTION public.abort_after_synthetic_care_plans() RETURNS event_trigger
            LANGUAGE plpgsql AS $$
            BEGIN
              IF EXISTS (SELECT 1 FROM pg_event_trigger_ddl_commands()
                         WHERE command_tag='CREATE TABLE' AND object_identity='ramosolo.care_plans') THEN
                RAISE EXCEPTION 'synthetic mid-migration fault';
              END IF;
            END $$;
            CREATE EVENT TRIGGER synthetic_reconciliation_fault ON ddl_command_end
              EXECUTE FUNCTION public.abort_after_synthetic_care_plans();
        ''')
        sentinel = connection.execute("SELECT to_jsonb(a) FROM ramosolo.appointments a WHERE id=1").fetchone()[0]
        connection.execute('SET ROLE postgres')
        with pytest.raises(RaiseException, match='synthetic mid-migration fault'):
            connection.execute(draft)
        connection.rollback()
        connection.execute('RESET ROLE')
        assert connection.execute('SELECT version FROM ramosolo.schema_versions ORDER BY version').fetchall() == [
            (n,) for n in range(1, 7)]
        assert connection.execute("SELECT to_regclass('ramosolo.care_plans')").fetchone()[0] is None
        assert connection.execute("SELECT to_regclass('ramosolo.appointment_proposals')").fetchone()[0] is None
        assert connection.execute("SELECT to_jsonb(a) FROM ramosolo.appointments a WHERE id=1").fetchone()[0] == sentinel


def test_reconciliation_draft_rolls_back_when_postcondition_fails(isolated_database):
    """A failed final safeguard check cannot leave objects or ledger entries."""
    from psycopg.errors import RaiseException
    fixture = (ROOT/'tests'/'fixtures'/'ramosolo_live_fixture.sql').read_text(encoding='utf-8')
    draft = (ROOT/'migrations'/'010_ramosolo_live_reconciliation_draft.sql').read_text(encoding='utf-8')
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        connection.execute(fixture)
        connection.execute('''
            CREATE FUNCTION public.disable_first_reconciliation_trigger() RETURNS event_trigger
            LANGUAGE plpgsql AS $$
            BEGIN
              IF TG_TAG='CREATE TRIGGER' THEN
                ALTER TABLE ramosolo.notification_outbox DISABLE TRIGGER coordination_outbox_permission_guard;
              END IF;
            END $$;
            CREATE EVENT TRIGGER synthetic_postcondition_fault ON ddl_command_end
              EXECUTE FUNCTION public.disable_first_reconciliation_trigger();
        ''')
        connection.execute('SET ROLE postgres')
        with pytest.raises(RaiseException, match='Coordination trigger postcondition failed'):
            connection.execute(draft)
        connection.rollback()
        connection.execute('RESET ROLE')
        assert connection.execute('SELECT version FROM ramosolo.schema_versions ORDER BY version').fetchall() == [
            (n,) for n in range(1, 7)]
        assert connection.execute("SELECT to_regclass('ramosolo.care_plans')").fetchone()[0] is None
        assert connection.execute("SELECT to_regclass('ramosolo.appointment_proposals')").fetchone()[0] is None
        assert connection.execute("SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='ramosolo' AND NOT t.tgisinternal").fetchone()[0] == 32


def existing_projection(connection, tables=None):
    if tables is None:
        tables = {}
        for table, column in connection.execute(
                "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'ramosolo' "
                "AND table_name <> 'schema_versions' ORDER BY table_name, ordinal_position"):
            tables.setdefault(table, []).append(column)
    rows = {}
    for table, columns in tables.items():
        statement = sql.SQL('SELECT row_to_json(projected)::text AS evidence FROM '
            '(SELECT {} FROM ramosolo.{}) projected ORDER BY evidence').format(
                sql.SQL(', ').join(map(sql.Identifier, columns)), sql.Identifier(table))
        rows[table] = connection.execute(statement).fetchall()
    return tables, rows


def existing_table_grants(connection):
    return dict((table, (owner, acl, rls, force)) for table, owner, acl, rls, force in connection.execute(
        "SELECT c.relname, pg_get_userbyid(c.relowner), c.relacl::text, c.relrowsecurity, c.relforcerowsecurity "
        "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname='ramosolo' AND c.relkind='r'"))


def test_reconciliation_migrated_fixture_supports_app_writes_and_boundaries(isolated_database):
    """Exercise the actual SQL draft through Flask against the reconstructed live schema."""
    from datetime import time, timezone
    from hashlib import sha256
    from sqlalchemy import func
    from models import AvailabilityPolicy, AvailabilitySession, AppointmentProposal, CalendarHistory
    from medical_services import utcnow
    from scheduling_services import local_day
    from test_calendar import local, utc_on
    fixture = (ROOT/'tests'/'fixtures'/'ramosolo_live_fixture.sql').read_bytes().decode('utf-8')
    # Compare the reviewed SQL in canonical repository form across Windows CRLF checkouts.
    reviewed = (ROOT/'migrations'/'010_ramosolo_live_reconciliation_draft.sql').read_bytes().replace(b'\r\n', b'\n')
    assert sha256(reviewed).hexdigest() == '50067e6fe6898c494d153943242e4f277d9a50bc49695d01b51d69860e054a34'
    draft = reviewed.decode('utf-8')
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        connection.execute(fixture)
        tables, original = existing_projection(connection)
        original_grants = existing_table_grants(connection)
        connection.execute('SET ROLE postgres')
        connection.execute(draft)
        assert existing_projection(connection, tables)[1] == original
        assert {table: acl for table, acl in existing_table_grants(connection).items()
                if table in original_grants} == original_grants
        connection.execute(
            "INSERT INTO ramosolo.clinical_records(institution_id,patient_id,author_id,kind,content,created_at) "
            "VALUES (1,1,1,'diagnoses','Synthetic migration preservation record',timestamp '2026-11-17 08:00:00')")
        tables, reconciled = existing_projection(connection)
        reconciled_grants = existing_table_grants(connection)
        for number in range(11, 15):
            connection.execute(migration(number))
        assert existing_projection(connection, tables)[1] == reconciled
        assert {table: acl for table, acl in existing_table_grants(connection).items()
                if table in reconciled_grants} == reconciled_grants
        assert connection.execute('SELECT version FROM ramosolo.schema_versions ORDER BY version').fetchall() == [
            (version,) for version in range(1, 10)]
        for table in AUTH_TABLES:
            assert existing_table_grants(connection)[table][0] == 'postgres'
            assert connection.execute(sql.SQL('SELECT count(*) FROM ramosolo.{}').format(
                sql.Identifier(table))).fetchone() == (0,)
        for number in (15, 16, 17):
            connection.execute(migration(number))
        assert existing_projection(connection, tables)[1] == reconciled
        for table in DELIVERY_TABLES:
            owner, _, rls, _ = existing_table_grants(connection)[table]
            assert owner == 'postgres' and rls
            assert connection.execute("SELECT has_table_privilege('anon', %s, 'SELECT'), "
                "has_table_privilege('authenticated', %s, 'SELECT')",
                ('ramosolo.' + table, 'ramosolo.' + table)).fetchone() == (False, False)
            assert connection.execute(sql.SQL('SELECT count(*) FROM ramosolo.{}').format(
                sql.Identifier(table))).fetchone() == (0,)
        connection.execute('RESET ROLE')
        assert connection.execute("""SELECT conname, convalidated FROM pg_constraint
            WHERE conrelid = 'ramosolo.appointments'::regclass AND conname IN
            ('appointment_patient_institution_fkey', 'appointment_request_institution_fkey')
            ORDER BY conname""").fetchall() == [('appointment_patient_institution_fkey', True),
                                                ('appointment_request_institution_fkey', True)]
        connection.execute((ROOT/'verification'/'runtime_roles.sql').read_text(encoding='utf-8'))
        followup_permissions = (ROOT/'supabase/review/runtime_permissions_followup.sql').read_text(encoding='utf-8')
        connection.execute('GRANT postgres TO ramosolo_app_runtime')
        with pytest.raises(psycopg.errors.RaiseException, match='A Ramosolo service role'):
            connection.execute(followup_permissions)
        connection.rollback()
        connection.execute('REVOKE postgres FROM ramosolo_app_runtime')
        connection.execute('GRANT SELECT (id) ON ramosolo.patients TO anon')
        with pytest.raises(psycopg.errors.RaiseException, match='Data API role has Ramosolo privileges'):
            connection.execute(followup_permissions)
        connection.rollback()
        connection.execute('REVOKE SELECT (id) ON ramosolo.patients FROM anon')
        connection.execute(followup_permissions)
        intake_tables_before, intake_rows_before = existing_projection(connection)
        connection.execute((ROOT/'supabase/review/patient_intake_draft.sql').read_text(encoding='utf-8'))
        assert existing_projection(connection, intake_tables_before)[1] == intake_rows_before
        assert connection.execute("SELECT has_table_privilege('anon', 'ramosolo.intake_cases', 'SELECT'), "
            "has_table_privilege('ramosolo_app_runtime', 'ramosolo.intake_cases', 'UPDATE'), "
            "has_table_privilege('ramosolo_app_runtime', 'ramosolo.intake_submissions', 'UPDATE')").fetchone() == (
                False, True, False)
        existing_tables, rows_before_authority = existing_projection(connection)
        grants_before_authority = existing_table_grants(connection)
        ledger_query = 'SELECT version FROM ramosolo.schema_versions ORDER BY version'
        ledger_before_authority = connection.execute(ledger_query).fetchall()
        connection.execute((ROOT/'supabase/review/representative_authority_draft.sql').read_text(encoding='utf-8'))
        assert existing_projection(connection, existing_tables)[1] == rows_before_authority
        grants_after_authority = existing_table_grants(connection)
        assert {table: grants_after_authority[table] for table in grants_before_authority} == grants_before_authority
        assert connection.execute(ledger_query).fetchall() == ledger_before_authority
        assert connection.execute('SELECT count(*) FROM ramosolo.representative_authority_decisions').fetchone() == (0,)
        authority_insert = """INSERT INTO ramosolo.representative_authority_decisions
            (institution_id, patient_id, representative_account_id, recorded_by_account_id,
             purpose, outcome, policy_version, evidence_reference, valid_until)
            VALUES (1, %s, 4, 1, %s, 'granted', 'synthetic-policy-v1', %s, now() + interval '1 day')"""
        evidence = uuid.uuid4()
        connection.execute(authority_insert, (2, 'appointment_logistics', evidence))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            connection.execute(authority_insert, (3, 'appointment_logistics', evidence))
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(authority_insert, (2, 'clinical_records', evidence))
        for role in ('anon', 'authenticated', 'ramosolo_app_runtime', 'ramosolo_mail_worker'):
            connection.execute(sql.SQL('SET ROLE {}').format(sql.Identifier(role)))
            try:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    connection.execute('SELECT id FROM ramosolo.representative_authority_decisions')
            finally:
                connection.execute('RESET ROLE')
        for statement in (ROOT/'supabase/review/security_runtime_readonly.sql').read_text(encoding='utf-8').split(';'):
            if statement.strip():
                connection.execute(statement)
        assert connection.execute("""SELECT
            has_table_privilege('ramosolo_app_runtime', 'ramosolo.attendance_followup_reviews', 'INSERT'),
            has_sequence_privilege('ramosolo_app_runtime', 'ramosolo.attendance_followup_reviews_id_seq', 'USAGE'),
            has_table_privilege('ramosolo_app_runtime', 'ramosolo.audit_events', 'UPDATE,DELETE,TRUNCATE'),
            has_table_privilege('ramosolo_app_runtime', 'ramosolo.account_recoveries', 'SELECT'),
            has_table_privilege('ramosolo_app_runtime', 'ramosolo.availability_policies', 'INSERT,UPDATE'),
            has_table_privilege('ramosolo_app_runtime', 'ramosolo.federated_identities', 'UPDATE'),
            has_column_privilege('ramosolo_app_runtime', 'ramosolo.security_emails', 'state', 'UPDATE'),
            has_column_privilege('ramosolo_app_runtime', 'ramosolo.security_emails', 'recipient', 'UPDATE'),
            has_schema_privilege('ramosolo_app_runtime', 'ramosolo', 'CREATE')""").fetchone() == (
                True, True, False, False, False, False, True, False, False)

    app = create_app({'TESTING': True, 'SECRET_KEY': 'synthetic-reconciliation-app',
        'SQLALCHEMY_DATABASE_URI': isolated_database.replace('postgresql://','postgresql+psycopg://',1),
        'SQLALCHEMY_ENGINE_OPTIONS': {}, 'DB_SCHEMA': 'ramosolo', 'WTF_CSRF_ENABLED': False,
        'AUTH_REQUIRE_STAFF_MFA': False})
    synthetic_password = 'Synthetic-only reconciliation login 3!'
    with app.app_context():
        doctor = db.session.get(User, 1)
        doctor.set_password(synthetic_password)
        for user in db.session.scalars(select(User).where(User.id != doctor.id)):
            db.session.add(AccountVerification(user_id=user.id, verified_email=user.email, verified_at=1))
        admin = User(name='Synthetic fixture admin', email='fixture-admin@example.test',
            password_hash='disabled-synthetic-login', enabled=True, session_version=1)
        second_portal_user = User(name='Synthetic fixture patient B', email='fixture-patient-b@example.test',
            password_hash='disabled-synthetic-login', enabled=True, session_version=1)
        db.session.add_all([admin, second_portal_user])
        db.session.flush()
        db.session.add_all(AccountVerification(user_id=user.id, verified_email=user.email, verified_at=1)
                           for user in (admin, second_portal_user))
        db.session.add(Membership(user_id=admin.id, institution_id=1, role='admin', enabled=True))
        db.session.add(Membership(user_id=second_portal_user.id, institution_id=1, role='patient', enabled=True))
        db.session.flush()
        second_patient = Patient(institution_id=1, user_id=second_portal_user.id, doctor_id=1,
            name='Synthetic fixture patient D')
        db.session.add(second_patient)
        db.session.commit()
        second_patient_id = second_patient.id

        # Explicit synthetic in-app consent and an institution-approved policy
        # let the application create a real pending job; no external channel is enabled.
        timestamp = utcnow()
        policy_id = db.session.execute(text('''INSERT INTO ramosolo.reminder_policies
            (institution_id,enabled,version,max_attempts,retry_seconds,link_minutes,catchup_minutes,updated_by,updated_at)
            VALUES (1,true,1,3,60,1440,60,:admin,:now) RETURNING id'''),
            {'admin': admin.id, 'now': timestamp}).scalar_one()
        db.session.execute(text('INSERT INTO ramosolo.reminder_leads(policy_id,minutes) VALUES (:id,60)'), {'id': policy_id})
        db.session.execute(text('''INSERT INTO ramosolo.communication_preferences
            (institution_id,patient_id,in_app_enabled,in_app_consent_at,email_enabled,sms_enabled,version,
             guest_verified_digest,changed_by,changed_at)
            VALUES (1,1,true,:now,false,false,1,NULL,4,:now),
                   (1,:patient,true,:now,false,false,1,NULL,:user,:now)'''),
            {'now': timestamp, 'patient': second_patient.id, 'user': second_portal_user.id})
        db.session.commit()

        patient = db.session.get(Patient, 1)
        schedule_policy = AvailabilityPolicy(institution_id=1, doctor_id=1, daily_limit=2,
            enabled=True, holidays_confirmed=True, horizon_days=90, hold_minutes=10)
        db.session.add(schedule_policy)
        db.session.flush()
        db.session.add(AvailabilitySession(policy_id=schedule_policy.id, weekday=2,
            care_type='outpatient', opens_at=time(8), closes_at=time(17), duration_minutes=30,
            first_minutes=60, assessment_minutes=90, break_minutes=5))
        day = local_day(utcnow()) + timedelta(days=7)
        while day.weekday() != 2:
            day += timedelta(days=1)
        db.session.commit()

    from sqlalchemy import event
    with app.app_context():
        engine = db.engine

    def use_portal_role(connection):
        connection.exec_driver_sql('SET LOCAL ROLE ramosolo_app_runtime')

    event.listen(engine, 'begin', use_portal_role)
    representative = client_for((app, {}, {'representative': '4:1'}), 'representative')
    assert representative.get('/med/appointments').status_code == 200
    assert representative.get('/med/patients/2').status_code == 403
    assert representative.get('/med/patients/2/records/diagnoses').status_code == 403
    client = app.test_client()
    response = client.post('/auth/login', data={
        'email': 'fixture-doctor-a@example.test', 'password': synthetic_password})
    assert response.status_code == 302 and response.location.endswith('/auth/verification')
    assert client.get('/med/patients').status_code == 302
    from account_verification import verification_token
    with app.app_context():
        state = db.session.get(AccountVerification, 1)
        token = verification_token(state.verification_id, state.user_id, state.requested_email)
    assert client.post('/auth/verify', data={'token': token}).location.endswith('/auth/login')
    response = client.post('/auth/login', data={
        'email': 'fixture-doctor-a@example.test', 'password': synthetic_password})
    assert response.status_code == 302 and '/med' in response.headers['Location']
    assert client.get('/med').status_code == 200
    assert client.get('/med/appointments').status_code == 200
    assert client.get('/med/calendar').status_code == 200
    revoked_cookie = client.get_cookie(app.config['SESSION_COOKIE_NAME']).value
    assert client.post('/auth/logout').status_code == 302
    client.set_cookie(app.config['SESSION_COOKIE_NAME'], revoked_cookie)
    assert client.get('/med').status_code == 302
    assert client.post('/auth/login', data={'email': 'fixture-doctor-a@example.test',
        'password': synthetic_password}).location.endswith('/med')

    first_start = utc_on(day, time(8))
    first_local = local(first_start)
    case = (app, {'patient': 1, 'second': second_patient_id}, {'dr': '1:2'})
    results = simultaneous(lambda i: client_for(case, 'dr').post('/med/appointments', data={
        'patient_id': case[1]['patient' if i == 0 else 'second'],
        'starts_at': first_local, 'service': 'General consultation',
        'care_type': 'outpatient', 'visit_kind': 'followup'}).status_code)
    assert results == [302, 302]
    with app.app_context():
        booked = list(db.session.scalars(select(Appointment).where(Appointment.starts_at == first_start,
            Appointment.status == 'scheduled')))
        assert len(booked) == 1
        first_appointment_id = booked[0].id
        assert (booked[0].institution_id, booked[0].doctor_id,
            booked[0].visit_kind, booked[0].schedule_version) == (1, 1, 'routine', 1)
        assert booked[0].patient_id in (1, second_patient_id)
        pending = db.session.execute(text('''SELECT count(*) FROM ramosolo.notification_outbox
            WHERE appointment_id=:id AND state='pending' AND appointment_version=1'''),
            {'id': first_appointment_id}).scalar_one()
        assert pending == 1

    # A caller bypassing Flask still cannot mark a job sent without a published notice.
    with psycopg.connect(isolated_database) as connection:
        with pytest.raises(psycopg.errors.RaiseException, match='A sent state requires actual in-app publication'):
            connection.execute("UPDATE ramosolo.notification_outbox SET state='sent',sent_at=timezone('UTC',now()),attempt_count=1 WHERE appointment_id=%s AND appointment_version=1", (first_appointment_id,))
        connection.rollback()
        assert connection.execute("SELECT state FROM ramosolo.notification_outbox WHERE appointment_id=%s AND appointment_version=1", (first_appointment_id,)).fetchone()[0] == 'pending'

    # A second distinct slot reaches the configured daily cap; a third write is refused.
    second_start = utc_on(day, time(8, 35))
    assert client.post('/med/appointments', data={'patient_id': second_patient_id,
        'starts_at': local(second_start), 'service': 'General consultation',
        'care_type': 'outpatient', 'visit_kind': 'followup'}).status_code == 302
    third_start = utc_on(day, time(9, 10))
    assert client.post('/med/appointments', data={'patient_id': 1,
        'starts_at': local(third_start), 'service': 'General consultation',
        'care_type': 'outpatient', 'visit_kind': 'followup'}).status_code == 302
    with app.app_context():
        assert db.session.scalar(select(func.count(Appointment.id)).where(Appointment.starts_at.in_((first_start, second_start)))) == 2
        assert db.session.scalar(select(func.count(Appointment.id)).where(Appointment.starts_at == third_start)) == 0
    # Direct SQL also meets the live guard, proving it enforces the daily limit.
    with psycopg.connect(isolated_database) as connection:
        with pytest.raises(psycopg.errors.RaiseException, match='Daily appointment limit reached'):
            connection.execute('''INSERT INTO ramosolo.appointments
                (patient_id,doctor_id,starts_at,ends_at,occupied_until,status,service,institution_id,
                 care_type,visit_kind,schedule_version)
                VALUES (1,1,%s,%s,%s,'scheduled','General consultation',1,'outpatient','routine',1)''',
                (third_start, third_start + timedelta(minutes=30), third_start + timedelta(minutes=35)))
        connection.rollback()
        assert connection.execute("SELECT count(*) FROM ramosolo.appointments WHERE starts_at=%s", (third_start,)).fetchone()[0] == 0

    # Calendar proposal write and confirmed reschedule both persist history.
    proposed_start = utc_on(day, time(9, 10))
    proposal_response = client.post(f'/med/calendar/{db_identity(app, first_appointment_id)}/propose', data={
        'version': 1, 'starts_at': local(proposed_start), 'reason': 'Synthetic agreed proposal'})
    assert proposal_response.status_code == 302
    with app.app_context():
        assert db.session.scalar(select(func.count(AppointmentProposal.id)).where(
            AppointmentProposal.appointment_id == first_appointment_id,
            AppointmentProposal.state == 'pending')) == 1
        assert db.session.scalar(select(func.count(CalendarHistory.id)).where(
            CalendarHistory.appointment_id == first_appointment_id,
            CalendarHistory.action == 'proposal_created')) == 1

    moved_start = utc_on(day + timedelta(days=7), time(8))
    moved_response = client.post(f'/med/appointments/{first_appointment_id}/reschedule', data={
        'version': 1, 'confirmed': 'yes', 'reason': 'Synthetic confirmed reschedule',
        'starts_at': local(moved_start)})
    assert moved_response.status_code == 302
    with app.app_context():
        moved = db.session.get(Appointment, first_appointment_id)
        assert (moved.starts_at, moved.schedule_version, moved.visit_kind) == (moved_start, 2, 'routine')
        assert db.session.scalar(select(func.count(CalendarHistory.id)).where(
            CalendarHistory.appointment_id == first_appointment_id,
            CalendarHistory.action == 'staff_confirmed_change')) == 1
        old_job = db.session.execute(text('''SELECT state,invalidated_at,result_code FROM ramosolo.notification_outbox
            WHERE appointment_id=:id AND appointment_version=1'''), {'id': first_appointment_id}).one()
        assert old_job[0] == 'cancelled' and old_job[1] is not None and old_job[2] == 'appointment_changed'
        assert db.session.execute(text('''SELECT count(*) FROM ramosolo.notification_outbox
            WHERE appointment_id=:id AND appointment_version=2 AND state='pending' '''),
            {'id': first_appointment_id}).scalar_one() == 1

    assert client.get('/med/calendar').status_code == 200
    # Patient sees only their own appointments and cannot enter the staff calendar.
    patient_client = authenticated_app_client(app, '4:1', institution_id=1)
    patient_appointments = patient_client.get('/med/appointments')
    assert patient_appointments.status_code == 200
    assert b'Synthetic fixture patient B' not in patient_appointments.data
    assert patient_client.get('/med/calendar').status_code == 403
    # Another doctor in the same institution cannot read or book patient 1.
    peer_client = authenticated_app_client(app, '2:1', institution_id=1)
    peer_calendar = peer_client.get('/med/calendar')
    assert peer_calendar.status_code == 200 and b'Synthetic fixture patient A' not in peer_calendar.data
    assert peer_client.get('/med/patients/1').status_code == 404
    denied = peer_client.post('/med/appointments', data={'patient_id': 1,
        'starts_at': local(utc_on(day + timedelta(days=14), time(8))),
        'service': 'General consultation', 'care_type': 'outpatient', 'visit_kind': 'followup'})
    assert denied.status_code == 404
    # The same doctor identity selected in institution 2 sees only institution 2.
    other_institution = authenticated_app_client(app, '2:1', institution_id=2)
    other_calendar = other_institution.get('/med/calendar')
    assert other_calendar.status_code == 200 and b'Synthetic fixture patient C' in other_calendar.data
    assert b'Synthetic fixture patient A' not in other_calendar.data
    event.remove(engine, 'begin', use_portal_role)

    from security_email import FakeMailProvider, deliver_with_run, enqueue
    from appointment_email import queue
    from models import CommunicationDecision
    with app.app_context():
        db.session.remove()
        enqueue(db.session.get(User, 1), 'change', 'synthetic-runtime-mail', detail='Synthetic change')
        appointment = db.session.get(Appointment, first_appointment_id)
        patient = appointment.patient
        app.config['APPOINTMENT_EMAIL_ENABLED'] = True
        db.session.add(CommunicationDecision(institution_id=patient.institution_id, patient_id=patient.id,
            purpose='administrative_contact', channel='email', scope='practice', status='granted',
            destination=patient.user_id and db.session.get(User, patient.user_id).email,
            verified_at=utcnow(), timezone='Africa/Johannesburg', method='Synthetic',
            notice_version='test-1', recorded_by_id=1))
        db.session.flush()
        queue(appointment, 'appt_confirmed')
        db.session.commit()

        def use_worker_role(connection):
            connection.exec_driver_sql('SET LOCAL ROLE ramosolo_mail_worker')

        event.listen(engine, 'begin', use_worker_role)
        try:
            provider = FakeMailProvider()
            run = deliver_with_run(provider)
            assert run.state == 'completed' and 'synthetic-runtime-mail' in provider.messages
            assert any(message.subject == 'Appointment confirmed' for message in provider.messages.values())
            assert db.session.execute(text('SELECT id FROM patients WHERE id=1 FOR UPDATE')).scalar_one() == 1
            assert db.session.execute(text('SELECT id FROM appointments WHERE id=:id FOR UPDATE'),
                                      {'id': first_appointment_id}).scalar_one() == first_appointment_id
            for statement in ('SELECT password_hash FROM users', 'SELECT id FROM clinical_records',
                              'SELECT id FROM medical_invoices', 'UPDATE patients SET id=id WHERE id=1',
                              'UPDATE appointments SET id=id WHERE id=:id'):
                with pytest.raises(ProgrammingError) as denied:
                    db.session.execute(text(statement), {'id': first_appointment_id})
                assert getattr(denied.value.orig, 'sqlstate', None) == '42501'
                db.session.rollback()
        finally:
            db.session.remove()
            event.remove(engine, 'begin', use_worker_role)
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def test_scope_draft_rejects_mismatched_history_without_rewriting_rows(isolated_database):
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        connection.execute((ROOT / 'tests/fixtures/ramosolo_live_fixture.sql').read_text(encoding='utf-8'))
        connection.execute('SET ROLE postgres')
        for version in range(10, 17):
            connection.execute(migration(version))
        connection.execute('ALTER TABLE ramosolo.appointments DISABLE TRIGGER USER')
        row = connection.execute('''INSERT INTO ramosolo.appointments
            (patient_id, doctor_id, institution_id, starts_at, ends_at, occupied_until, status, service,
             care_type, visit_kind, schedule_version)
            VALUES (1, 1, 2, '2032-11-04 08:00', '2032-11-04 08:30', '2032-11-04 08:35',
                    'cancelled', 'Synthetic historical mismatch', 'outpatient', 'routine', 1)
            RETURNING id''').fetchone()[0]
        connection.execute('ALTER TABLE ramosolo.appointments ENABLE TRIGGER USER')
        before = existing_projection(connection)
        with pytest.raises(psycopg.errors.ForeignKeyViolation) as mismatch:
            connection.execute(migration(17))
        assert mismatch.value.diag.constraint_name == 'appointment_patient_institution_fkey'
        connection.execute('ROLLBACK')
        assert existing_projection(connection) == before
        assert connection.execute("SELECT to_regclass('ramosolo.email_delivery_runs')").fetchone() == (None,)
        assert connection.execute('SELECT institution_id FROM ramosolo.appointments WHERE id=%s',
                                  (row,)).fetchone() == (2,)


def db_identity(app, identity):
    with app.app_context():
        return db.session.get(Appointment, identity).id


def authenticated_app_client(app, user_id, institution_id):
    from test_medical import login_fixture
    client = app.test_client()
    with app.app_context():
        user = db.session.get(User, int(user_id.split(':')[0]))
        assert user.get_id() == user_id
        login_fixture(client, user, institution_id)
    return client


@pytest.fixture(scope='module')
def local_pg():
    if not (BIN/'initdb.exe').exists():
        pytest.skip(f'Local PostgreSQL binaries unavailable at {BIN}; no remote fallback allowed')
    directory=Path(tempfile.mkdtemp(prefix='ramosolo-independent-',dir='C:/Temp'))
    data_directory=directory/'data'
    print('Starting isolated synthetic PostgreSQL cluster: '+str(directory),flush=True)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
    flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
    def run(args):
        print('Synthetic PostgreSQL command: '+args[0]+' '+args[-1],flush=True)
        log=directory/'synthetic-command.log'
        with log.open('w',encoding='utf-8') as output:
            result=subprocess.run([str(BIN/args[0]),*args[1:]],stdout=output,stderr=subprocess.STDOUT,
                creationflags=flags,timeout=180 if args[0]=='initdb.exe' else 60)
        if result.returncode:
            pytest.fail('Isolated PostgreSQL command failed: '+log.read_text(encoding='utf-8',errors='replace'))
    # The cluster is disposable and this suite does not rehearse crash recovery.
    run(['initdb.exe','-D',str(data_directory),'-U','qa_owner','-A','trust','--no-locale','--encoding=UTF8','--no-sync'])
    run(['pg_ctl.exe','-D',str(data_directory),'-l',str(directory/'synthetic-server.log'),'-o',
         f'-h 127.0.0.1 -p {port} -c shared_buffers=16MB -c max_connections=24','-w','start'])
    dsn=f'postgresql://qa_owner@127.0.0.1:{port}/postgres'
    try:
        with psycopg.connect(dsn,autocommit=True) as connection:
            server_version, server_version_num = connection.execute(
                "SELECT current_setting('server_version'), current_setting('server_version_num')::integer"
            ).fetchone()
            print(f'Isolated synthetic PostgreSQL server: {server_version} (server_version_num={server_version_num})', flush=True)
            expected_major = os.environ.get('RAMOSOLO_POSTGRES_MAJOR')
            if expected_major and server_version_num // 10000 != int(expected_major):
                pytest.fail(f'Expected isolated PostgreSQL major {expected_major}; got {server_version}')
            connection.execute('CREATE ROLE anon NOLOGIN')
            connection.execute('CREATE ROLE authenticated NOLOGIN')
        yield dsn
    finally:
        run(['pg_ctl.exe','-D',str(data_directory),'-m','fast','-w','stop'])
        # Retain the synthetic cluster in C:/Temp; never recursively delete computed paths.


@pytest.fixture
def isolated_database(local_pg):
    name='qa_'+uuid.uuid4().hex
    with psycopg.connect(local_pg,autocommit=True) as connection:
        connection.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    dsn=local_pg.rsplit('/',1)[0]+'/'+name
    yield dsn
    # Entire database was created by this fixture, on the isolated loopback cluster.
    assert name.startswith('qa_') and '127.0.0.1:' in dsn
    with psycopg.connect(local_pg,autocommit=True) as connection:
        connection.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))


def migration(number):
    source = next((ROOT/'migrations').glob(f'{number:03}_*.sql')).read_bytes()
    return source.replace(b'\r\n', b'\n').decode('utf-8')


def test_release_rehearsal_restricted_logins_and_restore(isolated_database, tmp_path):
    import re
    from contextlib import ExitStack
    from cryptography.fernet import Fernet
    import pyotp
    from sqlalchemy.engine import make_url
    from werkzeug.security import generate_password_hash
    from models import BookingRequest
    from security_email import FakeMailProvider, deliver_with_run
    from test_intake import local_future
    from test_release_candidate import csrf

    review = ROOT / 'supabase' / 'review'
    unique = uuid.uuid4().hex
    web_role, worker_role = 'qa_web_' + unique, 'qa_worker_' + unique
    restored_name = 'qa_restore_' + unique
    owner_url = make_url(isolated_database)
    restored_url = owner_url.set(database=restored_name).render_as_string()
    password = 'Synthetic release rehearsal password 5!'
    accounts = {'dr': 'fixture-doctor-a', 'nurse': 'fixture-nurse',
                'dr_assist': 'fixture-assistant', 'admin': 'fixture-admin', 'patient': 'fixture-patient'}
    auth_key = Fernet.generate_key()

    def make_app(url):
        app = create_app({
            'TESTING': True, 'SECRET_KEY': 'synthetic-release-rehearsal', 'AUTH_MFA_KEY': auth_key,
            'SQLALCHEMY_DATABASE_URI': url.set(drivername='postgresql+psycopg').render_as_string(),
            'SQLALCHEMY_ENGINE_OPTIONS': {'pool_size': 1, 'max_overflow': 0},
            'DB_SCHEMA': 'ramosolo', 'AUTH_REQUIRE_STAFF_MFA': True, 'WTF_CSRF_ENABLED': True,
            'PATIENT_INTAKE_ENABLED': False, 'CLINICAL_INTEGRITY_ENABLED': False,
            'OWNED_FOLLOWUP_ENABLED': False, 'PUBLIC_INSTITUTION_ID': None, 'BOOKING_TERMS': {},
            'AUTH_SSO_ENABLED': False, 'MAIL_PROVIDER': 'fake', 'MAIL_LIVE_ENABLED': False,
            'APPOINTMENT_EMAIL_ENABLED': False, 'SMS_PROVIDER': 'disabled',
        })
        with app.app_context():
            cleanup.callback(db.engine.dispose)
        return app

    with ExitStack() as cleanup, psycopg.connect(isolated_database, autocommit=True) as owner:
        fixture = (ROOT/'tests/fixtures/ramosolo_live_fixture.sql').read_text(encoding='utf-8')
        marker = 'CREATE TRIGGER attendance_event_guard'
        # The reconstruction seeds historical rows before adding operational triggers.
        owner.execute(fixture.replace(marker, 'UPDATE ramosolo.appointments SET was_confirmed=true WHERE id=1;\n'
                                      + marker, 1))
        owner.execute("""INSERT INTO ramosolo.medical_invoices
            (institution_id, doctor_id, appointment_id, total, currency, state, created_by, created_at)
            VALUES (1, 1, 1, 100.00, 'ZAR', 'issued', 1, timestamp '2026-11-17 08:00')""")
        tables, baseline = existing_projection(owner)
        owner.execute((review/'reconciliation_constraints_preflight.sql').read_text(encoding='utf-8'))
        owner.execute('SET ROLE postgres')
        for number in range(10, 18):
            owner.execute(migration(number))
        owner.execute('RESET ROLE')
        # A prior test in this disposable cluster may have used the same grant roles.
        owner.execute('DROP ROLE IF EXISTS ramosolo_app_runtime, ramosolo_mail_worker')
        owner.execute((ROOT/'verification/runtime_roles.sql').read_text(encoding='utf-8'))
        for name in ('runtime_permissions_followup', 'patient_intake_draft', 'clinical_integrity_draft'):
            owner.execute((review/f'{name}.sql').read_text(encoding='utf-8'))
        assert existing_projection(owner, tables)[1] == baseline
        assert owner.execute("SELECT to_regclass('ramosolo.representative_authority_decisions') IS NULL").fetchone() == (True,)

        for login, grants in ((web_role, 'ramosolo_app_runtime'), (worker_role, 'ramosolo_mail_worker')):
            owner.execute(sql.SQL('CREATE ROLE {} LOGIN INHERIT NOBYPASSRLS').format(sql.Identifier(login)))
            owner.execute(sql.SQL('GRANT {} TO {}').format(sql.Identifier(grants), sql.Identifier(login)))

        owner_app = make_app(owner_url)
        with owner_app.app_context():
            encoded = generate_password_hash(password)
            for role in ('nurse', 'admin'):
                user = User(name='Synthetic fixture ' + role, email=accounts[role] + '@example.test',
                            password_hash=encoded, session_version=1)
                db.session.add(user)
                db.session.flush()
                db.session.add(Membership(user_id=user.id, role=role, institution_id=1))
                if role == 'nurse':
                    db.session.flush()
                    db.session.add(CareAssignment(patient_id=1, nurse_id=user.id))
            for user in db.session.scalars(select(User).where(User.email.in_(
                    [account + '@example.test' for account in accounts.values()]))):
                user.password_hash = encoded
                db.session.add(AccountVerification(user_id=user.id, verified_email=user.email, verified_at=1))
            db.session.commit()

        web_app = make_app(owner_url.set(username=web_role))
        with web_app.app_context():
            with db.engine.connect() as connection:
                physical = connection.connection.driver_connection
                assert connection.execute(text('SELECT current_user, current_schema()')).one() == (web_role, 'ramosolo')
                with pytest.raises(ProgrammingError) as blocked:
                    connection.execute(text('SELECT * FROM account_recoveries LIMIT 1'))
                assert blocked.value.orig.sqlstate == '42501'
                connection.rollback()
            with db.engine.connect() as connection:
                assert connection.connection.driver_connection is physical
                assert connection.scalar(text('SELECT current_schema()')) == 'ramosolo'

        guest = web_app.test_client()
        booking = dict(full_name='Synthetic rehearsal enquiry', email='rehearsal@example.test',
                       phone='0200000000', service_type='Individual therapy', preferred_at=local_future(),
                       consent='on')
        assert guest.post('/book', data=booking).status_code == 400
        assert guest.post('/book', data={**booking, 'csrf_token': csrf(guest.get('/book'))}).status_code == 302

        for role, account in accounts.items():
            client = web_app.test_client()
            response = client.post('/auth/login', data={
                'csrf_token': csrf(client.get('/auth/login')), 'email': account + '@example.test',
                'password': password,
            })
            assert response.status_code == 302
            if role != 'patient':
                assert response.location.endswith('/auth/mfa')
                assert client.get('/med').status_code == 302
                enrollment = client.get('/auth/mfa')
                secret = re.search(rb'<code>([A-Z2-7]+)</code>', enrollment.data)[1].decode()
                verified = client.post('/auth/mfa', data={'csrf_token': csrf(enrollment),
                                       'code': pyotp.TOTP(secret).now()})
                assert b'Save your recovery codes' in verified.data
            dashboard = client.get('/med')
            assert dashboard.status_code == 200
            assert b'dashboard-next-actions' not in dashboard.data
            assert b'Synthetic fixture patient C' not in dashboard.data
            assert client.get('/med/appointments').status_code == 200
            assert client.get('/med/patients/3').status_code == (403 if role == 'patient' else 404)
            if role == 'admin':
                assert booking['full_name'].encode() in client.get('/admin/requests').data
            if role == 'dr':
                notes = '/med/patients/1/records/clinical_notes'
                assert client.post(notes, data={'csrf_token': csrf(client.get(notes)),
                                   'content': 'Synthetic rehearsal note', 'clinician_confirmed': 'on'}).status_code == 302
            if role in ('dr_assist', 'nurse', 'admin', 'patient'):
                assert client.get('/med/patients/1/records/clinical_notes').status_code in (403, 404)

        with make_app(owner_url.set(username=worker_role)).app_context():
            assert db.session.execute(text('SELECT current_user')).scalar_one() == worker_role
            provider = FakeMailProvider()
            assert deliver_with_run(provider).state == 'completed'
            assert provider.messages
            for table in ('clinical_records', 'clinical_workflows', 'intake_cases', 'medical_invoices'):
                with pytest.raises(ProgrammingError) as denied:
                    db.session.execute(text(f'SELECT * FROM {table} LIMIT 1'))
                assert denied.value.orig.sqlstate == '42501'
                db.session.rollback()

        snapshot = tmp_path / 'synthetic-rehearsal.backup'
        assert owner_url.host == '127.0.0.1' and restored_name.startswith('qa_restore_')
        subprocess.run([str(BIN/'pg_dump.exe'), '--format=custom', '--file', str(snapshot),
                        '--dbname', isolated_database], check=True, capture_output=True, timeout=60)
        # Prove that recovery restores the backup checkpoint, not later application writes.
        assert guest.post('/book', data={**booking, 'full_name': 'Synthetic after backup',
                          'csrf_token': csrf(guest.get('/book'))}).status_code == 302
        owner.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(restored_name)))
        try:
            subprocess.run([str(BIN/'pg_restore.exe'), '--exit-on-error', '--dbname', restored_url,
                            str(snapshot)], check=True, capture_output=True, timeout=60)
            with psycopg.connect(restored_url) as restored_owner:
                assert restored_owner.execute('SELECT count(*) FROM ramosolo.medical_invoices').fetchone() == (1,)
            restored_app = make_app(owner_url.set(username=web_role, database=restored_name))
            with restored_app.app_context():
                assert db.session.execute(text('SELECT current_user')).scalar_one() == web_role
                assert db.session.scalar(select(BookingRequest.name)) == booking['full_name']
                assert db.session.scalar(select(ClinicalRecord.content)) == 'Synthetic rehearsal note'
                assert db.session.scalar(text("SELECT to_regclass('ramosolo.clinical_workflows') IS NOT NULL"))
                db.session.remove()
                db.engine.dispose()
        finally:
            owner.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(restored_name)))


def test_account_security_drafts_are_additive_and_private(isolated_database):
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        connection.execute('CREATE SCHEMA ramosolo')
        connection.execute('CREATE TABLE ramosolo.users (id integer PRIMARY KEY, sentinel text NOT NULL)')
        connection.execute('CREATE TABLE ramosolo.institutions (id integer PRIMARY KEY)')
        connection.execute("INSERT INTO ramosolo.users VALUES (1, 'synthetic existing account')")
        for number in range(11, 15):
            connection.execute(migration(number))
        assert connection.execute('SELECT id, sentinel FROM ramosolo.users').fetchall() == [
            (1, 'synthetic existing account')]
        rows = connection.execute(
            """SELECT c.relname, c.relrowsecurity, has_table_privilege('anon', c.oid, 'SELECT'),
                      has_table_privilege('authenticated', c.oid, 'SELECT')
                 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'ramosolo' AND c.relkind = 'r' AND c.relname NOT IN ('users','institutions')"""
        ).fetchall()
        assert {row[0] for row in rows} == AUTH_TABLES
        assert all(private and not anon and not authenticated for _, private, anon, authenticated in rows)
        for name in AUTH_TABLES:
            columns = {row[0] for row in connection.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'ramosolo' "
                "AND table_name = %s", (name,)).fetchall()}
            expected = set(db.metadata.tables[name].columns.keys())
            if name == 'security_emails':
                expected -= {'last_run_id', 'result_code'}
            assert columns == expected


def test_delivery_drafts_preserve_existing_jobs_and_keep_private_tables(isolated_database):
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        connection.execute('CREATE SCHEMA ramosolo')
        for table in ('users', 'institutions', 'appointments', 'patients', 'communication_decisions'):
            connection.execute(sql.SQL('CREATE TABLE ramosolo.{} (id integer PRIMARY KEY)').format(sql.Identifier(table)))
        connection.execute(migration(12))
        connection.execute('INSERT INTO ramosolo.users VALUES (1)')
        connection.execute("""INSERT INTO ramosolo.security_emails
            (dedupe_key,user_id,recipient,kind,created_at,next_attempt_at)
            VALUES ('legacy-synthetic',1,'synthetic@example.test','welcome',100,100)""")
        before = connection.execute('SELECT * FROM ramosolo.security_emails').fetchall()
        for number in (15, 16):
            connection.execute(migration(number))
        assert connection.execute('SELECT * FROM ramosolo.security_emails').fetchall() == before
        for table in DELIVERY_TABLES:
            full_name = 'ramosolo.' + table
            assert connection.execute("""SELECT relrowsecurity,
                has_table_privilege('anon', oid, 'SELECT'),
                has_table_privilege('authenticated', oid, 'SELECT')
                FROM pg_class WHERE oid = %s::regclass""", (full_name,)).fetchone() == (True, False, False)
            columns = connection.execute("""SELECT column_name, is_nullable
                FROM information_schema.columns WHERE table_schema='ramosolo' AND table_name=%s""", (table,))
            assert {name: nullable == 'YES' for name, nullable in columns} == {
                col.name: col.nullable for col in db.metadata.tables[table].columns}
        assert connection.execute("""SELECT is_nullable FROM information_schema.columns
            WHERE table_schema='ramosolo' AND table_name='security_emails' AND column_name='user_id'""").fetchone() == ('YES',)


def test_new_database_migrations_match_orm_and_preserve_synthetic_existing_rows(isolated_database):
    with psycopg.connect(isolated_database,autocommit=True) as c:
        c.execute(migration(1))
        c.execute("INSERT INTO lesonto.institutions(name,kind) VALUES ('Synthetic migration sentinel','medical')")
        for version in (2,3):c.execute(migration(version))
        # Legacy local foundation plus the additive coordination upgrade in its local schema.
        c.execute('INSERT INTO lesonto.schema_versions(version) VALUES (4),(5),(6),(7)')
        c.execute(migration(8).replace('ramosolo','lesonto'))
        c.execute(migration(9).replace('ramosolo','lesonto'))
        assert c.execute('SELECT name FROM lesonto.institutions').fetchone()[0]=='Synthetic migration sentinel'
        assert c.execute('SELECT version FROM lesonto.schema_versions ORDER BY version').fetchall()==[(n,) for n in range(1,10)]
    engine=create_engine(isolated_database.replace('postgresql://','postgresql+psycopg://'),
        connect_args={'options':'-csearch_path=lesonto,public'},hide_parameters=True)
    try:
        actual=inspect(engine)
        for table in db.metadata.sorted_tables:
            if table.name in POST_RECONCILIATION_TABLES:
                continue  # Tables introduced after the historical baseline.
            columns={c['name']:c for c in actual.get_columns(table.name)}
            assert set(columns)==set(table.columns.keys()),table.name
            for column in table.columns:
                assert columns[column.name]['nullable']==column.nullable,(table.name,column.name)
    finally:engine.dispose()


def test_current_schema_name_and_migration_ledger_are_incompatible_without_reconciliation(isolated_database):
    with psycopg.connect(isolated_database,autocommit=True) as c:
        # Structural replay of the observed live schema name/version ledger, with no live rows.
        c.execute(migration(1).replace('lesonto','ramosolo'))
        c.execute('INSERT INTO ramosolo.schema_versions(version) VALUES (2),(3),(4),(5),(6)')
        c.execute("INSERT INTO ramosolo.institutions(name,kind) VALUES ('Synthetic preserved row','medical')")
        with pytest.raises(psycopg.errors.UndefinedTable):c.execute(migration(2))
        c.execute('ROLLBACK')
        # Changing only search_path still collides with already-used version 2.
        adapted=migration(2).replace('SET LOCAL search_path TO lesonto, public','SET LOCAL search_path TO ramosolo, public')
        with pytest.raises(psycopg.errors.UniqueViolation):c.execute(adapted)
        c.execute('ROLLBACK')
        assert c.execute("SELECT to_regclass('ramosolo.care_plans')").fetchone()[0] is None
        assert c.execute('SELECT name FROM ramosolo.institutions').fetchone()[0]=='Synthetic preserved row'
        assert c.execute('SELECT count(*) FROM ramosolo.schema_versions').fetchone()[0]==6


@pytest.fixture
def pg_case(isolated_database):
    app=create_app({'TESTING':True,'SECRET_KEY':'synthetic-pg-review',
        'SQLALCHEMY_DATABASE_URI':isolated_database.replace('postgresql://','postgresql+psycopg://'),
        'SQLALCHEMY_ENGINE_OPTIONS':{},'WTF_CSRF_ENABLED':False,'AUTH_REQUIRE_STAFF_MFA':False})
    with app.app_context():
        db.create_all()
        a=Institution(name='Synthetic A',kind='medical');b=Institution(name='Synthetic B',kind='medical')
        db.session.add_all([a,b]);db.session.flush()
        users={}
        for role in ('dr','dr2','nurse','dr_assist','admin','patient','foreign'):
            user=User(name='Synthetic '+role,email=role+'@independent.test',
                password_hash='synthetic-disabled-password-login',enabled=True,session_version=1)
            db.session.add(user);db.session.flush();users[role]=user
            db.session.add(AccountVerification(user_id=user.id, verified_email=user.email, verified_at=1))
            db.session.add(Membership(user_id=user.id,institution_id=b.id if role=='foreign' else a.id,
                role='dr' if role in ('dr2','foreign') else role,
                supervising_doctor_id=users['dr'].id if role=='dr_assist' else None))
        p=Patient(institution_id=a.id,doctor_id=users['dr'].id,user_id=users['patient'].id,name='Synthetic assigned')
        peer=Patient(institution_id=a.id,doctor_id=users['dr2'].id,name='Synthetic peer')
        foreign=Patient(institution_id=b.id,doctor_id=users['foreign'].id,name='Synthetic foreign')
        same_dr=Patient(institution_id=a.id,doctor_id=users['dr'].id,name='Synthetic second assigned')
        db.session.add_all([p,peer,foreign,same_dr]);db.session.flush()
        db.session.add(CareAssignment(patient_id=p.id,nurse_id=users['nurse'].id))
        db.session.add(CarePlan(institution_id=a.id,patient_id=p.id,author_id=users['dr'].id,
            owner_id=users['dr'].id,goals='Synthetic goal',warning_signs='Synthetic signs',channels=['portal'],
            communication_consent=True,planned_appointments='Synthetic appointment',
            review_at=utcnow()+timedelta(days=10),response_steps='Synthetic agreed steps',urgent_help='Synthetic instructions',
            monitoring_hours='Synthetic review hours',rules={k:60 for k in KINDS},
            clinical_definitions='Synthetic practice definition',agreed_at=utcnow()))
        db.session.add(ClinicalRecord(institution_id=a.id,patient_id=p.id,author_id=users['dr'].id,
            kind='diagnoses',content='SYNTHETIC PG CLINICAL MARKER'))
        db.session.commit()
        ids={'patient':p.id,'peer':peer.id,'foreign':foreign.id,'same_dr':same_dr.id}
        logins={role:user.get_id() for role,user in users.items()}
        db.session.remove()
    yield app,ids,logins
    with app.app_context():db.session.remove();db.engine.dispose()


def client_for(case,role):
    return authenticated_app_client(case[0], case[2][role], None)


def test_intake_concurrent_guest_and_patient_retries(pg_case):
    from test_intake import enquiry_data, key
    from models import BookingRequest, IntakeCase

    app = pg_case[0]
    with app.app_context():
        patient = db.session.get(Patient, pg_case[1]['patient'])
        app.config.update(PATIENT_INTAKE_ENABLED=True, PUBLIC_INSTITUTION_ID=patient.institution_id)
    guests = [app.test_client() for _ in range(2)]
    fields = enquiry_data(guests[0])
    assert simultaneous(lambda i: guests[i].post('/book', data=fields).status_code) == [302, 302]
    staff = [client_for(pg_case, 'dr') for _ in range(2)]
    person = {'name': 'Synthetic concurrent intake patient', 'submission_key': key(staff[0].get('/med/patients'))}
    assert simultaneous(lambda i: staff[i].post('/med/patients', data=person).status_code) == [302, 302]
    with app.app_context():
        assert db.session.scalar(select(func.count(BookingRequest.id))) == 1
        assert db.session.scalar(select(func.count(IntakeCase.request_id))) == 1
        assert db.session.scalar(select(func.count(Patient.id)).where(Patient.name == person['name'])) == 1


def test_clinical_draft_migration_and_concurrent_sign(pg_case, isolated_database):
    from test_clinical_integrity import encounter_time
    from models import ClinicalWorkflow

    app, identities, _ = pg_case
    app.config['CLINICAL_INTEGRITY_ENABLED'] = True
    patient_id = identities['patient']
    with app.app_context():
        patient = db.session.get(Patient, patient_id)
        old = ClinicalRecord(institution_id=patient.institution_id, patient_id=patient_id,
            author_id=patient.doctor_id, kind='clinical_notes', content='Synthetic retained record')
        db.session.add(old)
        db.session.flush()
        old_id = old.id
        db.session.commit()
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        # ORM fixture created the empty target. Replay the actual reviewed candidate from its prerequisite shape.
        if connection.execute("SELECT to_regnamespace('ramosolo')").fetchone() == (None,):
            connection.execute('ALTER SCHEMA public RENAME TO ramosolo')
        assert connection.execute('SELECT count(*) FROM ramosolo.clinical_workflows').fetchone() == (0,)
        connection.execute('DROP TABLE ramosolo.clinical_workflows')
        draft = (ROOT/'supabase/review/clinical_integrity_draft.sql').read_text(encoding='utf-8')
        connection.execute(draft)
        assert connection.execute('SELECT content FROM ramosolo.clinical_records WHERE id = %s',
                                  (old_id,)).fetchone() == ('Synthetic retained record',)
        with pytest.raises(psycopg.errors.RaiseException, match='prerequisite or empty-target'):
            connection.execute(draft)
        connection.rollback()
    base = f'/med/patients/{patient_id}/records/clinical_notes'
    staff = [client_for(pg_case, 'dr') for _ in range(2)]
    fields = {'encounter_at': encounter_time(), 'content': 'Synthetic signed record'}
    assert staff[0].post(base, data=fields).status_code == 303
    with app.app_context():
        workflow_id = db.session.scalar(select(ClinicalWorkflow.id))
    statuses = simultaneous(lambda i: staff[i].post(f'{base}/drafts/{workflow_id}', data={**fields,
        'version': 1, 'action': 'sign', 'clinician_confirmed': 'on'}).status_code)
    assert sorted(statuses) == [303, 409]
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        final_id = connection.execute('SELECT record_id FROM ramosolo.clinical_workflows').fetchone()[0]
        assert connection.execute("SELECT count(*) FROM ramosolo.clinical_records WHERE kind = 'clinical_notes'").fetchone() == (2,)
        with pytest.raises(psycopg.errors.RaiseException, match='immutable'):
            connection.execute('UPDATE ramosolo.clinical_records SET content = %s WHERE id = %s',
                               ('Synthetic forbidden edit', final_id))


def test_simultaneous_phone_checks_claim_once_in_postgres(pg_case):
    from datetime import datetime, timezone
    from cryptography.fernet import Fernet
    import phone_verification
    from models import PhoneChallenge, PortalSession, VerifiedPhone
    from portal_sessions import digest
    from sms_delivery import FakeSMSProvider
    from test_account_security import copy_cookie
    from test_delivery import FIRST, PHONE_PATH

    app, _, identities = pg_case
    user_id = int(identities['dr'].split(':')[0])
    key = Fernet.generate_key()
    app.config.update(SMS_PROVIDER='fake', SMS_POLICY_APPROVED=True, SMS_ELIGIBLE_ROLES='dr',
        SMS_ALLOWED_REGIONS='US', SMS_DAILY_MAX=10, SMS_KEY=key,
        SMS_LIMIT_KEY='synthetic-pg-only-limit-secret-configuration')
    provider = FakeSMSProvider()
    app.extensions['portal_fake_sms'] = provider
    client = client_for(pg_case, 'dr')
    other = copy_cookie(app, client)
    with client.session_transaction() as signed:
        token_hash = digest(signed['portal_token'])
    now = int(datetime.now(timezone.utc).timestamp())
    reference = provider.send(FIRST)
    row_id = 'synthetic-postgres-otp-claim'
    with app.app_context():
        portal = db.session.get(PortalSession, token_hash)
        institution_id = db.session.scalar(select(Membership.institution_id).where(Membership.user_id == user_id))
        db.session.add(PhoneChallenge(user_id=user_id, challenge_id=row_id, institution_id=institution_id,
            purpose=phone_verification.PURPOSE, session_hash=portal.token_hash,
            encrypted_number=Fernet(key).encrypt(FIRST.encode()), destination_key='synthetic',
            reference=reference, provider='fake', state='pending', expires_at=now+300,
            resend_after=now+60, sends=1, attempts=0))
        db.session.commit()
    entered, finish = threading.Event(), threading.Event()
    calls = []
    original = provider.check

    def pause_check(*args):
        calls.append(1)
        entered.set()
        assert finish.wait(5)
        return original(*args)

    provider.check = pause_check
    payload = {'action': 'check', 'challenge_id': row_id, 'code': provider.challenges[FIRST][1]}
    with ThreadPoolExecutor(max_workers=2) as threads:
        attempt = threads.submit(client.post, PHONE_PATH, data=payload)
        assert entered.wait(5)
        try:
            denied = threads.submit(other.post, PHONE_PATH, data=payload).result(timeout=5)
        finally:
            finish.set()
        assert attempt.result(timeout=5).location.endswith('/auth/login')
    assert denied.location.endswith(PHONE_PATH) and calls == [1]
    with app.app_context():
        assert db.session.get(VerifiedPhone, user_id)


def simultaneous(call):
    barrier=threading.Barrier(2)
    def runner(index):
        barrier.wait(timeout=10)
        return call(index)
    with ThreadPoolExecutor(max_workers=2) as executor:
        return list(executor.map(runner,range(2)))


def test_simultaneous_check_ins_deduplicate_and_preserve_both_reports(pg_case):
    app,ids,_=pg_case
    results=simultaneous(lambda i:client_for(pg_case,'patient').post('/med/check-in',data=dict(
        patient_id=ids['patient'],kind='check_in',reason=f'Synthetic report {i}',monitoring_understood='on')).status_code)
    assert results==[302,302]
    with app.app_context():
        rows=list(db.session.scalars(select(ContinuityEvent)))
        assert len(rows)==1 and rows[0].category=='patient_reported'
        history=list(db.session.scalars(select(ContinuityHistory).where(ContinuityHistory.action=='submission')))
        assert len(history)==1 and history[0].detail!=rows[0].reason
        assert db.session.scalar(select(func.count(ClinicalRecord.id)))==1


def test_simultaneous_same_doctor_bookings_do_not_double_book(pg_case):
    from datetime import timezone
    app,ids,_=pg_case
    from test_calendar import approved,utc_on,time
    with app.app_context():
        _,day=approved(db.session.get(Patient,ids['patient']))
        when=utc_on(day,time(8))
    local=when.replace(tzinfo=timezone.utc).astimezone(TZ).isoformat(timespec='minutes')
    responses=simultaneous(lambda i:client_for(pg_case,'dr').post('/med/appointments',data=dict(
        patient_id=ids['patient' if i==0 else 'same_dr'],starts_at=local,service='General consultation')).status_code)
    assert responses==[302,302]
    with app.app_context():assert db.session.scalar(select(func.count(Appointment.id)))==1


def test_simultaneous_proposal_acceptance_is_idempotent_and_preserves_invoice(pg_case):
    from test_calendar import approved,utc_on,time,local
    from models import AppointmentProposal,CalendarHistory
    from sqlalchemy import text
    app,ids,_=pg_case
    with app.app_context():
        p=db.session.get(Patient,ids['patient']);_,day=approved(p)
        a=Appointment(patient_id=p.id,doctor_id=p.doctor_id,starts_at=utc_on(day,time(8)),
            ends_at=utc_on(day,time(8,30)),service='General consultation',status='scheduled',care_type='outpatient',visit_kind='followup')
        db.session.add(a);db.session.commit();identity=a.id
        db.session.execute(text('CREATE TABLE synthetic_invoice_links (id int PRIMARY KEY, appointment_id int REFERENCES appointments(id), paid_cents int)'))
        db.session.execute(text('INSERT INTO synthetic_invoice_links VALUES (1,:a,12345)'),{'a':identity});db.session.commit()
    assert client_for(pg_case,'dr_assist').post(f'/med/calendar/{identity}/propose',data={
        'version':1,'starts_at':local(utc_on(day,time(9,10))),'reason':'Agreed synthetic change'}).status_code==302
    with app.app_context():
        key=db.session.scalar(select(AppointmentProposal.token_digest))
    results=simultaneous(lambda i:client_for(pg_case,'patient').post(f'/med/calendar/proposals/{key}/respond',data={'decision':'accepted'}).status_code)
    assert sorted(results)==[200,409]
    with app.app_context():
        assert db.session.get(Appointment,identity).schedule_version==2
        assert db.session.scalar(select(func.count(CalendarHistory.id)).where(CalendarHistory.action=='proposal_accepted'))==1
        assert db.session.execute(text('SELECT appointment_id,paid_cents FROM synthetic_invoice_links')).one()==(identity,12345)


def test_simultaneous_overlapping_changes_respect_daily_capacity(pg_case):
    from test_calendar import approved,utc_on,time,local
    app,ids,_=pg_case
    with app.app_context():
        p=db.session.get(Patient,ids['patient']);policy,day=approved(p);policy.daily_limit=1
        appointments=[]
        for patient_id,hour in [(ids['patient'],8),(ids['same_dr'],10)]:
            a=Appointment(patient_id=patient_id,doctor_id=p.doctor_id,starts_at=utc_on(day+timedelta(days=7),time(hour)),
                service='General consultation',status='scheduled',care_type='outpatient',visit_kind='followup')
            db.session.add(a);db.session.flush();appointments.append(a.id)
        db.session.commit()
    results=simultaneous(lambda i:client_for(pg_case,'dr_assist').post(f'/med/appointments/{appointments[i]}/reschedule',data={
        'version':1,'confirmed':'yes','reason':'Agreed synthetic change',
        'starts_at':local(utc_on(day,time(8 if i==0 else 9,0 if i==0 else 10)))}).status_code)
    assert results==[302,302]
    with app.app_context():
        assert sum(db.session.get(Appointment,a).schedule_version==2 for a in appointments)==1


def test_simultaneous_different_start_overlaps_are_rechecked(pg_case):
    from test_calendar import approved,utc_on,time,local
    app,ids,_=pg_case
    with app.app_context():
        p=db.session.get(Patient,ids['patient']);_,day=approved(p)
        identities=[]
        for index,patient_id in enumerate([ids['patient'],ids['same_dr']]):
            a=Appointment(patient_id=patient_id,doctor_id=p.doctor_id,starts_at=utc_on(day+timedelta(days=7),time(8+index*2)),
                service='General consultation',status='scheduled',care_type='outpatient',visit_kind='first' if index==0 else 'followup')
            db.session.add(a);db.session.flush();identities.append(a.id)
        db.session.commit()
    results=simultaneous(lambda i:client_for(pg_case,'dr_assist').post(f'/med/appointments/{identities[i]}/reschedule',data={
        'version':1,'confirmed':'yes','reason':'Agreed synthetic change',
        'starts_at':local(utc_on(day,time(8,0 if i==0 else 35)))}).status_code)
    assert results==[302,302]
    with app.app_context():
        assert sum(db.session.get(Appointment,a).schedule_version==2 for a in identities)==1


def test_simultaneous_acknowledgment_has_one_state_transition(pg_case):
    app,ids,_=pg_case
    client_for(pg_case,'dr').post('/med/continuity/events',data=dict(patient_id=ids['patient'],
        kind='relapse',reason='Synthetic clinician event',definition_confirmed='on'))
    with app.app_context():identity=db.session.scalar(select(ContinuityEvent.id))
    results=simultaneous(lambda i:client_for(pg_case,'dr').post(f'/med/continuity/{identity}',
        data=dict(action='acknowledge',detail='Synthetic acknowledgment')).status_code)
    assert sorted(results)==[302,400]
    with app.app_context():
        assert db.session.scalar(select(func.count(ContinuityHistory.id)).where(ContinuityHistory.action=='acknowledge'))==1


@pytest.mark.parametrize('role',('dr','dr2','nurse','dr_assist','admin','patient','foreign'))
def test_postgres_role_and_cross_institution_record_queries(pg_case,role):
    _,ids,_=pg_case;client=client_for(pg_case,role)
    response=client.get(f'/med/patients/{ids["patient"]}/records/diagnoses')
    assert response.status_code==(200 if role=='dr' else 403 if role in ('dr_assist','patient') else 404)
    if role!='dr':assert b'SYNTHETIC PG CLINICAL MARKER' not in response.data
    for identity in (ids['peer'],ids['foreign']):
        response=client.get(f'/med/patients/{identity}/records/diagnoses')
        assert b'SYNTHETIC PG CLINICAL MARKER' not in response.data
        own=(role=='dr2' and identity==ids['peer']) or (role=='foreign' and identity==ids['foreign'])
        assert response.status_code==(200 if own else 403 if role in ('dr_assist','patient') else 404)
    assert client.post('/med/exports',data={'resource':'diagnoses','patient_id':ids['patient']}).status_code==(
        200 if role=='dr' else 403 if role in ('nurse','dr_assist','patient') else 404)


def test_diagnosis_join_negative_control_for_synthetic_financial_totals(isolated_database):
    # SQL oracle only. The checkout has no financial reporting implementation to validate.
    with psycopg.connect(isolated_database,autocommit=True) as c:
        c.execute('CREATE TABLE qa_diagnosis(patient_id int); CREATE TABLE qa_payment(patient_id int, amount numeric)')
        c.execute('INSERT INTO qa_diagnosis VALUES(1),(1),(1); INSERT INTO qa_payment VALUES(1,100),(1,50)')
        naive=c.execute('SELECT sum(amount) FROM qa_payment JOIN qa_diagnosis USING(patient_id)').fetchone()[0]
        safe=c.execute('SELECT sum(amount) FROM qa_payment WHERE EXISTS (SELECT 1 FROM qa_diagnosis WHERE qa_diagnosis.patient_id=qa_payment.patient_id)').fetchone()[0]
        assert naive==450 and safe==150


def test_forward_ramosolo_007_008_preserve_financial_provenance_and_guard_outbox(isolated_database):
    """Metadata-compatible v6 replay with synthetic sentinels, never live records."""
    with psycopg.connect(isolated_database,autocommit=True) as c:
        c.execute(migration(1).replace('lesonto','ramosolo'))
        c.execute('SET search_path TO ramosolo,public')
        c.execute('INSERT INTO schema_versions(version) VALUES (2),(3),(4),(5),(6)')
        c.execute('ALTER TABLE appointments ADD COLUMN institution_id integer NOT NULL')
        c.execute("INSERT INTO institutions(name,kind) VALUES ('Synthetic practice','medical')")
        c.execute("INSERT INTO users(name,email,password_hash,enabled,session_version,failed_logins) VALUES ('Synthetic clinician','qa@example.test','disabled-login',true,1,0)")
        c.execute("INSERT INTO memberships(user_id,institution_id,role,enabled) VALUES(1,1,'dr',true)")
        c.execute("INSERT INTO patients(institution_id,doctor_id,name) VALUES(1,1,'Synthetic patient')")
        c.execute("INSERT INTO appointments(patient_id,doctor_id,starts_at,status,service,institution_id) VALUES(1,1,timezone('UTC',now()),'scheduled','Synthetic service',1)")
        c.execute('''CREATE TABLE medical_invoices(id int PRIMARY KEY,total numeric,currency text);
          CREATE TABLE medical_payment_entries(id int PRIMARY KEY,invoice_id int,amount numeric);
          CREATE TABLE demo_datasets(id int PRIMARY KEY,manifest json);
          CREATE TABLE communication_preferences(id int PRIMARY KEY,institution_id int,patient_id int,
            in_app_enabled boolean,in_app_consent_at timestamp,version int,changed_by int,changed_at timestamp);
          CREATE TABLE notification_outbox(id int PRIMARY KEY,institution_id int,appointment_id int,
            channel text,state text CHECK(state IN ('pending','sent','failed','cancelled')),
            sent_at timestamp,invalidated_at timestamp,result_code text);
          CREATE TABLE attendance_followups(id int PRIMARY KEY,institution_id int,appointment_id int,
            rule text,state text,revision int,checked_at timestamp)''')
        c.execute("INSERT INTO medical_invoices VALUES(1,100,'ZAR'); INSERT INTO medical_payment_entries VALUES(1,1,40); INSERT INTO demo_datasets VALUES(1,'{\"synthetic\":true}')")
        c.execute("INSERT INTO communication_preferences VALUES(1,1,1,true,timezone('UTC',now()),1,NULL,timezone('UTC',now()))")
        c.execute("INSERT INTO notification_outbox VALUES(1,1,1,'in_app','pending',NULL,NULL,''),(2,1,1,'in_app','sent',timezone('UTC',now()),NULL,'')")
        before={name:c.execute(f'SELECT to_jsonb(t) FROM {name} t').fetchall() for name in ('medical_invoices','medical_payment_entries','demo_datasets','appointments')}
        c.execute(migration(7));c.execute(migration(8));c.execute(migration(9))
        for name,rows in before.items():
            after=c.execute(f'SELECT to_jsonb(t) FROM {name} t').fetchall()
            assert len(rows)==len(after)
            for (old,),(new,) in zip(rows,after):assert all(new[k]==v for k,v in old.items())
        assert c.execute('SELECT max(version) FROM schema_versions').fetchone()[0]==9
        assert not c.execute("SELECT has_table_privilege('anon','ramosolo.referral_clinical_records','SELECT')").fetchone()[0]
        c.execute("""INSERT INTO communication_decisions(institution_id,patient_id,purpose,channel,scope,status,
            destination,timezone,method,notice_version,recorded_by_id,recorded_at)
            VALUES(1,1,'reminders','portal','practice','withdrawn','','Africa/Johannesburg','synthetic','synthetic-v1',1,timezone('UTC',now()))""")
        assert c.execute('SELECT state FROM notification_outbox ORDER BY id').fetchall()==[('cancelled',),('sent',)]
        assert not c.execute('SELECT in_app_enabled FROM communication_preferences').fetchone()[0]
        c.execute("UPDATE notification_outbox SET state='pending' WHERE id=1")
        assert c.execute('SELECT state FROM notification_outbox WHERE id=1').fetchone()[0]=='cancelled'
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute("UPDATE notification_outbox SET state='sent',sent_at=timezone('UTC',now()) WHERE id=1")
        assert c.execute('SELECT state FROM notification_outbox WHERE id=1').fetchone()[0]=='cancelled'


def test_simultaneous_referral_creation_and_state_update(pg_case):
    app,ids,logins=pg_case
    app.config['OWNED_FOLLOWUP_ENABLED'] = True
    from models import CoordinationHistory, Referral
    from datetime import timezone
    referred=(utcnow()-timedelta(days=1)).replace(tzinfo=timezone.utc).astimezone(TZ).isoformat(timespec='minutes')
    due=(utcnow()+timedelta(days=1)).replace(tzinfo=timezone.utc).astimezone(TZ).isoformat(timespec='minutes')
    data=dict(patient_id=ids['patient'],direction='incoming',other_party='Synthetic service',
        referred_at=referred,due_at=due,requested_action='Arrange contact',
        owner_id=int(logins['dr'].split(':')[0]),submission_key=uuid.uuid4().hex)
    assert simultaneous(lambda i:client_for(pg_case,'dr').post('/med/referrals',data=data).status_code)==[302,302]
    with app.app_context():
        assert db.session.scalar(select(func.count(Referral.id)))==1
        identity=db.session.scalar(select(Referral.id))
    replies=simultaneous(lambda i:client_for(pg_case,'dr').post(f'/med/referrals/{identity}',data=dict(
        version=1,action='transition',status='acknowledged',response_at=referred)).status_code)
    assert sorted(replies)==[302,409]
    with app.app_context():assert db.session.scalar(select(Referral.version))==2
    for version, action in ((2, 'acknowledge_work'), (3, 'escalate')):
        replies=simultaneous(lambda i:client_for(pg_case,'dr').post(f'/med/referrals/{identity}',
            data=dict(version=version,action=action)).status_code)
        assert sorted(replies)==[302,409]
        with app.app_context():
            assert db.session.scalar(select(func.count(CoordinationHistory.id)).where(
                CoordinationHistory.source_type=='referral',CoordinationHistory.source_id==identity,
                CoordinationHistory.action==action))==1


def test_simultaneous_review_signoff_preserves_one_signed_review_and_next_task(pg_case):
    app,ids,_=pg_case
    app.config['OWNED_FOLLOWUP_ENABLED'] = True
    from models import CareReview, CareReviewSignoff
    from coordination_services import ensure_review
    from flask import g
    from datetime import timezone
    with app.app_context():
        g.membership=db.session.scalar(select(Membership).where(Membership.role=='dr',Membership.user_id==1))
        # Service history uses the authenticated actor; initialize through the normal route instead.
        plan_id=db.session.scalar(select(CarePlan.id))
    assigned=client_for(pg_case,'dr').post(f'/med/care-plans/{plan_id}/review',data=dict(
        version=1,action='assign',owner_id=1,due_at=(utcnow()+timedelta(days=1)).replace(tzinfo=timezone.utc).astimezone(TZ).isoformat(timespec='minutes')))
    assert assigned.status_code==302
    with app.app_context():
        row=db.session.scalar(select(CareReview));identity=row.id;version=row.version
    data=dict(version=version,review_id=identity,action='complete',outcome='Synthetic signed review',
        reviewed_at=(utcnow()-timedelta(minutes=1)).replace(tzinfo=timezone.utc).astimezone(TZ).isoformat(timespec='minutes'),
        next_review_at=(utcnow()+timedelta(days=7)).replace(tzinfo=timezone.utc).astimezone(TZ).isoformat(timespec='minutes'))
    results=simultaneous(lambda i:client_for(pg_case,'dr').post(f'/med/care-plans/{plan_id}/review',data=data).status_code)
    assert sorted(results)==[302,409]
    with app.app_context():
        assert db.session.scalar(select(func.count(CareReviewSignoff.id)))==1
        assert db.session.scalar(select(func.count(CareReview.id)).where(CareReview.status=='pending'))==1


def test_simultaneous_discharge_recording_creates_one_episode_followup(pg_case):
    app,ids,_=pg_case
    from models import Admission, DischargeFollowup
    with app.app_context():
        row=Admission(patient_id=ids['patient'],facility='Synthetic facility',admitted_at=utcnow()-timedelta(days=1))
        db.session.add(row);db.session.commit();identity=row.id
    results=simultaneous(lambda i:client_for(pg_case,'dr').post(f'/med/admissions/{identity}/discharge').status_code)
    assert results==[302,302]
    with app.app_context():assert db.session.scalar(select(func.count(DischargeFollowup.id)))==1
