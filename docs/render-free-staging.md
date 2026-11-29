# Render Free staging setup

This document and [`render.yaml`](../render.yaml) prepare a **manual, Free-tier staging service only**. They do not create a Render service or Supabase project, store credentials, apply SQL, or deploy. Never select an upgrade or paid resource. Staging is synthetic-data-only and is not production-ready.

## What this deploys

- One Render **Free** Python web service, `ramosolo-staging`.
- The existing `waitress-serve --call wsgi:create_production_app` entry point, bound to Render's `$PORT` on `0.0.0.0` as required by Render. Render terminates HTTPS and forwards the request; the app trusts exactly one proxy hop with `APP_TRUSTED_PROXY_HOPS=1`. Flask's `TRUSTED_HOSTS` checks `APP_TRUSTED_HOSTS`, set to the exact `*.onrender.com` hostname shown after service creation. `AUTH_PUBLIC_URL` must be the matching HTTPS URL.
- Automatic deployment is explicitly off. Deploy only a reviewed immutable SHA from the Render Dashboard after CI passes.
- No Render database, persistent disk, worker, scheduled job or paid add-on. `DATABASE_URL` must point to the separate Supabase staging PostgreSQL project. Production-mode config rejects SQLite and requires `sslmode=verify-full`; a bad or missing URL fails the service rather than falling back to local SQLite.
- `healthCheckPath: /` checks that the public landing request can be served. This route uses normal application middleware and database-backed session context, so it also detects some database outages. A Free service can sleep and has an ephemeral filesystem: the first request after idle may wait about a minute, and local files are lost on restart/redeploy. Do not use that service for scheduled reminders or background work.

