"""Only disposable loopback PostgreSQL. No real Auth, Storage or migration 022."""
from hashlib import sha256
import json
import os
import subprocess
import time

import psycopg
from psycopg import sql
import pytest

from test_independent_postgres import BIN, ROOT, local_pg

TEMPLATE = ROOT / 'docs/staging-reader-policies.psql'
DOWNLOAD = 'storage.object.get_authenticated'
INFO = 'object.get_authenticated_info'
BUCKET = 'storage.bucket.get'
READER = 'fa672a13-34cd-4bcf-916c-8cdea0c6d6b2'
SESSION = '00000000-0000-4000-8000-000000000011'
OTHER = '00000000-0000-4000-8000-000000000012'
ISSUER = 'https://bxymcfepyqoxenysayoo.supabase.co/auth/v1'


def original():
    read = f"storage.allow_only_operation('{DOWNLOAD}')"
    both = f"({read}\n      OR storage.allow_only_operation('{INFO}'))"
    text = TEMPLATE.read_text(encoding='utf-8')
    assert text.count(both) == 2
    return text.replace(both, read).encode()


def test_only_two_exact_operation_changes():
    assert sha256(original()).hexdigest() == 'd91e27cd90b1ec3a34d5feff6455f9f72effd00421164619027e8c0ec0f92535'


# Model the observed normalization of one optional storage. prefix.
FIXTURE = """
CREATE ROLE postgres NOLOGIN;
CREATE SCHEMA storage AUTHORIZATION postgres;
CREATE SCHEMA auth AUTHORIZATION postgres;
SET ROLE postgres;
CREATE TABLE storage.buckets(id text,name text,public boolean,file_size_limit bigint,allowed_mime_types text[]);
CREATE TABLE storage.objects(bucket_id text,name text,metadata jsonb);
CREATE TABLE auth.sessions(id uuid,user_id uuid,not_after timestamptz);
INSERT INTO storage.buckets VALUES ('ramosolo-scan-synthetic','ramosolo-scan-synthetic',false,2097152,ARRAY['application/pdf']);
INSERT INTO storage.objects VALUES ('ramosolo-scan-synthetic','quarantine/528e20e30856d0cf09f45359851a0ad5',
    '{"size":5012,"mimetype":"application/pdf"}');
ALTER TABLE storage.buckets ENABLE ROW LEVEL SECURITY;
ALTER TABLE storage.objects ENABLE ROW LEVEL SECURITY;
GRANT USAGE ON SCHEMA auth,storage TO authenticated,anon;
GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA storage TO authenticated,anon;
CREATE FUNCTION auth.jwt() RETURNS jsonb LANGUAGE sql STABLE AS $$ SELECT current_setting('qa.claims')::jsonb $$;
CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS $$ SELECT (auth.jwt()->>'sub')::uuid $$;
CREATE FUNCTION storage.operation() RETURNS text LANGUAGE sql STABLE AS $$ SELECT current_setting('storage.operation',true) $$;
CREATE FUNCTION storage.allow_only_operation(text) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT coalesce($1 <> '' AND regexp_replace(storage.operation(), '^storage[.]', '') =
                    regexp_replace($1, '^storage[.]', ''), false)
$$;
RESET ROLE;
"""


