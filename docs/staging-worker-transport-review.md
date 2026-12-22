# Staging worker transport review

This candidate contains a disabled-by-default worker API and an explicitly selected HTTPS client. It does not configure a hosted service, start a worker, grant access, mint a token, install a migration or enable browser uploads. The [loopback rehearsal](worker-https-rehearsal.md) remains independent. Its proposed staging registration is implemented here for review only.

## Approval boundary

Use only the existing staging web service at `ramosolo-staging-9snx.onrender.com` and staging project `bxymcfepyqoxenysayoo`. No production or practice target is allowed. No paid worker is required. A reviewer must independently confirm the synthetic institution, object key, worker row, reader identity and fixture digest before authorising any future activation. The code cannot determine from PDF bytes whether a person is fictitious.

The base commit sets ACTIVATION_APPROVED to true. Dispatch stays disabled with STAGING_SCAN_ENABLED absent or zero. Keep dispatch and browser uploads disabled. This policy review authorises no hosted changes.

| Review input | Required constraint |
| --- | --- |
| Existing environment | Staging marker plus the repository's production security settings. Production alone is rejected. Render external hostname and sole trusted host must match the pinned staging host. The restricted staging pooler URL must target the pinned project with verify-full and a separate practice reference. |
| DOCUMENT_UPLOADS_ENABLED | Remains 0. The API cannot enqueue, provision, approve, release or upload. Browser document controls and institution permissions are unchanged. |
| STAGING_SCAN_INSTITUTION and STAGING_SCAN_WORKER_ID | A single approved synthetic medical institution matching PUBLIC_INSTITUTION_ID and a worker belonging to it. |
| STAGING_SCAN_START and STAGING_SCAN_END | UTC Unix seconds, at most 900 seconds apart. Server database time is checked after worker locking and again before commit. |
| STAGING_SCAN_HASHES | Exactly the single pinned synthetic digest below. |
| STAGING_SCAN_READER_ID, STAGING_SCAN_SESSION_ID, STAGING_SCAN_READER_JWT and STAGING_SCAN_PUBLISHABLE_KEY | Dedicated Storage reader UUID, sole approved Auth session UUID, short-lived access JWT and project publishable key. Keep both header values in protected server configuration only. No refresh token, service-role key or administrative key. |

## Transport contract

The Windows operator can inject `StagingHTTPS(explicit_hostname).post` from pilot_https.py into `PilotWorker.with_clamav` with an already verified pipe adapter. The existing Windows launcher still targets loopback only. There is no automatic staging selection or credential acquisition. Use only the existing restricted scanner host. The client uses system CA trust, hostname checks, TLS 1.2 or later and port 443. Redirects are never followed. A rejected request cannot fall back to another host.

Each POST under `/_pilot/scan/` requires a bearer and an exact JSON field set. No cookies, browser Origin, query string or redirect is accepted. The body limit is 2,048 bytes. All four routes share 30 attempts per rolling minute per serving process, including failed authentications. This in-memory budget resets on restart and is not distributed. Review edge limits before scaling beyond one process. Keep request tracing, SQL parameters, debug output, header capture and provider path logging disabled or redacted. Confirm provider log controls before activation because object reads use opaque keys in Storage paths. The application returns empty errors and never logs worker payloads or upstream exception text.

- Claim accepts an empty object. The response binds institution, document, version, checksum and lease.
- Fetch consumes the right to read once. Storage must be private and match the approved project, bucket, exact key, PDF type, size and digest. The worker checks the bytes again.
- Heartbeat accepts only an already fetched live lease and remains bounded by the original ten-minute cap and the worker expiry.
- Result requires the same binding, ClamAV label, signature time and verdict. A successful clean result still leaves clinical review pending. A conflicting replay cannot approve or release anything.

The staging bearer format is a ten-digit UTC expiry, one period and 32 URL-safe characters from 24 cryptographically random bytes. Only the SHA-256 digest of the **entire** ASCII bearer value is stored in pilot_workers. Changing expiry invalidates the digest. Expiry must be within the run and no later than the reader expiry. No token material belongs in commands, files, URLs or evidence. The owner must separately authorise rotation or revocation. In one transaction scoped to the worker and institution, increment generation and replace or clear the digest. Old leases do not transfer. No provisioning or rotation endpoint is exposed. Revoke before ending a run and never reuse a verifier after restoration.

