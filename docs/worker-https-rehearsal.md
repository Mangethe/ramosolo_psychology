# Local worker transport and proposed staging rehearsal

## What exists

At afe167d138a04f0b39d91fe65beab40089458b9b the local-only Flask blueprint already implemented authenticated POST claim, fetch and result. The injected worker used Flask test clients. The Windows named pipe protects the local scanner boundary and does not provide network transport. No hosted worker API was enabled.

This branch adds a loopback HTTPS client and POST heartbeat on the same blueprint. The client accepts only localhost or 127.0.0.1, verifies trust and hostname, uses fixed paths and never follows redirects. It sends the worker bearer only in the Authorization header. All lease data travels in JSON bodies. Only a successful fetch returns bytes. There is no new cloud dependency.

| POST under /_pilot/scan/ | Contract |
| --- | --- |
| claim | Empty object. One active lease per authenticated worker. 200 returns the binding, 204 means no work. |
| fetch | Exact institution, document, version, checksum and lease. A successful fetch consumes the right to retrieve the bytes. Verify SHA-256 before scanning. |
| heartbeat | Same binding after fetch. Extend to five minutes from database time, capped at ten minutes from claim. While leased, ready holds the claim time. Retry repurposes ready as the next eligible time. An expired or completed lease cannot be revived. |
| result | Same binding plus verdict, signature timestamp and engine in ClamAV mode. Only an identical completed result can recover a lost clean acknowledgement. Clinical approval and release are separate actions. |

The worker renews once after the digest check, before the bounded local scan. It has no background thread. A lost fetch or heartbeat leaves recovery to expiry and a fresh claim. Result transport errors get one retry. Polling is limited to six cycles with backoff capped at 900 seconds. Socket timeouts apply per operation. Authentication denial stops polling. The server validates credential generation under a row lock and scopes the document to the worker institution and latest stored version.

## Reproduce locally

Use an isolated checkout outside sync folders, the test dependencies and the [disposable PostgreSQL setup](postgres-scan-rehearsal.md). Keep dotenv disabled. Run the network and scanner tests separately.

- Run `python -m pytest -q tests/test_scan_https.py` with PostgreSQL 17.12. A spawned HTTPS server serves only the four fixed paths. The test generates short-lived local trust material, removes the temporary certificate bundle after loading and does not change machine trust. Restart uses the same port and a newly supplied test trust anchor. Delays and a dropped acknowledgement are intentional. The verdict is synthetic.
- Run `./verification/run_synthetic_clamav.ps1` from ordinary PowerShell with the [verified 1.0.1 runtime](local-clamav-adapter.md). Supply -Python, -PostgresBin or -PdfDependencies only for trusted non-default local paths. Enter the existing scanner password privately. The operator process hosts the worker client. RamosoloScan receives the synthetic bytes over the restricted pipe and launches ClamAV. No database, Storage or web credentials go to that scanner. Each scan mode uses a separate loopback HTTPS process.
- Both tests set up synthetic documents and exercise clinical gates with Flask test clients. The network path covers worker operations only. Object storage is a synthetic in-memory copy. The server restart test passes the same fixture objects back to the new process. It does not demonstrate hosted object durability.
- The ordinary suite also exercises simulated clocks, denied heartbeats, retries and cleanup. A skipped Windows test does not attest to a real scan. Defender previously intercepted EICAR. Positive ClamAV detection remains unverified.

## One proposed staging change set — not executed

Use only the existing Render staging web service and its existing staging Supabase project, with outbound HTTPS polling from this Windows laptop. No additional service, public laptop listener, payment method or plan change. Stop if existing free capacity, backup space or isolation is insufficient. Keep DOCUMENT_UPLOADS_ENABLED=0 throughout.

1. **Baseline and backup.** Confirm the configured STAGING_SUPABASE_PROJECT_REF matches the existing staging database and differs from the practice reference. Record the previous deployed SHA, schema version, grants, private bucket policies and object inventory. Confirm migrations through 021, runtime role grants and the absence of conflicting pilot objects. Freeze synthetic writes. Make an encrypted staging database backup and separate private object backup with version, length, SHA-256 and review-state manifest. Rehearse restoration in isolation before proceeding.
2. **Queue.** Obtain approval for a staging revision of [draft 022](../migrations/022_scan_queue_draft.sql), currently marked local only. Run once as migration owner in a transaction with the draft lock timeout. Verify RLS, foreign keys, active-lease uniqueness and grants. Confirm the restricted web role can dispatch but cannot provision workers or change digests. Verify anonymous and browser roles cannot read either table. Stop and roll back on drift. Never run migrations at web startup.
3. **Private Storage.** In that same project reserve a private bucket named ramosolo-scan-synthetic and a unique run prefix. Limit to PDF and 2 MiB per file. Require a scoped server-side identity and reject public access, public listing, browser writes, overwrites and URL signing. If the available key exceeds this scope, halt for review. Bind DOCUMENT_STORAGE_PROJECT to the staging project origin and DOCUMENT_STORAGE_BUCKET to that bucket. Use an owner-operated seed step for one checksum-approved synthetic version, its pending metadata and queue row. Leave user upload routes blocked. Verify version and digest on every read.
4. **Separately reviewed app delta.** Current code rejects staging. A future staging-only registration must pin the project, synthetic institution, allowed hashes and run window, with a default-off kill switch. Serve only the four authenticated routes through the existing HTTPS origin. Apply request limits and suppress request bodies, authorization, SQL parameters and object keys in logs. Require an approved single-institution expiring worker credential provisioned separately, held only by the operator client. Keep its verifier server-side. The future laptop client must pin the exact staging hostname with normal trusted CA and hostname checks. Do not expose the local test server. No database or Storage access from the laptop worker.
5. **Acceptance.** From a second computer use separate synthetic reviewer, patient and unrelated institution sessions. Verify quarantine blocks access, a laptop disconnect recovers under a new lease, old credentials and duplicate submissions cannot change review state, and clean permits only scoped reviewer preview. Confirm patient download remains blocked pending explicit approval and release. Stop at pending review. Record counts and outcomes only.

### Recovery and cleanup

Disable dispatch, stop the laptop worker, revoke the pilot credential, invalidate leases and keep affected versions quarantined. Restore the previous web SHA and configuration. On migration failure roll back the transaction. After commit, use a reviewed owner reversal limited to newly introduced pilot objects after dependency checks, or restore the baseline into isolation and reconcile before cutover. Never overwrite unrelated staging work. Restore object versions and metadata together, verify every digest and access flag, and quarantine missing or mismatched objects. Do not restore active worker credentials.

After sign-off, remove only manifest-listed synthetic run objects, jobs, metadata and worker records in dependency order under the designated operator. Remove only pilot-specific grants and empty pilot-only bucket if approved. Reconcile against the baseline and test denial from the second computer. Retain encrypted backups and sanitised evidence for the approved window, then dispose of them under the agreed retention policy.