def test_storage_rls(local_pg, tmp_path):
    with psycopg.connect(local_pg, autocommit=True) as db:
        q = db.execute
        port = db.info.port
        assert local_pg == f'postgresql://qa_owner@127.0.0.1:{port}/postgres'
        assert q('SELECT host(inet_server_addr()),inet_server_port(),current_user').fetchone() == (
            '127.0.0.1', port, 'qa_owner')
        if os.getenv('RAMOSOLO_SCAN_REQUIRE_1712'):
            assert db.info.server_version == 170012
        q(FIXTURE)
        q('INSERT INTO auth.sessions VALUES (%s,%s,NULL)', (SESSION, READER))

        def apply(start, end, file=TEMPLATE, error=None):
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith('PG')}
            result = subprocess.run([
                BIN / 'psql.exe', '-X', '-w', '-q', '-h', '127.0.0.1', '-p', str(port),
                '-U', 'qa_owner', '-d', 'postgres', '-v', f'pilot_start={start}',
                '-v', f'pilot_until={end}', '-c', 'SET ROLE postgres', '-f', file,
            ], env=env, capture_output=True, timeout=30)
            if error:
                assert result.returncode and error in result.stderr
                assert not q('SELECT FROM pg_policy').fetchall()
            else:
                assert result.returncode == 0, result.stderr
                assert q('SELECT count(*),count(*) FILTER (WHERE polpermissive) FROM pg_policy').fetchone() == (10, 2)

        def see(op, expected=(0, 0), role='authenticated', **changes):
            claims = dict(sub=READER, session_id=SESSION, iss=ISSUER, aud='authenticated',
                          is_anonymous=False, exp=end)
            claims.update(changes)
            with db.transaction():
                q(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(role)))
                q("SELECT set_config('qa.claims',%s,true),set_config('storage.operation',%s,true)",
                  (json.dumps(claims), op))
                counts = q('SELECT (SELECT count(*) FROM storage.buckets),'
                           '(SELECT count(*) FROM storage.objects)').fetchone()
                assert counts == expected, (op, changes, counts)

        now = int(time.time())
        end = now + 900
        old = tmp_path / 'original.psql'
        old.write_bytes(original())
        apply(now, end, old)
        see(DOWNLOAD, (0, 1))
        see(INFO)
        for table, name in q("SELECT tablename,policyname FROM pg_policies WHERE schemaname='storage'").fetchall():
            q(sql.SQL('DROP POLICY {} ON storage.{}').format(sql.Identifier(name), sql.Identifier(table)))

        q("""CREATE FUNCTION qa_fail() RETURNS event_trigger LANGUAGE plpgsql AS $$ BEGIN
             IF (SELECT count(*) FROM pg_policy)=3 THEN RAISE EXCEPTION 'qa_rollback'; END IF; END $$;
             CREATE EVENT TRIGGER fail_third ON ddl_command_end WHEN TAG IN ('CREATE POLICY')
             EXECUTE FUNCTION qa_fail()""")
        apply(now, end, error=b'qa_rollback')
        q('DROP EVENT TRIGGER fail_third')
        apply(now, now + 901, error=b'no rows')
        start = int(time.time()) + 4
        end = start + 12
        apply(start, end)
        for op in (BUCKET, DOWNLOAD, INFO):
            see(op)
        time.sleep(max(0, start - time.time() + 0.1))

        def matrix():
            see(BUCKET, (1, 0))
            for op in (DOWNLOAD, INFO, 'storage.' + INFO):
                see(op, (0, 1))
            for op in (BUCKET, DOWNLOAD, INFO):
                see(op, session_id=OTHER)
                see(op, sub=OTHER)
                see(op, exp=end-1)
                see(op, role='anon')
                see(op, iss='https://other.invalid')
                see(op, aud='other')
                see(op, is_anonymous=True)
            for op in ('', 'bucket.list', 'object.list', 'object.list_v2', 'object.sign',
                       'object.sign_many', 'object.sign_upload_url', 'object.head_authenticated_info',
                       'object.get_public', 'object.get_signed', 'object.info_public', 'object.upload',
                       'object.copy', 'object.move', 'object.delete', 'render.image', 's3.object.get',
                       's3.object.list', 'object.get_authenticated_info_extra'):
                see('storage.' + op if op else '')

        matrix()
        q("""CREATE POLICY broad_b ON storage.buckets FOR ALL TO PUBLIC USING(true) WITH CHECK(true);
             CREATE POLICY broad_o ON storage.objects FOR ALL TO PUBLIC USING(true) WITH CHECK(true);
             INSERT INTO storage.objects SELECT bucket_id,name||'x',metadata FROM storage.objects""")
        matrix()
        for change in ("UPDATE storage.objects SET metadata=metadata || '{\"size\":5011}'",
                       "UPDATE storage.objects SET metadata=metadata || '{\"mimetype\":\"text/plain\"}'"):
            with db.transaction(force_rollback=True):
                q(change)
                see(INFO)
                see(DOWNLOAD)
        with db.transaction(force_rollback=True):
            q('UPDATE storage.buckets SET public=true')
            see(BUCKET)
        q("INSERT INTO storage.buckets(id) VALUES ('other'); INSERT INTO storage.objects(bucket_id) VALUES ('other')")
        for op in (DOWNLOAD, INFO):
            see(op, (0, 1))
            see(op, (1, 1), sub=OTHER)
        with db.transaction():
            q('SET LOCAL ROLE authenticated')
            q("SELECT set_config('qa.claims',%s,true)", (json.dumps(dict(sub=READER)),))
            for table in ('buckets', 'objects'):
                for statement in ('DELETE FROM storage.{}', 'UPDATE storage.{} SET name=name'):
                    assert q(sql.SQL(statement).format(sql.Identifier(table))).rowcount == 0
                with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
                    q(sql.SQL('INSERT INTO storage.{} DEFAULT VALUES').format(sql.Identifier(table)))
        assert time.time() < end
        time.sleep(max(0, end - time.time() + 0.1))
        for op in (BUCKET, DOWNLOAD, INFO):
            see(op)
