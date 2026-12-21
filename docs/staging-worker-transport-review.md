# Staging worker transport review

This candidate contains a default-off worker API and an explicitly selected HTTPS client. It does not configure a hosted service, start a worker, grant access, mint a token, install a migration or enable browser uploads. The [loopback rehearsal](worker-https-rehearsal.md) remains independent. Its proposed staging registration is implemented here for review only.

## Approval boundary

Use only the existing staging web service at `ramosolo-staging-9snx.onrender.com` and staging project `bxymcfepyqoxenysayoo`. No production or practice target is allowed. No paid worker is required. A reviewer must independently confirm the synthetic institution, run prefix, worker row, reader identity and fixture digests before authorising any future activation. The code cannot determine from PDF bytes whether a person is fictitious.

The following names describe proposed inputs, not instructions to change the environment. Without explicit `STAGING_SCAN_ENABLED` opt-in the factory registers none of these four routes. A bad opt-in rejects startup. Expiry denies requests without disabling the portal.

| Review input | Required constraint |
| --- | --- |
| Existing environment | Staging marker plus the repository's production security settings. Production alone is rejected. Render external hostname and sole trusted host must match the pinned staging host. The restricted staging pooler URL must target the pinned project with verify-full and a separate practice reference. |
| DOCUMENT_UPLOADS_ENABLED | Remains 0. The API cannot enqueue, provision, approve, release or upload. Browser document controls and institution permissions are unchanged. |
| STAGING_SCAN_INSTITUTION and STAGING_SCAN_WORKER_ID | A single approved synthetic medical institution matching PUBLIC_INSTITUTION_ID and a worker belonging to it. |
| STAGING_SCAN_START and STAGING_SCAN_END | UTC Unix seconds, at most 3,600 seconds apart. Server database time is checked after worker locking and again before commit. |
| STAGING_SCAN_HASHES and STAGING_SCAN_RUN | One to eight comma-separated lower-case SHA-256 values and a unique 16-character lower-case hex run identifier. Approve only synthetic fixtures. |
| STAGING_SCAN_READER_ID, STAGING_SCAN_READER_JWT and STAGING_SCAN_PUBLISHABLE_KEY | Dedicated Storage reader UUID, short-lived access JWT and project publishable key. Keep both header values in protected server configuration only. No refresh token, service-role key or administrative key. |

## Transport contract

The Windows operator can inject `StagingHTTPS(explicit_hostname).post` from pilot_https.py into `PilotWorker.with_clamav` with an already verified pipe adapter. The existing Windows launcher still targets loopback only. There is no automatic staging selection or credential acquisition. Use only the existing restricted scanner host. The client uses system CA trust, hostname checks, TLS 1.2 or later and port 443. Redirects are never followed. A rejected request cannot fall back to another host.

Each POST under `/_pilot/scan/` requires a bearer and an exact JSON field set. No cookies, browser Origin, query string or redirect is accepted. The body limit is 2,048 bytes. All four routes share 30 attempts per rolling minute per serving process, including failed authentications. This in-memory budget resets on restart and is not distributed. Review edge limits before scaling beyond one process. Keep request tracing, SQL parameters, debug output, header capture and provider path logging disabled or redacted. Confirm provider log controls before activation because object reads use opaque keys in Storage paths. The application returns empty errors and never logs worker payloads or upstream exception text.

- Claim accepts an empty object. The response binds institution, document, version, checksum and lease.
- Fetch consumes the right to read once. Storage must be private and match the approved project, bucket, run prefix, PDF type, size and digest. The worker checks the bytes again.
- Heartbeat accepts only an already fetched live lease and remains bounded by the original ten-minute cap.
- Result requires the same binding, ClamAV label, signature time and verdict. A successful clean result still leaves clinical review pending. A conflicting replay cannot approve or release anything.

The staging bearer format is a ten-digit UTC expiry, one period and 32 URL-safe characters from 24 cryptographically random bytes. Only the SHA-256 digest of the **entire** ASCII bearer value is stored in pilot_workers. Changing expiry invalidates the digest. Expiry must be within the run and no later than the reader expiry. No token material belongs in commands, files, URLs or evidence. The owner must separately authorise rotation or revocation. In one transaction scoped to the worker and institution, increment generation and replace or clear the digest. Old leases do not transfer. No provisioning or rotation endpoint is exposed. Revoke before ending a run and never reuse a verifier after restoration.

