# Render Free staging setup

This document and [`render.yaml`](../render.yaml) prepare a **manual, Free-tier staging service only**. They do not create a Render service or Supabase project, store credentials, apply SQL, or deploy. Never select an upgrade or paid resource. Staging is synthetic-data-only and is not production-ready.

## What this deploys

- One Render **Free** Python web service, `ramosolo-staging`.
- The existing `waitress-serve --call wsgi:create_production_app` entry point binds to `0.0.0.0:$PORT`. Render terminates HTTPS. Waitress expects a single Render edge hop and accepts only `X-Forwarded-For` and `X-Forwarded-Proto`. Flask leaves its own proxy processing off via `APP_TRUSTED_PROXY_HOPS=0` and validates the actual Host header against `APP_TRUSTED_HOSTS`. Use this launcher only when Render controls ingress to the listener. [Render web services](https://render.com/docs/web-services) · [Waitress proxy configuration](https://docs.pylonsproject.org/projects/waitress/en/stable/reverse-proxy.html)
- Automatic deployment is explicitly off. Deploy only a reviewed immutable SHA from the Render Dashboard after CI passes.
- No Render database, persistent disk, worker, scheduled job or paid add-on. `DATABASE_URL` must point to the separate Supabase staging PostgreSQL project. Production-mode config rejects SQLite and requires `sslmode=verify-full`; a bad or missing URL fails the service rather than falling back to local SQLite.
- Render's default TCP health probe checks that Waitress is listening. Verify schema readiness and HTTP behaviour separately before sharing the link. A Free service can sleep and has an ephemeral filesystem. The first request after idle may wait about a minute. Supabase stores staged records across web restarts. Scheduled reminders have no guaranteed execution time on this service. [Render health checks](https://render.com/docs/health-checks)

Render currently describes Free web services as testing/hobby resources, with 15-minute idle spin-down, ephemeral local files and monthly workspace free-hour/bandwidth limits. Supabase Free projects can be paused after a low-activity week, and Free-tier backup/recovery is limited. These behaviours require an operator to wake/check staging and restore a paused project; do not upgrade to avoid them. Review current [Render Free limits](https://render.com/docs/free), [Render Blueprint reference](https://render.com/docs/blueprint-spec), [Render secret settings](https://render.com/docs/configure-environment-variables), and [Supabase Free project pausing](https://supabase.com/docs/guides/platform/free-project-pausing) before setup.

## Before connecting the service

1. In Supabase, select a **Free** organisation, choose **New project** and create a separate project such as `ramosolo-staging`. Record its project reference and the existing practice project reference from their separate dashboards. Stop if a second project requires a paid plan. Add synthetic institutions, accounts and records only.
2. Confirm database version PostgreSQL 17.11 for the reviewed reconciliation draft. Choose the Supabase session-pooler endpoint and a dedicated restricted web login, not `postgres`. Obtain the Supabase CA certificate from its dashboard and install it in Render as a secret file, for example `/etc/secrets/supabase-staging-ca.crt` (Render supplies the path in the Environment page). Set the `DATABASE_URL` in Render's protected environment settings with `sslmode=verify-full` and `sslrootcert=/etc/secrets/supabase-staging-ca.crt`. URL-encode password characters. Never print or commit the URL.
3. Apply the schema sequence in the section below through a separately controlled staging migration identity. Do not add DDL to the web service startup or give the runtime login migration privileges.
4. Publish the reviewed staging candidate to `deploy/render-staging` and verify CI for its exact commit. In a Render workspace with Free capacity and no payment method, use **New → Blueprint**, link the GitHub repository, select branch `deploy/render-staging` and Blueprint path `render.yaml`. Confirm the preview lists one **Free** web service. Stop if anything lists a charge or requires billing. Set the protected values in **Environment**. Generate unique Flask and verification keys and a Fernet-valid `AUTH_MFA_KEY` privately.
5. Set `APP_TRUSTED_HOSTS` to the exact Render-assigned hostname and `AUTH_PUBLIC_URL` to its full HTTPS origin. Set `PUBLIC_INSTITUTION_ID` to the chosen synthetic medical institution ID. The application fails startup until the required settings are complete.
6. In the Blueprint's **Settings**, set **Auto Sync** to **No**. In the service's **Settings**, confirm branch `deploy/render-staging` and **Auto-Deploy → Off**. After the database check passes, use **Manual Deploy → Deploy a specific commit** for the reviewed full SHA. Record the SHA and assigned HTTPS URL from the successful deploy. [Render Blueprint sync](https://render.com/docs/infrastructure-as-code) · [Render Blueprint reference](https://render.com/docs/blueprint-spec)

`render.yaml` enables staging mode and sets production mode, disabled debugging, required staff MFA, fake mail, disabled SMS and SSO, and disabled optional patient-management features. Staging pages carry the synthetic-data notice and a `noindex, nofollow` header. Preserve the generated service keys across restarts and deploys.

| Protected setting name | Where the value comes from |
| --- | --- |
| `DATABASE_URL` | The staging **Session pooler** DSN, port 5432, database `postgres`, user `ramosolo_staging_web.<staging-project-ref>`, with `sslmode=verify-full` and `sslrootcert=/etc/secrets/supabase-staging-ca.crt`. Use the hostname from the staging project's **Connect** dialog. |
| `STAGING_SUPABASE_PROJECT_REF` and `PRACTICE_SUPABASE_PROJECT_REF` | The two different project references from Supabase. Startup validates the DSN against the staging reference and rejects an inherited `SUPABASE_DB_URL` fallback. |
| `APP_TRUSTED_HOSTS`, `AUTH_PUBLIC_URL` | The allocated Render hostname and the matching HTTPS origin respectively. |
| `PUBLIC_INSTITUTION_ID` | The synthetic medical institution created during protected provisioning. |
| `FLASK_SECRET_KEY`, `AUTH_VERIFICATION_KEY`, `AUTH_MFA_KEY` | Protected staging-only values. Render generates the first two. Provision the MFA key privately. Preserve all three across manual deploys. |

Upload `supabase-staging-ca.crt` under Render **Environment → Secret Files**.
Keep the DSN and keys out of Git, chat, build logs and command-line arguments.
Run the repository's release secret scanner before pushing. Render builds from
the Git commit. The ignore rules protect local files and the scanner checks the
candidate file inventory for private paths and credential patterns.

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

1. In the new Free project confirm the `ramosolo` schema is absent. Rehearse the checked-in [synthetic baseline](../tests/fixtures/ramosolo_live_fixture.sql) with the isolated PostgreSQL release test and verify the manifest hashes. Then install that synthetic baseline as the staging migration owner. Record the target project reference, PostgreSQL version, owners and catalog fingerprints. Run `supabase/review/reconciliation_constraints_preflight.sql` read-only and require the expected ledger and catalog before proceeding. Stop on drift.
2. Verify hashes from `docs/release-candidate-manifest.md`. As the authorized staging migration owner, apply `migrations/010_ramosolo_live_reconciliation_draft.sql` once as a whole transaction. It incorporates historical 007–009 changes and advances the internal ledger 1–6 to 1–9. Do not apply 001–003 or separately replay 007–009.
3. Apply, one file and transaction at a time, in this order: `011_portal_sessions.sql`, `012_account_verification_and_mail.sql`, `013_authenticator_mfa.sql`, `014_federated_identity.sql`, `015_outbound_email.sql`, `016_phone_ownership_verification.sql`, `017_appointment_scope_and_delivery_runs.sql`. Verify each file hash, transaction result and postconditions before proceeding. The Supabase CLI migration timestamp ledger is separate; do not use `supabase db push` or `migration up` for this chain.
4. As migration owner, apply `verification/runtime_roles.sql`, then `supabase/review/runtime_permissions_followup.sql`. Provision a dedicated restricted login named `ramosolo_staging_web` that inherits only `ramosolo_app_runtime`. Set its password through the protected PostgreSQL workflow. The disabled delivery worker needs no login or running service. Keep the migration owner credential out of Render.
5. From a protected workstation, run `supabase/review/security_runtime_readonly.sql` as the migration and web identities. Confirm `anon`, `authenticated`, `service_role` and `authenticator` lack access to the private schema. Use the staging web environment and run `python -m flask --app app:create_app check-connections`. With the feature flags off, the readiness check accepts the baseline without the optional intake and clinical-workflow draft tables.
6. Do **not** apply `patient_intake_draft.sql`, `clinical_integrity_draft.sql` or `representative_authority_draft.sql` for the baseline Free staging service. Their flags stay off; guardian access and marketing remain absent/disabled. Do not apply this branch's SQL—there is none.

On any failed or ambiguous migration, stop and inspect catalog/ledger state read-only. Never manually drop objects, edit ledger entries or rerun historical files to repair drift. Keep the prior app SHA and configuration available. Restore in isolation and reconcile post-checkpoint writes before choosing a recovery point.

## Provision and verify synthetic accounts

From a protected operator workstation connected to the separate staging
database, run `create-institution --name "Ramosolo staging synthetic" --kind medical`
and `create-admin --institution-id <new-id>` through
`python -m flask --app app:create_app`. Use a separate privileged provisioning
environment with `RAMOSOLO_STAGING=0`, dotenv loading disabled and its
database target independently checked against the staging project reference.
The service continues to use `RAMOSOLO_STAGING=1` and the restricted web login.
The administrator command prompts for the password. Use approved synthetic
addresses, then provision synthetic staff and explicitly linked patient
accounts in the portal. Complete the normal verification and staff
authenticator enrolment workflow.

In a protected operator session, select the current queued verification job
for the synthetic account from the separate staging database. Use the existing
`security_email.render(job)` function in the staging application context to
inspect the confirmation message without sending mail or updating the outbox.
Use the same `AUTH_VERIFICATION_KEY` and canonical `AUTH_PUBLIC_URL` as the
web service. Keep the message private and submit the normal CSRF-protected
confirmation form. The fake-delivery CLI is for disposable local SQLite.
Share the staging URL separately from account access. Keep mail delivery
fake and SMS, Google sign-in and unapproved features disabled.
[Account security setup](account-security-setup.md) · [Synthetic pilot](release-candidate-pilot.md)

## Release safeguards and checks

- **Section-only changes:** run relevant blueprint/module tests, for example authentication (`tests/test_account_security.py`, `tests/test_security.py`), public policy/booking (`tests/test_policy_pages.py`, `tests/test_medical.py`, `tests/test_calendar.py`), clinical (`tests/test_clinical_integrity.py`), coordination (`tests/test_continuity.py`, `tests/test_coordination.py`) or administration/permissions (`tests/test_permissions.py`, `tests/test_database_routes.py`). Pair with `tests/test_shell.py` where shared templates are affected.
- **Shared auth, config, database, access control or schema changes:** run `python -m pytest -q` as required by AGENTS.md, plus isolated PostgreSQL coverage for migration/role edits and `verification/check_release_secrets.py`. Do not treat a section-only test as evidence for shared-code changes.
- **Migrations:** additive, backward-compatible and separately reviewed; apply through an operator-controlled change after backup/recovery approval. Web startup never migrates or seeds. Keep SQL hashes and pre/post checks in the change record. Avoid schema drops, renames and destructive defaults.
- **Activation:** test baseline with every new flag off, then activate only one practice-approved feature after its schema/grants, role tests and pilot pass. Roll back activation by disabling that feature flag and reverting the immutable app release; keep committed data and audit history intact. For signed clinical records, pause authoring before reverting to a legacy path. Never replay uncertain messages.
- **Optional section failures:** expose sanitized unavailable/error state with appropriate 503 or explicit operator status; never convert permission/schema errors to empty success. Add a regression that verifies the section failure and unaffected login/booking/dashboard behavior.
- **Release record:** record candidate SHA, manifest/artifact hashes, dependency resolution, CI run URL, deployment SHA, schema state, flags, operator, UTC activation/rollback times and redacted smoke-test outcomes. Render auto-deploy remains off; manually select the immutable SHA. Keep PR #4 and this staging configuration review separate.

Retained local evidence for candidate `d0c60c0` is in the [release manifest](release-candidate-manifest.md). The Render deployment and hosted smoke checks require the separate Free projects.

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

Before manual deploy, verify the candidate SHA and CI results for the staging
branch. Use the following checks on the assigned public HTTPS origin before
sharing it.

| Check | Expected evidence |
| --- | --- |
| Public site | Home and booking form load over HTTPS with the staging notice. Internal links and sitemap use the assigned origin. |
| Verification and authentication | Confirm one synthetic account, sign in with CSRF, complete staff MFA and view the assigned dashboard. Verify the patient sees only their own appointments and an unauthorised route denies access. |
| Errors and response boundaries | Check a missing page for 404, a wrong verb for 405 and its `Allow` header, and a stale session for JSON 401. Check cookies for Secure, HttpOnly and SameSite. Inspect HSTS, CSP and private cache policy. Verify excluded private paths and non-public static files return 404. |
| Persistence | Create a uniquely named synthetic enquiry. Use the Render Dashboard to restart or redeploy the same SHA, then verify the enquiry is present in the authorised inbox. |

Record status codes, stage, UTC time and SHA. Keep account details, cookies,
request bodies, tokens and keys out of the check record.

Keep the staging branch and deployment independent of PR #4. Render Free
has idle spin-down and shared workspace quotas. A sleeping web process
provides no dependable scheduler. Keep persistent data in Supabase and
leave workers and artificial keep-alive traffic disabled.
