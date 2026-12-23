"""Locked staging service adapter; callers must provide the protected owner credential provider.

This module never obtains credentials from the environment, command line, Flask, or a
scanner. The provider callback is the only place that may return the Storage API key.
Database access uses the protected libpq service alias and a TLS-verified pinned host.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping
from urllib.parse import quote

import requests


PROJECT = 'bxymcfepyqoxenysayoo'
BASE_URL = f'https://{PROJECT}.supabase.co/storage/v1'
BUCKET = 'ramosolo-scan-synthetic'
OBJECT_KEY = 'quarantine/528e20e30856d0cf09f45359851a0ad5'
OBJECT_SHA = '528e20e30856d0cf09f45359851a0ad552dc8a6f88b92d477366135c2e87711e'
OBJECT_SIZE = 5012
DB_HOST = f'db.{PROJECT}.supabase.co'
DB_SERVICE = 'ramosolo_release'


class AdapterError(RuntimeError):
    """Safe, fixed-category adapter failure; never contains request headers or SQL values."""

    def __init__(self, code: str, *, stage: str | None = None, http_status: int | None = None,
                 sqlstate: str | None = None, query_category: str | None = None,
                 auth_state: str | None = None, content_type: str | None = None,
                 error_envelope: str | None = None):
        self.code = code
        self.stage = stage
        self.http_status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None
        self.sqlstate = sqlstate if isinstance(sqlstate, str) and re.fullmatch(r'[0-9A-Z]{5}', sqlstate) else None
        self.query_category = query_category if isinstance(query_category, str) and re.fullmatch(r'[a-z0-9_]{1,48}', query_category) else None
        self.auth_state = auth_state if auth_state in {'accepted', 'rejected'} else None
        self.content_type = content_type if content_type in {
            'application/json', 'application/problem+json', 'text/plain', 'other', 'missing'
        } else None
        self.error_envelope = error_envelope if error_envelope in {
            'current', 'legacy', 'invalid', 'oversized'
        } else None
        super().__init__(code)

    def diagnostic(self) -> dict[str, Any]:
        result: dict[str, Any] = {'code': self.code}
        if self.stage:
            result['stage'] = self.stage
        if self.http_status is not None:
            result['http_status'] = self.http_status
        if self.sqlstate:
            result['sqlstate'] = self.sqlstate
        if self.query_category:
            result['query_category'] = self.query_category
        if self.auth_state:
            result['auth_state'] = self.auth_state
        if self.content_type:
            result['content_type'] = self.content_type
        if self.error_envelope:
            result['error_envelope'] = self.error_envelope
        return result


def _safe_sqlstate(exc: BaseException) -> str | None:
    value = getattr(exc, 'sqlstate', None)
    if not isinstance(value, str) or not re.fullmatch(r'[0-9A-Z]{5}', value):
        return None
    return value


class UnknownOwnership(AdapterError):
    pass


class AmbiguousMutation(AdapterError):
    pass


class PostgresBoundary:
    """Small psycopg boundary using protected libpq credentials and bound parameters."""

    def __init__(self, connect: Callable[..., Any] | None = None):
        if connect is None:
            import psycopg

            connect = psycopg.connect
        self._connect = connect

    def fetch_one(self, sql: str, params: tuple[Any, ...], *,
                  query_category: str = 'pilot_metadata_read') -> Mapping[str, Any] | None:
        return self._run(sql, params, fetch=True, query_category=query_category)

    def execute_one(self, sql: str, params: tuple[Any, ...], *,
                    query_category: str = 'pilot_metadata_write') -> Mapping[str, Any] | None:
        return self._run(sql, params, fetch=True, query_category=query_category)

    def _run(self, sql: str, params: tuple[Any, ...], *, fetch: bool,
             query_category: str) -> Mapping[str, Any] | None:
        stage = 'database_connection'
        try:
            with self._connect(
                service=DB_SERVICE,
                host=DB_HOST,
                sslmode='verify-full',
                connect_timeout=5,
                options='-c lock_timeout=5000 -c statement_timeout=8000',
            ) as connection:
                stage = 'database_transaction'
                with connection.transaction():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                        cursor.execute("SET LOCAL statement_timeout = '8s'")
                        stage = 'database_query'
                        cursor.execute(sql, params)
                        if not fetch:
                            return None
                        row = cursor.fetchone()
                        if row is None:
                            return None
                        if isinstance(row, Mapping):
                            return row
                        names = [column.name for column in cursor.description]
                        return dict(zip(names, row, strict=True))
        except Exception as exc:
            code = 'database_connection_failed' if stage == 'database_connection' else 'database_query_failed'
            raise AdapterError(code, stage=stage, sqlstate=_safe_sqlstate(exc),
                               query_category=query_category) from None


class StagingServiceAdapter:
    """Implementation of the PowerShell workflow's explicit service operation contract.

    `credential_provider` is a no-argument callback from the protected owner workflow and
    returns the Storage API key in memory. `http_request` and `database` are injectable
    boundaries for tests. No operation is retried after an ambiguous mutation.
    """

    def __init__(
        self,
        *,
        credential_provider: Callable[[], str],
        binding: Mapping[str, Any],
        http_request: Callable[..., Any] | None = None,
        database: Any | None = None,
    ):
        if binding.get('project') != PROJECT or binding.get('synthetic') is not True:
            raise AdapterError('binding_wrong_target_or_not_synthetic', stage='binding_validation')
        for name in ('institution_id', 'patient_id', 'uploader_id'):
            if type(binding.get(name)) is not int or binding[name] <= 0:
                raise AdapterError('synthetic_binding_invalid', stage='binding_validation')
        for name in ('patient_institution_id', 'uploader_institution_id'):
            if type(binding.get(name)) is not int or binding[name] <= 0:
                raise AdapterError('synthetic_binding_invalid', stage='binding_validation')
        if binding.get('patient_institution_id') != binding['institution_id'] or binding.get('uploader_institution_id') != binding['institution_id']:
            raise AdapterError('synthetic_binding_cross_institution', stage='binding_validation')
        if not callable(credential_provider):
            raise AdapterError('protected_credential_provider_required')
        self._credential_provider = credential_provider
        self._binding = dict(binding)
        self._http = http_request or requests.request
        self._db = database or PostgresBoundary()
        self.storage_auth_state: str | None = None

    @classmethod
    def from_reviewed_binding(cls, *, binding_manifest: str | Path, artifact_manifest: str | Path,
                              credential_provider: Callable[[], str], http_request: Callable[..., Any] | None = None,
                              database: Any | None = None) -> 'StagingServiceAdapter':
        try:
            binding_path = Path(binding_manifest).resolve(strict=True)
            artifacts = json.loads(Path(artifact_manifest).read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            raise AdapterError('binding_manifest_unavailable_or_invalid', stage='binding_validation') from None
        if not isinstance(artifacts, Mapping):
            raise AdapterError('reviewed_artifact_manifest_invalid', stage='binding_validation')
        approved_hash = None
        for entry in artifacts.get('files', []):
            try:
                reviewed_path = Path(entry['path']).resolve(strict=True)
                expected = str(entry['sha256']).lower()
            except (KeyError, OSError, TypeError):
                continue
            if reviewed_path == binding_path:
                approved_hash = expected
                break
        if not approved_hash or hashlib.sha256(binding_path.read_bytes()).hexdigest() != approved_hash:
            raise AdapterError('synthetic_binding_not_reviewed_or_hash_mismatch', stage='binding_validation')
        try:
            binding = json.loads(binding_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise AdapterError('synthetic_binding_manifest_invalid', stage='binding_validation') from None
        if not isinstance(binding, Mapping) or binding.get('schema') != 1 or binding.get('synthetic') is not True:
            raise AdapterError('synthetic_binding_manifest_invalid', stage='binding_validation')
        return cls(credential_provider=credential_provider, binding=binding,
                   http_request=http_request, database=database)

    def __call__(self, operation: str, request: Mapping[str, Any]) -> Mapping[str, Any]:
        if request.get('project') != PROJECT:
            raise AdapterError('service_wrong_target')
        run_id = request.get('run_id')
        if not isinstance(run_id, str) or len(run_id) != 36:
            raise AdapterError('service_run_identity_invalid')
        if operation == 'InspectTarget':
            return self._inspect_target(run_id)
        if operation == 'CreateResource':
            return self._create_resource(request)
        if operation == 'InspectResource':
            return self._inspect_resource(request)
        if operation == 'DeleteObjectBytes':
            return self._delete_object_bytes(request)
        if operation == 'DeleteResource':
            return self._delete_resource(request)
        raise AdapterError('service_operation_not_supported')

    def _headers(self, *, json_body: bool = False) -> dict[str, str]:
        try:
            key = self._credential_provider()
        except Exception:
            raise AdapterError('protected_credential_unavailable') from None
        if not isinstance(key, str) or not key:
            raise AdapterError('protected_credential_unavailable')
        if not key.startswith('sb_secret_') or len(key) <= len('sb_secret_'):
            raise AdapterError('owner_storage_secret_key_required')
        # Modern Supabase publishable/secret API keys are not JWTs. Send the
        # service key only as the API key; Authorization is reserved for a
        # user access token (or legacy JWT service_role key).
        headers = {'apikey': key, 'Accept': 'application/json'}
        if json_body:
            headers['Content-Type'] = 'application/json'
        return headers

    def _http_call(self, method: str, path: str, *, json_body: Any = None, body: bytes | None = None,
                   content_type: str | None = None, extra_headers: Mapping[str, str] | None = None,
                   mutation: bool | None = None) -> Any:
        if mutation is None:
            mutation = method in {'POST', 'DELETE', 'PUT'}
        headers = self._headers(json_body=json_body is not None)
        if content_type:
            headers['Content-Type'] = content_type
        if extra_headers:
            headers.update(extra_headers)
        try:
            response = self._http(method, BASE_URL + path, headers=headers, json=json_body, data=body,
                                  timeout=(3.05, 8), allow_redirects=False, stream=True)
            if response.status_code in (200, 201, 204):
                self.storage_auth_state = 'accepted'
            elif response.status_code in (401, 403):
                self.storage_auth_state = 'rejected'
            if mutation and response.status_code >= 500:
                response.close()
                raise AmbiguousMutation('storage_mutation_outcome_unknown', stage='storage_mutation',
                                        http_status=response.status_code)
            return response
        except AmbiguousMutation:
            raise
        except Exception as exc:
            status = getattr(getattr(exc, 'response', None), 'status_code', None)
            if mutation:
                raise AmbiguousMutation('storage_mutation_outcome_unknown', stage='storage_mutation',
                                        http_status=status) from None
            raise AdapterError('storage_connection_failed', stage='storage_connection',
                               http_status=status) from None

    @staticmethod
    def _content_type(response: Any) -> str:
        try:
            raw = response.headers.get('Content-Type', '')
            media_type = raw.split(';', 1)[0].strip().lower()
        except Exception:
            return 'missing'
        if media_type in {'application/json', 'application/problem+json', 'text/plain'}:
            return media_type
        return 'other' if media_type else 'missing'

    @staticmethod
    def _bounded_body(response: Any, limit: int) -> bytes | None:
        """Read at most limit+1 bytes, including for streamed Requests responses."""
        raw = getattr(response, 'raw', None)
        try:
            if raw is not None and callable(getattr(raw, 'read', None)):
                content = raw.read(limit + 1, decode_content=True)
            else:
                content = response.content
            if not isinstance(content, (bytes, bytearray)):
                return None
            return bytes(content[:limit + 1])
        except Exception:
            return None
        finally:
            if raw is not None and callable(getattr(raw, 'read', None)):
                try:
                    response.close()
                except Exception:
                    pass

    @classmethod
    def _error_code(cls, response: Any) -> tuple[str | None, str]:
        """Recognise only documented current/legacy JSON envelopes in bounded memory."""
        content = cls._bounded_body(response, 4096)
        if content is None:
            return None, 'invalid'
        if len(content) > 4096:
            return None, 'oversized'
        try:
            if not content:
                return None, 'invalid'
            payload = json.loads(content)
            if not isinstance(payload, Mapping):
                return None, 'invalid'
            code = payload.get('code')
            message = payload.get('message')
            if not isinstance(code, str) or len(code) > 48 or not isinstance(message, str):
                return None, 'invalid'
            if 'httpStatusCode' in payload:
                legacy_status = payload.get('httpStatusCode')
                if type(legacy_status) is not int or legacy_status != response.status_code:
                    return None, 'invalid'
                return code, 'legacy'
            return code, 'current'
        except Exception:
            return None, 'invalid'

    @classmethod
    def _http_error(cls, response: Any) -> AdapterError:
        status = response.status_code
        code, envelope = cls._error_code(response)
        content_type = cls._content_type(response)
        if envelope in {'invalid', 'oversized'} and status not in (401, 403):
            return AdapterError('storage_error_response_invalid', stage='storage_response_validation',
                                http_status=status, content_type=content_type, error_envelope=envelope)
        # These are the documented Storage error codes. Require status/code pairs;
        # legacy generic `not_found` is deliberately ambiguous, never bucket absence.
        if status == 404 and code == 'NoSuchBucket':
            category = 'storage_bucket_missing'
        elif status == 401 or (status == 403 and code in {
            'InvalidSignature', 'SignatureDoesNotMatch', 'S3InvalidAccessKeyId'
        }):
            category = 'storage_credentials_rejected'
        elif status == 403:
            category = 'storage_access_denied'
        elif status == 404 and code in {'NoSuchKey', 'NoSuchUpload', 'TenantNotFound', 'not_found'}:
            category = 'storage_resource_not_found_or_forbidden'
        elif status == 400 and code in {
            'InvalidRequest', 'InvalidBucketName', 'InvalidKey', 'InvalidMimeType', 'InvalidUploadId',
            'MissingParameter', 'MissingContentLength', 'InvalidChecksum', 'S3MaximumCredentialsLimit',
            'invalid_input'
        }:
            category = 'storage_malformed_request'
        elif status == 400:
            category = 'storage_unknown_bad_request'
        else:
            category = 'storage_api_unexpected_status'
        auth_state = 'rejected' if status == 401 or category == 'storage_credentials_rejected' else None
        return AdapterError(category, stage='storage_http', http_status=status, auth_state=auth_state,
                            content_type=content_type, error_envelope=envelope)

    @classmethod
    def _json(cls, response: Any, expected: tuple[int, ...]) -> Any:
        if response.status_code not in expected:
            raise cls._http_error(response)
        try:
            content = cls._bounded_body(response, 1024 * 1024)
            if content is None or len(content) > 1024 * 1024:
                raise ValueError('response too large or unavailable')
            return json.loads(content) if content else {}
        except Exception:
            raise AdapterError('storage_api_invalid_response', stage='storage_response_validation',
                               http_status=response.status_code) from None

    def _get_bucket(self) -> Mapping[str, Any] | None:
        path = '/bucket/' + quote(BUCKET, safe='')
        response = self._http_call('GET', path)
        if response.status_code == 404:
            error = self._http_error(response)
            if error.code == 'storage_bucket_missing':
                self.storage_auth_state = 'accepted'
                return None
            raise error
        data = self._json(response, (200,))
        if not isinstance(data, Mapping):
            raise AdapterError('storage_bucket_response_invalid', stage='storage_response_validation',
                               http_status=response.status_code)
        return data

    def _object_info(self) -> Mapping[str, Any] | None:
        path = '/object/info/' + quote(BUCKET, safe='') + '/' + quote(OBJECT_KEY, safe='/')
        response = self._http_call('GET', path)
        if response.status_code == 404:
            return None
        data = self._json(response, (200,))
        if not isinstance(data, Mapping):
            raise AdapterError('storage_object_response_invalid', stage='storage_response_validation',
                               http_status=response.status_code)
        return data

    def _db_one(self, sql: str, params: tuple[Any, ...], *,
                query_category: str = 'pilot_metadata_read') -> Mapping[str, Any] | None:
        try:
            if isinstance(self._db, PostgresBoundary):
                return self._db.fetch_one(sql, params, query_category=query_category)
            return self._db.fetch_one(sql, params)
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError('database_query_failed', stage='database_query',
                               sqlstate=_safe_sqlstate(exc), query_category=query_category) from None

    def _db_insert(self, sql: str, params: tuple[Any, ...]) -> Mapping[str, Any] | None:
        try:
            return self._db.execute_one(sql, params)
        except Exception:
            return None

    def _inspect_target(self, run_id: str) -> Mapping[str, Any]:
        bucket = self._get_bucket()
        object_present = False
        if bucket is not None:
            listing = self._http_call('POST', '/object/list/' + quote(BUCKET, safe=''),
                                      json_body={'prefix': 'quarantine', 'limit': 2, 'offset': 0}, mutation=False)
            entries = self._json(listing, (200,))
            object_present = any(item.get('name') == OBJECT_KEY.split('/', 1)[1] for item in entries)
        series = run_id.replace('-', '')
        row = self._db_one(
            "SELECT current_database() AS database_name, current_user AS role_name, "
            "to_regclass('ramosolo.pilot_jobs') IS NOT NULL AS jobs_ready, "
            "to_regclass('ramosolo.pilot_workers') IS NOT NULL AS workers_ready, "
            "EXISTS (SELECT 1 FROM ramosolo.pilot_jobs WHERE state = 'leased') AS dispatch_active, "
            "EXISTS (SELECT 1 FROM ramosolo.patient_documents WHERE series = %s OR storage_key = %s) AS document_conflict",
            (series, OBJECT_KEY), query_category='inspect_target_state',
        )
        if not row or row.get('database_name') != 'postgres' or row.get('role_name') != 'postgres':
            raise AdapterError('database_target_or_owner_mismatch')
        if not row.get('jobs_ready') or not row.get('workers_ready'):
            raise AdapterError('pilot_schema_missing_migration_not_applied')
        conflicts = []
        if bucket is not None:
            conflicts.append('bucket')
        if object_present:
            conflicts.append('object')
        if row.get('document_conflict'):
            conflicts.append('document')
        return {'project': PROJECT, 'dispatch_active': bool(row.get('dispatch_active')), 'conflicts': conflicts}

    def _create_resource(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        kind = request.get('kind')
        run_id = request['run_id']
        state = request.get('expected_state')
        if not isinstance(state, Mapping):
            raise AdapterError('resource_expected_state_missing')
        if kind == 'bucket':
            try:
                response = self._http_call('POST', '/bucket/', json_body={
                    'id': BUCKET, 'name': BUCKET, 'public': False, 'file_size_limit': 2097152,
                    'allowed_mime_types': ['application/pdf'],
                })
            except AmbiguousMutation:
                # Buckets have no run ownership marker. Inspect only; never adopt or retry.
                self._get_bucket()
                raise UnknownOwnership('bucket_create_outcome_unknown') from None
            if response.status_code not in (200, 201):
                raise AdapterError('bucket_create_failed_or_ambiguous')
            bucket = self._get_bucket()
            if not self._bucket_matches(bucket):
                raise UnknownOwnership('bucket_created_state_unverified')
            created_state = dict(state)
            created_state['created_at'] = bucket.get('created_at')
            if not created_state['created_at']:
                raise UnknownOwnership('bucket_creation_identity_missing')
            return self._created(kind, BUCKET, run_id, created_state)
        if kind == 'object':
            return self._create_object(request)
        if kind == 'document':
            return self._create_document(request)
        if kind == 'job':
            return self._create_job(request)
        if kind == 'worker':
            return self._create_worker(request)
        raise AdapterError('resource_kind_not_allowed')

    @staticmethod
    def _created(kind: str, resource_id: str | int, run_id: str, state: Mapping[str, Any]) -> Mapping[str, Any]:
        return {'id': str(resource_id), 'kind': kind, 'project': PROJECT, 'run_id': run_id,
                'expected_state': dict(state)}

    @staticmethod
    def _bucket_matches(bucket: Mapping[str, Any] | None, created_at: str | None = None) -> bool:
        return bool(bucket and bucket.get('id') == BUCKET and bucket.get('name') == BUCKET
                    and bucket.get('public') is False and bucket.get('file_size_limit') == 2097152
                    and bucket.get('allowed_mime_types') == ['application/pdf']
                    and (created_at is None or bucket.get('created_at') == created_at))

    def _create_object(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        run_id = request['run_id']
        path = Path(request['backup_manifest']).parent / 'synthetic.pdf'
        try:
            data = path.read_bytes()
        except OSError:
            raise AdapterError('verified_backup_bytes_unavailable') from None
        if len(data) != OBJECT_SIZE or hashlib.sha256(data).hexdigest() != OBJECT_SHA:
            raise AdapterError('verified_backup_bytes_mismatch')
        user_metadata = {'run_id': run_id, 'sha256': OBJECT_SHA, 'size': OBJECT_SIZE}
        encoded_metadata = base64.b64encode(json.dumps(user_metadata, separators=(',', ':')).encode()).decode()
        path_part = quote(BUCKET, safe='') + '/' + quote(OBJECT_KEY, safe='/')
        try:
            response = self._http_call('POST', '/object/' + path_part, body=data,
                                       content_type='application/pdf',
                                       extra_headers={'x-upsert': 'false', 'x-metadata': encoded_metadata})
            if response.status_code not in (200, 201):
                raise AdapterError('object_create_failed_or_ambiguous')
        except AmbiguousMutation:
            info = self._object_info()
            if self._object_matches(info, run_id):
                return self._created('object', OBJECT_KEY, run_id, request['expected_state'])
            raise UnknownOwnership('object_create_outcome_unknown') from None
        except AdapterError:
            raise
        info = self._object_info()
        if not self._object_matches(info, run_id):
            raise UnknownOwnership('object_created_state_unverified')
        return self._created('object', OBJECT_KEY, run_id, request['expected_state'])

    @staticmethod
    def _object_matches(info: Mapping[str, Any] | None, run_id: str) -> bool:
        metadata = info.get('user_metadata') if info else None
        return bool(info and info.get('name') == OBJECT_KEY.split('/', 1)[1]
                    and info.get('bucket_id', BUCKET) == BUCKET
                    and info.get('mimetype', info.get('contentType')) == 'application/pdf'
                    and int(info.get('size', info.get('metadata', {}).get('size', -1))) == OBJECT_SIZE
                    and isinstance(metadata, Mapping) and metadata.get('run_id') == run_id
                    and metadata.get('sha256') == OBJECT_SHA and metadata.get('size') == OBJECT_SIZE)

    def _create_document(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        run_id, state = request['run_id'], request['expected_state']
        series = run_id.replace('-', '')
        sql = ("INSERT INTO ramosolo.patient_documents "
               "(institution_id,patient_id,uploader_id,category,title,document_date,series,version,storage_key,mime,byte_size,checksum,storage_status,scan_status,review_status,released,created_at) "
               "VALUES (%s,%s,%s,'medical_report','Ramosolo synthetic staging PDF',CURRENT_DATE,%s,1,%s,'application/pdf',%s,%s,'stored','pending','pending',false,statement_timestamp()) RETURNING id")
        params = (self._binding['institution_id'], self._binding['patient_id'], self._binding['uploader_id'],
                  series, OBJECT_KEY, OBJECT_SIZE, OBJECT_SHA)
        row = self._db_insert(sql, params)
        if not row or not row.get('id'):
            row = self._db_one(
                "SELECT id FROM ramosolo.patient_documents WHERE series=%s AND institution_id=%s AND patient_id=%s AND uploader_id=%s AND storage_key=%s AND checksum=%s AND byte_size=%s AND mime='application/pdf' AND scan_status='pending' AND review_status='pending' AND released=false",
                (series, self._binding['institution_id'], self._binding['patient_id'], self._binding['uploader_id'], OBJECT_KEY, OBJECT_SHA, OBJECT_SIZE),
            )
            if not row:
                raise UnknownOwnership('document_create_outcome_unknown')
        state = dict(state)
        state.update({'series': series, 'institution_id': self._binding['institution_id'],
                      'patient_id': self._binding['patient_id'], 'uploader_id': self._binding['uploader_id'],
                      'candidate': 'ce28d23b37c133110f65e27b1b456d52c0dbc2e5',
                      'storage_status': 'stored', 'scan_status': 'pending', 'review_status': 'pending', 'released': False})
        return self._created('document', row['id'], run_id, state)

    def _create_job(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        document_id = int(request['expected_state']['document_id'])
        sql = ("INSERT INTO ramosolo.pilot_jobs (document,worker,generation,lease,expires,ready,attempts,state,fetched,signatures) "
               "VALUES (%s,NULL,NULL,NULL,NULL,statement_timestamp(),0,'waiting',false,NULL) RETURNING document")
        row = self._db_insert(sql, (document_id,))
        if not row:
            row = self._db_one(
                "SELECT j.document FROM ramosolo.pilot_jobs AS j JOIN ramosolo.patient_documents AS d ON d.id=j.document WHERE j.document=%s AND d.series=%s AND j.state='waiting' AND j.attempts=0 AND j.fetched=false AND j.worker IS NULL",
                (document_id, request['run_id'].replace('-', '')),
            )
            if not row:
                raise UnknownOwnership('job_create_outcome_unknown')
        state = dict(request['expected_state'])
        state.update({'attempts': 0, 'fetched': False, 'worker': None})
        return self._created('job', row['document'], request['run_id'], state)

    def _create_worker(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        # digest=NULL creates a disabled row with no worker credential or usable bearer.
        sql = "INSERT INTO ramosolo.pilot_workers (institution,digest,generation) VALUES (%s,NULL,1) RETURNING id"
        try:
            row = self._db.execute_one(sql, (self._binding['institution_id'],))
        except Exception:
            row = None
        if not row:
            # Reconcile for evidence, but the schema has no run marker; never adopt a row.
            try:
                self._db.fetch_one(
                    "SELECT id FROM ramosolo.pilot_workers WHERE institution=%s AND digest IS NULL AND generation=1 ORDER BY id LIMIT 2",
                    (self._binding['institution_id'],),
                )
            except Exception:
                pass
            raise UnknownOwnership('worker_create_outcome_unknown')
        state = dict(request['expected_state'])
        state.update({'institution_id': self._binding['institution_id'], 'generation': 1})
        return self._created('worker', row['id'], request['run_id'], state)

    def _inspect_resource(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        kind, resource_id, run_id = request['kind'], request['id'], request['run_id']
        if kind == 'bucket':
            bucket = self._get_bucket()
            if bucket is None:
                return {'absent': True}
            expected = request.get('expected_state', {})
            if not self._bucket_matches(bucket, expected.get('created_at')):
                raise UnknownOwnership('bucket_state_or_ownership_mismatch')
            listed = self._json(self._http_call('POST', '/object/list/' + quote(BUCKET, safe=''),
                                      json_body={'prefix': '', 'limit': 2, 'offset': 0}), (200,))
            state = dict(expected)
            state['public'] = bucket.get('public')
            state['mime'] = 'application/pdf' if bucket.get('allowed_mime_types') == ['application/pdf'] else None
            state['max_bytes'] = bucket.get('file_size_limit')
            return self._resource_identity(kind, resource_id, run_id, request, expected_state=state,
                                           empty=(len(listed) == 0))
        if kind == 'object':
            info = self._object_info()
            if info is None:
                return {'absent': True}
            if not self._object_matches(info, run_id):
                raise UnknownOwnership('object_ownership_mismatch')
            return self._resource_identity(kind, resource_id, run_id, request)
        if kind == 'document':
            series = run_id.replace('-', '')
            row = self._db_one("SELECT id,series,institution_id,patient_id,uploader_id,storage_key,mime,byte_size,checksum,storage_status,scan_status,review_status,released FROM ramosolo.patient_documents WHERE id=%s AND series=%s",
                               (int(resource_id), series))
            if not row:
                return {'absent': True}
            state = {'status': row['review_status'], 'candidate': 'ce28d23b37c133110f65e27b1b456d52c0dbc2e5',
                     'object_key': row['storage_key'], 'sha256': row['checksum'], 'size': row['byte_size'], 'mime': row['mime'],
                     'series': row['series'], 'institution_id': row['institution_id'], 'patient_id': row['patient_id'],
                     'uploader_id': row['uploader_id'], 'storage_status': row['storage_status'], 'scan_status': row['scan_status'], 'released': row['released']}
            return self._resource_identity(kind, str(row['id']), run_id, request, expected_state=state)
        if kind == 'job':
            row = self._db_one("SELECT j.document,j.state,j.attempts,j.fetched,j.worker,d.series FROM ramosolo.pilot_jobs AS j JOIN ramosolo.patient_documents AS d ON d.id=j.document WHERE j.document=%s AND d.series=%s",
                               (int(resource_id), run_id.replace('-', '')))
            if not row:
                return {'absent': True}
            return self._resource_identity(kind, str(row['document']), run_id, request,
                expected_state={'status': row['state'], 'object_key': OBJECT_KEY, 'document_id': row['document'],
                                'attempts': row['attempts'], 'fetched': row['fetched'], 'worker': row['worker']})
        if kind == 'worker':
            row = self._db_one("SELECT id,institution,digest,generation FROM ramosolo.pilot_workers WHERE id=%s",
                               (int(resource_id),))
            if not row:
                return {'absent': True}
            state = {'enabled': row['digest'] is not None, 'dispatch': 'enabled' if row['digest'] is not None else 'disabled',
                     'institution_id': row['institution'], 'generation': row['generation']}
            return self._resource_identity(kind, str(row['id']), run_id, request, expected_state=state)
        raise AdapterError('resource_kind_not_allowed')

    @staticmethod
    def _resource_identity(kind: str, resource_id: str, run_id: str, request: Mapping[str, Any],
                           *, expected_state: Mapping[str, Any] | None = None, empty: bool | None = None) -> dict[str, Any]:
        result = {'project': PROJECT, 'kind': kind, 'id': str(resource_id), 'run_id': run_id,
                  'expected_state': dict(expected_state if expected_state is not None else request.get('expected_state', {}))}
        if empty is not None:
            result['empty'] = empty
        return result

    def _delete_object_bytes(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        run_id = request['run_id']
        if request.get('bucket') != BUCKET or request.get('key') != OBJECT_KEY or request.get('id') != OBJECT_KEY or request.get('api') != 'storage':
            raise AdapterError('object_delete_manifest_target_mismatch')
        info = self._object_info()
        if info is None:
            return {'deleted': True}
        if not self._object_matches(info, run_id):
            raise UnknownOwnership('object_delete_ownership_mismatch')
        try:
            response = self._http_call('DELETE', '/object/' + quote(BUCKET, safe=''),
                                       json_body={'prefixes': [OBJECT_KEY]})
        except AmbiguousMutation:
            after = self._object_info()
            if after is None:
                return {'deleted': True}
            if not self._object_matches(after, run_id):
                raise UnknownOwnership('object_delete_ownership_mismatch') from None
            raise UnknownOwnership('object_delete_outcome_unknown') from None
        self._json(response, (200, 204))
        return {'deleted': True, 'api': 'storage'}

    def _delete_resource(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        kind, resource_id, run_id = request['kind'], request['id'], request['run_id']
        if request.get('project') != PROJECT:
            raise AdapterError('service_wrong_target')
        if kind == 'bucket':
            if resource_id != BUCKET or request.get('empty_only') is not True:
                raise AdapterError('bucket_delete_requires_empty_only')
            bucket = self._get_bucket()
            if bucket is None:
                return {'deleted': True}
            expected = request.get('expected_state', {})
            if not self._bucket_matches(bucket, expected.get('created_at')):
                raise UnknownOwnership('bucket_delete_ownership_unverified')
            listed = self._json(self._http_call('POST', '/object/list/' + quote(BUCKET, safe=''),
                                      json_body={'prefix': '', 'limit': 2, 'offset': 0}), (200,))
            if listed:
                raise AdapterError('created_bucket_not_empty')
            # A matching bucket has no remote run marker. A successful manifest entry
            # identifies prior creation; this exact pinned ID is the only delete target.
            try:
                response = self._http_call('DELETE', '/bucket/' + quote(BUCKET, safe=''))
            except AmbiguousMutation:
                after = self._get_bucket()
                if after is None:
                    return {'deleted': True}
                raise UnknownOwnership('bucket_delete_outcome_unknown') from None
            self._json(response, (200, 204))
            return {'deleted': True}
        if kind == 'document':
            series = run_id.replace('-', '')
            sql = "DELETE FROM ramosolo.patient_documents WHERE id=%s AND series=%s AND storage_key=%s AND checksum=%s AND byte_size=%s AND review_status='pending' AND scan_status='pending' AND released=false RETURNING id"
            params = (int(resource_id), series, OBJECT_KEY, OBJECT_SHA, OBJECT_SIZE)
        elif kind == 'job':
            sql = "DELETE FROM ramosolo.pilot_jobs AS j WHERE j.document=%s AND j.state='waiting' AND j.attempts=0 AND j.fetched=false AND j.worker IS NULL AND EXISTS (SELECT 1 FROM ramosolo.patient_documents AS d WHERE d.id=j.document AND d.series=%s) RETURNING j.document"
            params = (int(resource_id), run_id.replace('-', ''))
        elif kind == 'worker':
            sql = "DELETE FROM ramosolo.pilot_workers WHERE id=%s AND institution=%s AND digest IS NULL AND generation=1 RETURNING id"
            params = (int(resource_id), self._binding['institution_id'])
        else:
            raise AdapterError('resource_kind_not_allowed')
        try:
            row = self._db.execute_one(sql, params)
        except Exception:
            reconciled = self._inspect_resource({'project': PROJECT, 'run_id': run_id, 'kind': kind, 'id': str(resource_id)})
            if reconciled.get('absent'):
                return {'deleted': True}
            raise UnknownOwnership('database_delete_outcome_unknown') from None
        if not row:
            raise UnknownOwnership('database_delete_identity_mismatch')
        return {'deleted': True}


def _stdio_main() -> int:
    """Private local bridge used by the still-locked PowerShell operator."""
    try:
        envelope = json.loads(input())
        key = envelope.pop('storage_key')
        if envelope.get('diagnostic_mode') == 'inspect_target' and envelope.get('operation') != 'InspectTarget':
            raise AdapterError('diagnostic_mode_operation_not_allowed', stage='diagnostic_guard')
        adapter = StagingServiceAdapter.from_reviewed_binding(
            binding_manifest=envelope['binding_manifest'], artifact_manifest=envelope['artifact_manifest'],
            credential_provider=lambda: key,
        )
        result = adapter(envelope['operation'], envelope['request'])
        print(json.dumps({'ok': True, 'result': result}, separators=(',', ':')))
        return 0
    except AdapterError as exc:
        adapter_state = locals().get('adapter')
        if exc.auth_state is None and isinstance(adapter_state, StagingServiceAdapter):
            exc.auth_state = adapter_state.storage_auth_state
        print(json.dumps({'ok': False, 'error': exc.diagnostic()}, separators=(',', ':')))
        return 1
    except Exception:
        print('{"ok":false,"error":{"code":"adapter_internal_error","stage":"adapter"}}')
        return 1


if __name__ == '__main__' and '--stdio' in __import__('sys').argv:
    raise SystemExit(_stdio_main())
