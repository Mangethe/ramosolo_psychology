# Ramosolo release candidate

The final candidate commit, draft PR, exact-SHA CI result, artifact checksum and rehearsal evidence are recorded in `docs/release-candidate-final-record.md`, supplied alongside this manifest, and in the draft PR. The artifact excludes that record so the checksum identifies a fixed archive.

## Source and dependency record

- Application base commit `4e55eb35722e5b895b2f727077d221ca699d91f1`. The branch `release/ramosolo-patient-management-rc` adds patient management, dependency pins, two SQL drafts and release verification. See the final release record for its exact commit and tree.
- `requirements.txt` changes Flask from `3.1.2` to `3.1.3` and python-dotenv from `1.2.1` to `1.2.2`. `requirements-dev.txt` includes `-r requirements.txt` and adds pytest. The Python manifests have no separate lockfile. The npm manifest and lockfile are outside these four alerts and have no candidate changes.
- GitHub reported all four alerts open against the committed manifests. Alerts #3 and #4 are the direct runtime pins. Alerts #1 and #2 are the same pins through `requirements-dev.txt → requirements.txt`, which GitHub Actions installs. GitHub labels all four runtime. Local candidate pins cover both dependency paths.

| Alerts | Package | Advisory and vulnerable range | Fixed pin and application exposure |
|---|---|---|---|
| #1, #3 | Flask | CVE-2026-27205, versions below 3.1.3. [GHSA-68rp-wp8r-4726](https://github.com/pallets/flask/security/advisories/GHSA-68rp-wp8r-4726) | 3.1.3. Flask handles real sessions. Sensitive responses set no-store. Effective live edge caching and any historical disclosure are unverified. |
| #2, #4 | python-dotenv | CVE-2026-28684, versions below 1.2.2. [GHSA-mf9w-mj56-hr94](https://github.com/theskumar/python-dotenv/security/advisories/GHSA-mf9w-mj56-hr94) | 1.2.2. Application startup calls `load_dotenv()` outside production. No application call to the affected write operation was found. |