Render currently describes Free web services as testing/hobby resources, with 15-minute idle spin-down, ephemeral local files and monthly workspace free-hour/bandwidth limits. Supabase Free projects can be paused after a low-activity week, and Free-tier backup/recovery is limited. These behaviours require an operator to wake/check staging and restore a paused project; do not upgrade to avoid them. Review current [Render Free limits](https://render.com/docs/free), [Render Blueprint reference](https://render.com/docs/blueprint-spec), [Render secret settings](https://render.com/docs/configure-environment-variables), and [Supabase Free project pausing](https://supabase.com/docs/guides/platform/free-project-pausing) before setup.

## Before connecting the service

1. Create a **new Supabase Free staging project** in a region selected for the practice's staging needs. Do not reuse the previously inspected Supabase project. Add synthetic institutions, accounts and records only. Never import patient data or production credentials.
2. Confirm database version PostgreSQL 17.11 for the reviewed reconciliation draft. Choose the Supabase session-pooler endpoint and a dedicated restricted web login, not `postgres`. Obtain the Supabase CA certificate from its dashboard and install it in Render as a secret file, for example `/etc/secrets/supabase-staging-ca.crt` (Render supplies the path in the Environment page). Set the `DATABASE_URL` in Render's protected environment settings with `sslmode=verify-full` and `sslrootcert=/etc/secrets/supabase-staging-ca.crt`. URL-encode password characters. Never print or commit the URL.
3. Apply the schema sequence in the section below through a separately controlled staging migration identity. Do not add DDL to the web service startup or give the runtime login migration privileges.
4. Create the Blueprint service from this branch. `sync: false` values are prompted for or set in the Render Dashboard; do not import the repository `.env`. Generate unique staging values for Flask/verifier keys and create a Fernet-valid `AUTH_MFA_KEY` through an approved secure method. Keep the values in Render's protected settings. Do not put database passwords into `render.yaml`.
5. After Render creates the service, set `APP_TRUSTED_HOSTS` to the **exact** assigned hostname (no scheme/path) and `AUTH_PUBLIC_URL` to `https://<that-exact-hostname>`. Set `PUBLIC_INSTITUTION_ID` to the chosen synthetic medical institution ID. Confirm `DATABASE_URL`, CA file path and every setting without revealing values. Keep all outbound communications disabled.
6. Check `autoDeploy` remains `false`; set the service's branch to `deploy/render-staging`. Keep deploy hook/API keys out of GitHub Actions. Only a staging operator manually deploys a reviewed commit SHA. Render Free will not guarantee an always-on process; no worker or cron depends on it.

`render.yaml` pins safe values: production mode, disabled debugger, schema name, one trusted proxy hop, required staff MFA, fake mail with live sending off, SMS disabled, SSO off and all patient-management activation flags off. `BOOKING_TERMS_JSON` and its approval digest are absent. A public institution ID, host, URL, database URL and MFA key are deliberately left for protected dashboard configuration. The generated signing keys are per-service staging secrets and must be preserved across manual redeploys; do not regenerate on each deploy.

## Existing application section boundaries

Keep one Flask application and its current module layout. Do not split it into microservices to stage it.

| Boundary | Existing implementation | Main dependencies |
|---|---|---|
| Authentication and account security | `auth.py`, `sso.py`, `account_verification.py`, `account_recovery.py`, `multi_factor.py`, `portal_sessions.py` | Shared config, Flask-Login, CSRF, database sessions and verification/MFA keys. SSO remains off. |
| Public site and booking | `Med/MedWebsite/controllers/public.py` (`med` blueprint), `templates/index.html`, `templates/book.html`, `booking_terms.py`, `scheduling_services.py` | Shared auth/session middleware and database; public booking is a write route protected by CSRF/idempotency. Terms remain unset absent approval. |
| Medical portal and calendar | `Med/MedWebsite/controllers/portal.py`, `calendar.py`, `continuity.py`, `coordination.py`, `intake.py`, `permissions.py` | Shared `access.py`, membership scope, models, database and templates. Intake and newer workflow flags remain off. |
| Administration | `administration.py` (`admin` blueprint) | Shared auth, institution/role checks, audit and database. |
| Shared domain services | `medical_services.py`, `intake_services.py`, `coordination_services.py`, `continuity_services.py`, `dashboard_actions.py`, `delivery_limits.py`, `appointment_email.py` | SQLAlchemy models/session and app configuration. These are shared-code boundaries: changes need broader regressions. |
| Persistence and startup | `models/`, `extensions.py`, `config.py`, `app.py`, `wsgi.py` | All blueprints share one SQLAlchemy engine/session, CSRF protection, login manager, request middleware, error handling and Jinja shell. Do not add migrations, seeding or delivery to app startup. |

An unavailable optional section must fail visibly and safely: leave its activation flag off until its schema and grants exist; if an enabled feature encounters a missing required object, preserve the sanitized error/503 and log a redacted error category. Do not catch a schema error and quietly render an empty dashboard or success state. Do not hide the entire application or disable unrelated working sections to conceal an optional-section failure.

## Staging schema and least-privilege cutover

The staging database must first be intentionally prepared to match the synthetic ledger 1–6 precondition documented in the [release manifest](release-candidate-manifest.md) and [migration 010 runbook](live-schema-reconciliation-runbook.md). An empty Supabase project is **not** a valid target for migration 010. Build its baseline from the reviewed synthetic PostgreSQL 17.11 fixture; never replay old production data to make a staging database.

1. Record project ref, region, PostgreSQL version, schema, internal ledger, catalog fingerprints, owners and backup/recovery constraints. Run `supabase/review/reconciliation_constraints_preflight.sql` read-only and require exact expected preconditions. Stop on drift.
2. Verify hashes from `docs/release-candidate-manifest.md`. As the authorized staging migration owner, apply `migrations/010_ramosolo_live_reconciliation_draft.sql` once as a whole transaction. It incorporates historical 007–009 changes and advances the internal ledger 1–6 to 1–9. Do not apply 001–003 or separately replay 007–009.
3. Apply, one file and transaction at a time, in this order: `011_portal_sessions.sql`, `012_account_verification_and_mail.sql`, `013_authenticator_mfa.sql`, `014_federated_identity.sql`, `015_outbound_email.sql`, `016_phone_ownership_verification.sql`, `017_appointment_scope_and_delivery_runs.sql`. Verify each file hash, transaction result and postconditions before proceeding. The Supabase CLI migration timestamp ledger is separate; do not use `supabase db push` or `migration up` for this chain.
4. As migration owner, apply `verification/runtime_roles.sql`, then `supabase/review/runtime_permissions_followup.sql`. These create and refine `NOLOGIN` grant containers, not login identities. Provision separate web and worker login roles through the protected PostgreSQL workflow; each joins only its matching grant container. Neither runtime role owns objects, creates roles/databases, bypasses RLS or inherits owner/API privileges. Keep the migration owner credential out of the service.
5. Run `supabase/review/security_runtime_readonly.sql` as migration, web and worker identities. Confirm `anon`, `authenticated`, `service_role` and `authenticator` have no private-schema grants or role membership. Run `flask --app app:create_app check-connections` as the web login; run it as worker only if the selected schema inspection permissions allow it. Use isolated synthetic role tests to confirm worker denials and web connection reuse/search path.
6. Do **not** apply `patient_intake_draft.sql`, `clinical_integrity_draft.sql` or `representative_authority_draft.sql` for the baseline Free staging service. Their flags stay off; guardian access and marketing remain absent/disabled. Do not apply this branch's SQL—there is none.

On any failed or ambiguous migration, stop and inspect catalog/ledger state read-only. Never manually drop objects, edit ledger entries or rerun historical files to repair drift. Keep the prior app SHA and configuration available. Restore in isolation and reconcile post-checkpoint writes before choosing a recovery point.

## Release safeguards and checks

- **Section-only changes:** run relevant blueprint/module tests, for example authentication (`tests/test_account_security.py`, `tests/test_security.py`), public policy/booking (`tests/test_policy_pages.py`, `tests/test_medical.py`, `tests/test_calendar.py`), clinical (`tests/test_clinical_integrity.py`), coordination (`tests/test_continuity.py`, `tests/test_coordination.py`) or administration/permissions (`tests/test_permissions.py`, `tests/test_database_routes.py`). Pair with `tests/test_shell.py` where shared templates are affected.
- **Shared auth, config, database, access control or schema changes:** run `python -m pytest -q` as required by AGENTS.md, plus isolated PostgreSQL coverage for migration/role edits and `verification/check_release_secrets.py`. Do not treat a section-only test as evidence for shared-code changes.
- **Migrations:** additive, backward-compatible and separately reviewed; apply through an operator-controlled change after backup/recovery approval. Web startup never migrates or seeds. Keep SQL hashes and pre/post checks in the change record. Avoid schema drops, renames and destructive defaults.
- **Activation:** test baseline with every new flag off, then activate only one practice-approved feature after its schema/grants, role tests and pilot pass. Roll back activation by disabling that feature flag and reverting the immutable app release; keep committed data and audit history intact. For signed clinical records, pause authoring before reverting to a legacy path. Never replay uncertain messages.
- **Optional section failures:** expose sanitized unavailable/error state with appropriate 503 or explicit operator status; never convert permission/schema errors to empty success. Add a regression that verifies the section failure and unaffected login/booking/dashboard behavior.
- **Release record:** record candidate SHA, manifest/artifact hashes, dependency resolution, CI run URL, deployment SHA, schema state, flags, operator, UTC activation/rollback times and redacted smoke-test outcomes. Render auto-deploy remains off; manually select the immutable SHA. Keep PR #4 and this staging configuration review separate.

Retained evidence for candidate `d0c60c0` is in [the final release record](release-candidate-final-record.md); its CI, resolved dependencies, redacted artifact scan, 334-pass isolated PostgreSQL 17.11 suite, synthetic role pilot and restore rehearsal are not repeated by this plan. They are local candidate evidence, not Render or Supabase staging results.

## Exact setup commands

Run from a clean clone. These commands do not create resources or deploy; the dashboard settings and deployment steps above remain manual and separately approved.

```powershell
git fetch origin
git switch deploy/render-staging
git rev-parse HEAD
git status --short
python -m pip install -r requirements-dev.txt
python -m pip check
python -m pytest -q tests/test_startup.py tests/test_release_candidate.py tests/test_security.py tests/test_account_security.py tests/test_medical.py tests/test_calendar.py tests/test_permissions.py
```

Before manual deploy, verify the checked-out SHA equals the reviewed PR SHA, all required CI checks passed, and Render's branch is `deploy/render-staging` with auto-deploy off. After a protected Supabase staging project is configured, set its restricted `DATABASE_URL` and CA file in Render's protected Environment page; do not put either in a command. Check `APP_TRUSTED_HOSTS` and `AUTH_PUBLIC_URL` against the created service hostname. Run the synthetic staging pilot and explicit `/` HTTPS/redirect/header smoke checks from a reviewer browser. Do not deploy while any secret, schema, role or host value is unset.

## Remaining setup decisions

- Create the separate Supabase Free staging project and choose its region; confirm Free pause/back-up characteristics are acceptable without upgrades.
- Create the Render Free web service from this Blueprint; configure CA secret file, restricted staging database URL, service hostname, trusted host, public URL, synthetic institution ID and protected keys.
- Approve the staging migration owner, restricted web login and role cutover; run the sequence only against the synthetic staging project.
- Keep `main` as PR #4's base. Decide whether deployment follows `main` after repository default alignment or requires an explicit reviewed promotion to `master`; do not deploy from either branch until that policy is settled.
- Name the staging operator/reviewer and record a deployment SHA before the first manual deploy. No application deployment, hosted SQL or live messages are authorised by this document.
