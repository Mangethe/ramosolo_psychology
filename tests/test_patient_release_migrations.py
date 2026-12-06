from pathlib import Path
import psycopg
from extensions import db
from test_independent_postgres import PATIENT_RELEASE_TABLES, isolated_database, local_pg, migration


ROOT = Path(__file__).resolve().parents[1]


def test_release_migrations_preserve_reconstructed_baseline(isolated_database):
    fixture = (ROOT / 'tests/fixtures/ramosolo_live_fixture.sql').read_text(encoding='utf-8')
    preflight = (ROOT / 'supabase/review/reconciliation_constraints_preflight.sql').read_text(encoding='utf-8')
    with psycopg.connect(isolated_database, autocommit=True) as connection:
        connection.execute(fixture)
        connection.execute(preflight)
        connection.execute('SET ROLE postgres')
        for number in range(10, 18):
            connection.execute(migration(number))
        connection.execute('RESET ROLE')
        connection.execute("""
            DO $role$ BEGIN
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ramosolo_app_runtime') THEN
                    CREATE ROLE ramosolo_app_runtime NOLOGIN NOBYPASSRLS;
                END IF;
            END $role$;
        """)
        connection.execute('GRANT USAGE ON SCHEMA ramosolo TO ramosolo_app_runtime, anon, authenticated')
        connection.execute("""
            INSERT INTO ramosolo.clinical_records (institution_id, patient_id, author_id, kind, content, created_at)
            VALUES (1, 1, 1, 'diagnoses', 'Synthetic legacy diagnosis', now())
        """)
        connection.execute("""
            INSERT INTO ramosolo.patient_permissions
                (institution_id, patient_id, membership_id, permission, approved_by_id, enabled, created_at)
            VALUES (1, 1, (SELECT min(id) FROM ramosolo.memberships WHERE institution_id=1), 'diagnoses', 1, true, now())
        """)
        originals = {table: connection.execute(f'SELECT * FROM ramosolo.{table} ORDER BY id').fetchall()
                     for table in ('patients', 'appointments', 'admissions', 'clinical_records',
                                   'external_practitioners', 'patient_permissions')}
        before_triggers = connection.execute("""
            SELECT tgname, pg_get_triggerdef(oid), tgenabled FROM pg_trigger
            WHERE tgrelid = 'ramosolo.appointments'::regclass AND NOT tgisinternal ORDER BY tgname
        """).fetchall()
        for number in range(18, 21):
            connection.execute(migration(number))
        for table, rows in originals.items():
            assert connection.execute(f'SELECT * FROM ramosolo.{table} ORDER BY id').fetchall() == rows
        assert connection.execute("""
            SELECT tgname, pg_get_triggerdef(oid), tgenabled FROM pg_trigger
            WHERE tgrelid = 'ramosolo.appointments'::regclass AND NOT tgisinternal ORDER BY tgname
        """).fetchall() == before_triggers
        for table in sorted(PATIENT_RELEASE_TABLES):
            assert connection.execute(f'SELECT count(*) FROM ramosolo.{table}').fetchone() == (0,)
            columns = connection.execute("""
                SELECT column_name, is_nullable FROM information_schema.columns
                WHERE table_schema = 'ramosolo' AND table_name = %s
            """, (table,)).fetchall()
            assert {name: nullable == 'YES' for name, nullable in columns} == {
                column.name: column.nullable for column in db.metadata.tables[table].columns}
            assert connection.execute("""
                SELECT relrowsecurity, has_table_privilege('anon', oid, 'SELECT'),
                       has_table_privilege('authenticated', oid, 'SELECT'),
                       has_table_privilege('ramosolo_app_runtime', oid, 'SELECT')
                FROM pg_class WHERE oid = to_regclass(%s)
            """, (f'ramosolo.{table}',)).fetchone() == (True, False, False, True)
        assert connection.execute("""
            SELECT has_table_privilege('ramosolo_app_runtime', 'ramosolo.medication_records', 'UPDATE'),
                   has_table_privilege('ramosolo_app_runtime', 'ramosolo.diagnosis_reviews', 'UPDATE')
        """).fetchone() == (False, False)
        connection.execute("UPDATE ramosolo.patient_permissions SET permission = 'identification' WHERE permission = 'diagnoses'")