The latest GitHub push run, **Medical portal checks**, passed on the base commit. The redacted scanner, installation from `requirements-dev.txt` and pytest steps all passed. Two older push runs failed on `8ec7edb` and `450e130`. The candidate has no remote run. Recheck the four alerts after the patched commit reaches the default branch and dependency scanning completes. [Latest push run](https://github.com/Mangethe/ramosolo_psychology/actions/runs/46171468706)

## Activation controls and schema readiness

The 29 November 2026 read-only Supabase catalog check returned PostgreSQL 17.11, internal ledger 1–6, 30 private tables, zero RLS or published tables in `ramosolo`, and neither proposed service role. It found none of the checked coordination, calendar, session, delivery and extension tables. The hosted schema is **not ready** for this candidate. Hosted feature flags, the deployed application version, effective Data API settings and the Flask connection identity remain unverified. The successful local replays establish readiness for staging review. [Earlier hosted evidence and catalog checks](ramosolo-security-followup.md)

| Feature | Candidate setting | Local and hosted prerequisites |
|---|---|---|
| Staff patient references and scoped duplicate review | Available for permitted staff without a switch | Uses existing patient identifiers and assignment scope. Merge has no route or flag. |
| Intake lifecycle and submission receipts | `PATIENT_INTAKE_ENABLED=0` | Locally implemented and replayed. Requires chain through 017, both intake tables, validated composite keys and web role grants. Set `PUBLIC_INSTITUTION_ID` explicitly before an intake pilot with multiple medical institutions. Missing selection in that case blocks public enquiry writes when intake is on. |
| Clinical draft, sign and amend | `CLINICAL_INTEGRITY_ENABLED=0` | Locally implemented and replayed. Requires chain through 017, the clinical workflow table, both immutability guards and web role grants. |
| Owned follow-up and next actions | `OWNED_FOLLOWUP_ENABLED=0` | Locally implemented. Requires existing 007–009 coordination/calendar objects and the chain through 017. Intake and unsigned note links appear only with their own flags. |
| Local chatbot, cookies policy, sitemap and draft notices | Available in the application | No schema flag. Chatbot runs locally. Practice-confirmed privacy text is tracked in the [privacy decision sheet](privacy-approval-decision-sheet.md). |
| Public booking terms | Unset by default | `PUBLIC_INSTITUTION_ID`, `BOOKING_TERMS_JSON` and matching `BOOKING_TERMS_APPROVED_SHA256` must identify the same institution and approved ZAR terms. Enquiry-only copy remains when approval is absent. |
| Staff MFA and account safeguards | `AUTH_REQUIRE_STAFF_MFA=1` | Requires session, verification, MFA and limiter objects from 011–013, 015 and supporting chain/grants. Keep MFA enforced. Configure recovery before restricted-role cutover. |
| OIDC | `AUTH_SSO_ENABLED=0` | 014 and restricted exchange grants. Optional approved issuer, client ID/secret and HTTPS callback required. |
| Outbound mail and appointment email | `MAIL_PROVIDER=fake`, `MAIL_LIVE_ENABLED=0`, `APPOINTMENT_EMAIL_ENABLED=0`, `GMAIL_DAILY_LIMIT=0`, reminder minutes `0` | 012, 015, 017 and scoped web/worker privileges. Separate approved recipient allowlist, sender/reply handling and appointment consent checks before live activation. |
| SMS | `SMS_PROVIDER=disabled`, `SMS_POLICY_APPROVED=0`, `SMS_DAILY_MAX=0` | 016 and protected provider, region, role and limit configuration after approval. |
| Guardian portal, marketing, assigned patient forms and individual nurse tasks | Disabled or absent. No activation switches. | Representative-authority SQL records provenance only and is held outside the activation chain. Workflows require separate approved designs. |

## Ordered SQL and file checksums

Paths and SHA-256 values identify the canonical Git bytes used in the archive. Windows checkouts can convert the historical reference files to CRLF. For the observed hosted ledger 1–6, rehearse the guarded reconciliation path for 7–9. The historical 007–009 files are inputs to 010 and apply individually on the documented compatible bootstrap path. There are no local numbered 004–006 SQL files. Use catalog objects, constraints and grants to confirm 011–017 since they have no equivalent internal ledger rows. A partially advanced or diverged catalog requires a fresh preflight. The Supabase timestamp ledger is separate. [Reconciliation runbook](live-schema-reconciliation-runbook.md)

| Order or disposition | File | SHA-256 |
|---|---|---|
| Historical reference | `migrations/001_initial_postgres.sql` | `98FCE17DB0428CE0673718DD8906FD83036F392A70963ADCDE59737278695A62` |
| Historical reference | `migrations/002_care_continuity.sql` | `62EFD573E970ED9DD9648F275F98CE21E9EC3E351CC2C1C99CE43A0621680162` |
| Historical reference | `migrations/003_explicit_permissions.sql` | `29BD0E6849EE28F2CAF94AA7792259FB3D5D669CF112869DC6B297D418A4F651` |
| Reconciliation input | `migrations/007_ramosolo_care_foundation.sql` | `F9A34F422E6DA58F32D29568CDB19B3B412DDFB6EED79F6045BA9053BDEF7EB5` |
| Reconciliation input | `migrations/008_ramosolo_care_coordination.sql` | `E9C0B4FEF7820EDB0F58C246C53CBCABBC78ADC3EA12F746BB547B9FC69C88AA` |
| Reconciliation input | `migrations/009_assistant_calendar.sql` | `A17DA2621A0DBB30D59B9A71031EFF5F10B8F2AD83305D074E8707BDF63C1E47` |
| 1 · read-only preflight | `supabase/review/reconciliation_constraints_preflight.sql` | `FC97AC079483AD750925A041CD20799785F1D3A02598E879818D94AE823548A4` |
| 2 · reconcile and record 7–9 | `migrations/010_ramosolo_live_reconciliation_draft.sql` | `50067E6FE6898C494D153943242E4F277D9A50BC49695D01B51D69860E054A34` |
| 3 · sessions | `migrations/011_portal_sessions.sql` | `6DE3CB9D9E6855C56D0081067C2BF4ADB60B21F6DE22787F3A6B192B7BF5A83A` |
| 4 · account verification and mail | `migrations/012_account_verification_and_mail.sql` | `6294E5520DB19AD6969D4C4049582D9F8817C6629096AD6466564909AF135319` |
| 5 · authenticator MFA | `migrations/013_authenticator_mfa.sql` | `A33CEBF113621BD8267974531BB8202287C69B7DE566879E8B2A0E98F70406F9` |
| 6 · federated identity | `migrations/014_federated_identity.sql` | `FB913275AAD5DDC0007AA4F6AAD96C03D6BCCF9D057A80E51BC12081108E455E` |
| 7 · email delivery and limits | `migrations/015_outbound_email.sql` | `56CC602EE3D3285A8310D3D26E925370D9863457594E509033238A885A5072AF` |
| 8 · phone verification | `migrations/016_phone_ownership_verification.sql` | `C3C6EF006DA8CCB7D31B6C2D0C8E8DF05287CAC081E0CF7D8629B691F46C8D76` |
| 9 · appointment scope and delivery runs | `migrations/017_appointment_scope_and_delivery_runs.sql` | `2E14E02513B3AF8F4640B3484075B92BB3FB2FE0660F03C42EAB3151824EF07A` |
| 10 · establish isolated service roles | `verification/runtime_roles.sql` | `5E65C7BF9432EE95A0CF5FE11EC54F618DB219052500C2AE7F6660FD06CC51B8` |
| 11 · refine web and worker permissions | `supabase/review/runtime_permissions_followup.sql` | `CA1E8222DF719F0FEA780C2F3ECE350B9843113EB5A4F5180196149AB66D17E4` |
| 12 · intake draft | `supabase/review/patient_intake_draft.sql` | `F1E2ED344099FCD3559758ABB0F24C880D60E1DCE05022D9F38FB065A078ECFD` |
| 13 · clinical integrity draft | `supabase/review/clinical_integrity_draft.sql` | `261D7F22B4EBB5BDF2231F2B10AF8248A6FAF6BB00DBCB1750A83907B42F4769` |
| Before and after role cutover · read-only | `supabase/review/security_runtime_readonly.sql` | `B94ACED6463DBF75155B1BF3F2B8C3DE3261261DB98C60F36645325DFB910148` |
| Held for separate authorisation | `supabase/review/representative_authority_draft.sql` | `7653DA9D98C55A03249CF36FA4821D2140EC7A782CB718627AB3F902F7FF9A79` |
| Historical verification reference for outbox guards | `verification/coordination_outbox_guards.sql` | `56F58145848A6ED1B280D984D342B1FA1779FB24437D5189023B4A75A3355EC1` |

## Environment, permissions and recovery

1. Confirm the target and current catalog through read-only operator evidence. Verify the actual Flask principal, PostgreSQL version, TLS, schema grants, Data API schemas, Realtime and inherited/default grants. Rehearse the selected chain with a live-shaped synthetic database, a backup restore, prior application image, signed-note/financial history preservation, and a plan to reconcile post-backup writes, withdrawals and provider delivery state. A partial batch or guard failure stops promotion. Record completed transactions before resuming.
2. Use `APP_ENV=production`, `FLASK_DEBUG=0`, `DB_SCHEMA=ramosolo`, a protected `DATABASE_URL` (or `SUPABASE_DB_URL`) with `sslmode=verify-full`, exact `APP_TRUSTED_HOSTS`, HTTPS `AUTH_PUBLIC_URL`, and protected `FLASK_SECRET_KEY`, `AUTH_VERIFICATION_KEY` and `AUTH_MFA_KEY`. Select proxy trust for the actual topology. When Waitress handles trusted forwarding, set `APP_TRUSTED_PROXY_HOPS=0`. Validate redirect, cookie, HSTS, CSP, no-store, log redaction and private-path denials at the actual edge. Keep recovery and delivery credentials separate. [Configuration and recovery](account-security-setup.md) · [Edge and runtime checks](ramosolo-security-followup.md)
3. The migration principal owns schema and DDL. Separate protected login principals inherit only their `NOLOGIN` grant containers. The Flask runtime needs the reviewed table, column, function and sequence permissions, including session and MFA exchange deletes and follow-up review inserts. Intake adds web access to the private case and receipt tables with the required operations per draft. Clinical workflow grants web `SELECT, INSERT, UPDATE` and sequence `USAGE`; guards protect signed content. The worker receives its queue/delivery subset with no intake or clinical workflow grants. Verify no API-role inheritance, owner privileges or `BYPASSRLS` on restricted roles. Flask-Login scopes medical requests by institution, role and patient. The RLS policies here protect service boundaries without assuming a Supabase Auth JWT.
4. Stage the app with the three patient-management flags off, optional services off, fake mail and SMS disabled. Verify authenticated baseline and public booking. Turn on intake, clinical integrity and owned follow-up in that order, checking each stage before the next. Use the [synthetic pilot](release-candidate-pilot.md) and the [practice approval sheet](release-candidate-approvals.md). Optional delivery, SSO and public terms have separate approvals. Representative access and marketing remain disabled.
5. If a stage fails, stop further enablement, keep delivery paused and turn off the affected flag. Capture redacted evidence and keep committed tables and histories. Reconcile staged intake against the legacy request queue before handling the same enquiry there. Pause clinical authoring during integrity fallback after the first signed draft, because the legacy author path writes records without workflow signatures. For a runtime cutover failure restore the last approved app/config and connection setup after access review. Prefer forward correction with the schema intact. If restoration is necessary, use the rehearsed restore and reconcile changes since backup, including consent withdrawals and delivery claims, before resuming. Never replay messages from uncertain delivery state.

## Verification record

- Retained full local suite for the application state before these release-only checks. **329 passed, one skipped and three strict expected failures**. The skip is the stale demo-seed prototype with missing models/service. Expected failures cover structured diagnosis history on the legacy path, planned/unknown-date admissions and historical effective dates or admission-time medical-aid snapshots.
- Retained isolated PostgreSQL checks cover migration replay and preservation, booking/intake retries, concurrency, signed-record guards, referral acknowledgement and escalation, review sign-off, role isolation, and failed-write rollback. Retained Chromium checks cover desktop/mobile, keyboard navigation across all five roles, sensitive-data canaries and zero external page requests.
- The flag-off compatibility matrix keeps the baseline schema in place and removes only the new extension tables. A ledger-6 schema without the mandatory account and security tables remains a release blocker.
- Five focused checks passed with the exact Flask 3.1.3 and python-dotenv 1.2.2 wheels. The matrix verified CSRF, public enquiry and legacy review, real password sign-in and all five dashboards, and legacy clinical authoring with all extension tables absent and with partial extension schemas. It also verified that a missing public institution with intake on and multiple medical institutions leaves no writes, and that the same submission succeeds after configuration. The session expiry regression passed. The checks ran on synthetic SQLite with staff MFA disabled in the fixture. The retained MFA verification and staging pilot cover enforced MFA.
- `pip check` passed with both patched versions loaded. The redacted current-source scan returned no findings, all 22 listed SQL checksums matched, and Git whitespace checks passed. The prior suite was retained without a full rerun.

## Promotion blockers

1. Verify the final record's commit, CI result and scanned artifact. Reconcile Dependabot after the repository's default branch receives the approved changes.
2. Confirm the hosted target path, permissions and actual edge before any separately authorised cutover. Resolve the historical exposed database credential through coordinated rotation or documented retirement. [Protected credential procedure](release-credential-response.md)
3. Obtain practice approvals for the intended stages and complete the pilot. Deferred workflows stay disabled and may be approved separately.