## Fixed window

Use one preapproved pair of absolute UTC seconds for START and END and the template inputs pilot_start and pilot_until. Require START < worker expiry <= END <= reader JWT exp, with END - START <= 900. Check the Auth session remains valid through END. The worker expiry is integrity-bound to its verifier. Claim and renewal cap leases at that expiry. Database time is checked before and after upstream access and immediately before committing. No startup-relative timer, renewal of reader credentials or sliding policy deadline.

For any separately approved rehearsal, budget manual deployment and Render wake-up before START where possible. Verify readiness and clock synchronisation. Any delay inside the window consumes it. The laptop requires more than 510 seconds remaining to start a poll, reserving two 180-second pipe waits and five 30-second HTTP calls including the existing result retry. A full 900-second window leaves less than 390 seconds for initial delay. Stop if late. Never move the timestamps automatically. Socket timeouts cannot guarantee process termination at a wall-clock instant. Late responses are discarded and already delivered bytes cannot be recalled.

## Private Storage review

The sole proposed non-anonymous Auth reader is `fa672a13-34cd-4bcf-916c-8cdea0c6d6b2`. No portal membership, database login or worker credential. Only Flask receives the publishable apikey and reader bearer. The laptop receives a separate worker bearer, job binding and verified bytes. No object URL, reader token or project key crosses that boundary.

The approved private bucket `ramosolo-scan-synthetic` accepts only application/pdf up to 2,097,152 bytes. The one fixture is `quarantine/528e20e30856d0cf09f45359851a0ad5`, 5,012 bytes, SHA-256 `528e20e30856d0cf09f45359851a0ad552dc8a6f88b92d477366135c2e87711e`. The server checks the exact institution, metadata, object key, size and digest. The existing clinical review and quarantine gates remain in force.