## Migration 022 review artifact

[022_scan_queue_draft.sql](../migrations/022_scan_queue_draft.sql) is unchanged from 09c64dfe5f5f154df22dfb63f8a87848352d5a1e. It is still marked local rehearsal only. No staging execution is authorised.

| Bytes hashed | SHA-256 |
| --- | --- |
| Canonical Git blob, LF | `0e70ebb57bddcb52a981e18f96bce2a042b9c698ddbc67953b29cdf86e642e92` |
| Windows checkout, CRLF | `3cad8345d01b89a99d185c782004bce98fcfe46bbfd8e6214206ef3ac0ce03f0` |

Use the Git blob as the review reference. Verify the exact bytes again before any separately authorised change. Confirm the migration baseline through 021, runtime role memberships, dependencies, lock timeout, unique active lease index and existing policies. The draft grants the app runtime row visibility across the queue and dispatch rights. Institution filtering is enforced by application queries, not tenant-specific RLS. Check whether these grants are acceptable before approving the draft. Do not grant worker logins, browser roles or the Storage reader access to the queue. Do not run DDL at startup.

## Private Storage review only

The proposed private bucket is `ramosolo-scan-synthetic`, PDF only, maximum 2 MiB. Limit object keys to `pilot/<approved-run>/<32 lower-case hex characters>`. The reader has no portal account, no database login, no worker token and no rights to seed or delete. It receives only SELECT through the Storage API for one private bucket and an explicit manifest of object names. Use separate, individually authorised owner operations for seed and cleanup. The app checks JWT shape, subject, issuer, role and expiry bounds. Supabase must validate the JWT signature and enforce policy. Local parsing does not authenticate the reader.

Review these proposed SELECT policy predicates with the owner. Placeholders represent approved inputs and are deliberately non-executable. Require authenticated role, an unexpired run window and the pinned reader UUID in both predicates.

- On storage.buckets require `auth.uid() = <reader UUID> AND id = 'ramosolo-scan-synthetic' AND public IS FALSE`. Metadata visibility is limited to that bucket. Bucket listing may reveal that same row.
- On storage.objects require `auth.uid() = <reader UUID> AND bucket_id = 'ramosolo-scan-synthetic' AND name IN (<approved exact names>) AND storage.allow_only_operation('storage.object.get_authenticated')`. Confirm that the helper exists and the operation matches the target Storage version before approval.
- Review all inherited policies and grants. Permissive SELECT policies can combine. Reject the setup if any broader access is effective. Deny object listing, signing, transforms, direct browser reads, anonymous access, insert, overwrite, update and delete. Verify denial for unrelated identities, another prefix and another bucket. Never relax RLS to pass a probe.

Sources for the policy review are [Supabase Storage operation permissions](https://supabase.com/docs/guides/storage/security/permissions) and [Storage policy helpers](https://supabase.com/docs/guides/storage/schema/helper-functions).

## Recovery and evidence

Before any future change, capture the prior SHA, schema, grants and policies. Back up synthetic metadata and encrypted objects separately, join by version and digest and test an isolated restore. On failure stop dispatch and the laptop worker, revoke the worker and reader access, invalidate leases, keep quarantine and restore the prior web configuration. Roll back uncommitted DDL. For post-commit recovery use only an approved dependency-checked reversal or an isolated baseline restore. Reconcile each object and quarantine discrepancies. Remove only manifest-listed pilot objects, related rows and pilot-only policies after approval. Verify denied access from a second computer. No such hosted checks have been performed here.

**Separate real-scanner evidence.** On the base commit 09c64dfe5f5f154df22dfb63f8a87848352d5a1e, the Windows restricted RamosoloScan process, SID and pipe session passed with real ClamAV 1.4.7, loopback HTTPS and isolated PostgreSQL 17.12. Interruption, timeout and limit cases failed closed with cleanup. A clean synthetic PDF reached pending clinical review. Defender intercepted EICAR previously, so positive ClamAV detection remains unverified.

**Candidate tests.** The staging cases in tests/test_staging_scan.py exercise the Flask factory and in-memory synthetic database with simulated Storage and HTTP responses. The separate local PostgreSQL network rehearsal uses real loopback TLS with a synthetic verdict. Neither proves hosted reachability, effective hosted policies or a new real-scanner run.
