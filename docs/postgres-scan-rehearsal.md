# Durable synthetic PDF queue

Review draft 022 builds on local candidate c022bc4cb51cd47dd18e77ae88eb00afa4de01bf. The normal application still uses synchronous scanning. No hosted upload switch or service is enabled. The pilot requires an explicit test installation, synthetic checksum allowlist and memory object store. PostgreSQL must be an isolated loopback qa_ database. Workers have no database login.

## Data ownership and concurrency

The job primary key is a foreign key to one version in patient_documents. That table remains authoritative for institution, patient, immutable file metadata, scan outcome, review and release. A job stores scheduling and acknowledgement details only. A new version gets a new ID. No file bytes are stored in the queue. Worker credentials are random 256-bit opaque tokens. Only SHA-256 verifiers persist on the server. Rotation increments a generation and revocation clears the verifier. Use the migration owner in the disposable harness for provision and revocation. The web login cannot mint or modify credentials.

The authenticated worker row is locked for each operation. PostgreSQL serializes credential changes against that lock. Claims use FOR UPDATE OF pilot_jobs SKIP LOCKED and an index enforces one active lease per worker. Database UTC time determines expiry. Claim processing reaps at most 64 expired jobs in one transaction. Waiting jobs use the existing bounded retry policy. The first successful fetch consumes the right to read under that lease. If a response disappears, the worker must wait for recovery under a fresh lease. Exactly-once execution across different leases is not guaranteed.

Fetch and result lock the scoped patient, job and document and recheck the latest stored version after the patient lock. Upload finalisation reacquires the patient lock after the separate reservation commit. A valid result commits the job and scan outcome together. Duplicate acknowledgements match the lease, worker generation, document metadata, verdict and signature timestamp. A delayed or stale result cannot approve or release anything. Superseded jobs can remain ineligible in the queue. No retention or destructive cleanup policy has been introduced.

The worker sends its secret only in the Authorization header. Test processes pass it through local multiprocessing pipes. Assertion rewriting is disabled in credential-bearing test modules. Never use verbose request tracing, pytest local variable dumps or HTTP header logging. The worker holds its bearer and per-attempt Fernet key in memory outside its ciphertext spool. Neither is persisted for restart. A future service needs a protected secret store and a reviewed credential handoff. See [plaintext and crash paths](local-async-scanning.md).

## Reproduce the local checks

Use the environment and dedicated scratch directory in the [local guide](local-async-scanning.md). The PostgreSQL harness expects an existing Windows PostgreSQL 17.12 binary directory. It starts and stops a fresh disposable local cluster with synthetic data. It does not accept a hosted DSN. Keep the temporary trust-authenticated loopback cluster on an isolated machine. The fixture retains the stopped synthetic cluster under C:\Temp.

~~~powershell
$env:RAMOSOLO_POSTGRES_BIN=(Resolve-Path .pilot/pgsql/bin).Path
$env:RAMOSOLO_POSTGRES_MAJOR='17'
$env:RAMOSOLO_SCAN_REQUIRE_1712='1'
python -m pytest -q -s tests/test_scan_postgres.py
python -m pytest -q tests/test_pilot_queue.py tests/test_patient_overview_release.py
python -m pytest -q
python verification/check_release_secrets.py
git diff --cached --check
~~~

Require a reported server_version_num of 170012 and a passing PostgreSQL test. A skipped test provides no PostgreSQL evidence. The standard Ubuntu workflow does not supply this Windows fixture.

## Rehearsal and rollback

The test reconstructs the synthetic schema and runtime grants through 021, uploads a synthetic quarantined document and snapshots existing records, table and sequence ACLs, RLS flags and booking triggers. It injects a late failure before COMMIT, rolls back and verifies both queue tables are absent. It then applies 022 twice and reruns it again during an active lease. The test verifies existing rows and permissions, rejects an invalid appointment reassignment and exercises the restricted web login. Reapplication assumes a compatible existing schema. Do not use IF NOT EXISTS as a drift repair mechanism.

The 17.12 rehearsal passed competing claims, one fetch per lease, expired-lease recovery, revocation, institution isolation, document replacement, concurrent identical acknowledgements, conflicting replay denial and separate clinical approval and release. Each process race uses two fresh spawned processes. The application and worker processes exit between operations while PostgreSQL retains queue state. Object bytes are synthetic fixtures supplied separately. No PostgreSQL server crash, failover, live malware detection, or hosted round trip was tested.

After a committed migration, the application fallback is to leave the pilot unregistered and retain the tables. Resolve outstanding leases and review any pending documents before switching workflows. There is no destructive down migration. Review retention, audit, operator recovery, storage isolation and real scanner behaviour separately before any hosted proposal.