Flask rejects mismatched claims locally. Every accepted operation requires [Auth getUser](https://supabase.com/docs/reference/javascript/auth-getuser) via GET /auth/v1/user before processing and again before commit with the same immutable credentials. Verify returned id, role, audience and anonymous status. [Auth source](https://github.com/supabase/auth/blob/master/internal/api/auth.go) checks the nonzero session id. Failed checks, malformed responses, redirects and outages withhold the response and roll back. No refresh, service key, generic adapter fallback or Auth cache. Never log headers, session identifiers, Auth payloads or upstream exceptions.

[Session revocation](https://supabase.com/docs/guides/auth/sessions) still needs a hosted negative probe. RLS pins the session claim and time but does not continuously query auth.sessions. A copied JWT may work directly until expiry or policy withdrawal. A bearer cannot prove the caller is Flask. Keep it exclusively server-side. For emergency shutdown revoke worker access, withdraw the pilot read policies and end the reader session. Check denial independently. No credential can retract bytes already delivered.

### Policy review

[Owner review template](staging-reader-policies.psql) for psql only. Independently pin the verified staging connection before any future approval. Database name alone cannot identify a project. Require private owner seeding without upsert, exactly one approved session matching server configuration and no other Storage policies. Check grants, inherited roles, helpers and RLS immediately before use. Stop on drift. Disable echo and tracing and protect database logs because policy definitions bind a session UUID. Keep service-role, owner and BYPASSRLS authority entirely outside Flask and the laptop. Never make the bucket public, as the [object handler](https://github.com/supabase/storage/blob/master/src/http/routes/object/getObject.ts) can bypass object RLS for public reads.

[Operation identifiers](https://github.com/supabase/storage/blob/master/src/http/routes/operations.ts) and [exact operation helper](https://supabase.com/docs/guides/storage/schema/helper-functions) reviewed against upstream source. The target service version and effective enforcement remain unverified.

| Resource | Permitted SELECT operations | Negative probes |
| --- | --- | --- |
| storage.buckets | storage.bucket.get for the exact private metadata row | storage.bucket.list must yield no rows, including the approved bucket |
| storage.objects | `storage.object.get_authenticated` and `object.get_authenticated_info` for the exact fixture | object.list, list_v2, sign, sign_many, sign_upload_url, public reads, other info operations, transforms and S3 must return no content, rows or usable URLs |

Two permissive SELECT policies grant the exact reads. Eight restrictive PUBLIC policies constrain each table across SELECT, INSERT, UPDATE and DELETE. A later permissive OR cannot widen the reader or target while these restrictions hold. Other identities on other buckets gain nothing and retain their ordinary policy evaluation. Missing operations do not match. RLS can filter listings to an empty success. Inspect results as well as status. Test anonymous, other authenticated, wrong session, expired, revoked, wrong path and wrong bucket. Deny creates, overwrites, copy, move and deletion. No policy grants underlying SQL privileges. Stop on unexpected access or if either required GET fails.

Migration 022 is already applied. Leave it unchanged. No hosted policy, credential, bucket, upload, round trip or deployment was exercised for this candidate.

### Authenticated metadata correction

Base `0985b28bb5997a8685653f09c608e9c79f16667c`. Corrected template SHA-256 over the Git blob with LF line endings is `09c14271186a9cd6ba1019fe8f7ab39af7bad7476b01c273f83037390844e031`.

On 22 December 2026 the owner upload returned 200. The encrypted source archive and manifest were authenticated and read locally. The project, private bucket, key, size, MIME and source digest matched the fixture above. Read-only comparisons against the edge upload and authenticated download paths and the internal Storage info path confirmed the exact same bucket and key. No signed URLs, headers, session values or raw logs are included here.

During the positive probe (17:52:39–17:52:55 UTC), bucket metadata returned 200. The authenticated object GET returned 400. Storage logged `object.get_authenticated_info` with `NoSuchKey` and no successful byte read. A later denial probe during cleanup is separate. This rules out an incorrect requested key. No hosted byte digest was obtained. The logs cannot exclude other causes such as service routing, object state or claim evaluation.

The staging catalog confirmed that authenticated can execute `storage.operation()` and `storage.allow_only_operation(text)`. The helper compares exact names after stripping one optional `storage.` prefix. The original object policies excluded the observed info operation. Both SELECT predicates now group two exact helper calls under the existing AND conditions. Both are needed because the permissive policy grants visibility and the restrictive boundary independently limits it. The change also permits direct authenticated metadata retrieval for this one row during the bound session and window. RLS cannot distinguish internal and direct requests using the same operation. A future negative probe must distinguish that operation from HEAD or other metadata operations. Do not expand the allowlist if another probe fails.

Run `python -m pytest -q tests/test_storage_reader_policy.py` with the repository's disposable local PostgreSQL binaries. The source check reverses just the two edits and verifies the original SHA-256. The SQL test uses real RLS with synthetic tables, claims and operation settings. It reproduces the old metadata denial and exercises both reads, rollback, expiry and denial cases before and after adding broad permissive policies. Environments without those binaries skip the SQL test. Hosted enforcement and full download with this correction remain unverified.

## Recovery and evidence

Before any future change, capture the prior SHA, schema, grants and policies. Back up synthetic metadata and encrypted objects separately, join by version and digest and test an isolated restore. On failure stop dispatch and the laptop worker, revoke the worker and reader access, invalidate leases, keep quarantine and restore the prior web configuration. Reconcile each object and quarantine discrepancies. Remove only manifest-listed pilot objects, related rows and pilot-only policies after approval. Verify denied access. No such hosted checks have been performed here.

**Separate real-scanner evidence.** On the base commit 09c64dfe5f5f154df22dfb63f8a87848352d5a1e, the Windows restricted RamosoloScan process, SID and pipe session passed with real ClamAV 1.4.7, loopback HTTPS and isolated PostgreSQL 17.12. Interruption, timeout and limit cases failed closed with cleanup. A clean synthetic PDF reached pending clinical review. Defender intercepted EICAR previously, so positive ClamAV detection remains unverified.

**Candidate tests.** The staging cases in tests/test_staging_scan.py exercise the Flask factory and in-memory synthetic database with simulated Auth and Storage responses with a small substitute payload and test-only digest. The separate local PostgreSQL network rehearsal uses real loopback TLS with a synthetic verdict. Neither proves hosted reachability, effective hosted policies or a new real-scanner run.
