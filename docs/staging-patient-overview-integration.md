# Staging integration for the patient overview release

The review candidate combines the reviewed Free staging configuration at
`ea31efb9f4493df6afb14e107edbf1698f7a184c` with [draft PR #6](https://github.com/Mangethe/ramosolo_psychology/pull/6)
at `7b7692c947cf30c728cf97a70eddf9005ae5757c`. The integration exists on
`integration/staging-patient-overview-pr6`. The [GitHub push checks](https://github.com/Mangethe/ramosolo_psychology/actions?query=branch%3Aintegration%2Fstaging-patient-overview-pr6+event%3Apush)
list runs and their exact head commits. The candidate preserves the reviewed
Render manifest, including its manual trigger and `deploy/render-staging`
branch selector. PRs [#5](https://github.com/Mangethe/ramosolo_psychology/pull/5)
and [#6](https://github.com/Mangethe/ramosolo_psychology/pull/6) remain separate
drafts. The application merge retains the staging notice, database startup
guards, proxy configuration and authentication. The read-only
`check-connections` command makes the new tables optional in staging when the
overview is off and requires `clinical_workflows` when either clinical
integrity or the overview is on.

## Read-only findings for the existing demonstration

The catalog on staging project `bxymcfepyqoxenysayoo` reported PostgreSQL
`17.12` and internal `ramosolo.schema_versions` entries 1–9. The session,
authentication and delivery tables corresponding to 011–017 were present.
The validated patient and membership keys needed by the workflow draft and
both appointment scope foreign keys were present. The five reviewed appointment
triggers were enabled. The web login inherits only `ramosolo_app_runtime`.
It has schema usage and lacks schema creation, worker membership and
unrestricted updates to the security email outbox. Its status-column update
is available. The four API roles had zero grants on private relations and no
schema usage or creation rights.

The missing prerequisites were:

- `ramosolo.clinical_workflows`, its scoped web-role permissions and its
  `validate_clinical_workflow` guard, plus the
  `preserve_signed_clinical_record` guard on `ramosolo.clinical_records`.
  The clinical records and composite keys required to add these were present.
- All five tables from 018, namely `patient_overviews`, `diagnosis_reviews`,
  `practitioner_disciplines`, `appointment_classifications` and
  `external_visits`.
- `patient_documents` from 019. The existing
  `patient_permissions_permission_check` was validated but still had the legacy
  allow-list, which lacks `clinical_documents`, `identification` and
  `medications`.
- `medication_records` and `resource_approvals` from 020. The missing release
  tables also mean their associated indexes, sequences, policies and scoped
  privileges have yet to be installed.

`intake_cases`, `intake_submissions` and `representative_authority_decisions`
were absent by design. They are outside this upgrade sequence.

## Sequence for a separately authorised staging change

1. Keep the serving application and its current staging settings. Confirm the
   precise project and current app SHA, snapshot/restore plan, and the
   read-only prerequisite findings above. Use the existing
   [staging runbook](render-free-staging.md) for the restricted TLS connection
   and [runtime catalog audit](../supabase/review/security_runtime_readonly.sql)
   procedure. Stop if existing grants, constraints, booking guards or target
   state differ. The internal ledger is separate from the Supabase timestamp
   ledger and stays at 1–9. The current target already has the applicable
   baseline objects through 017.
2. After separate authorisation, use the staging migration owner to apply
   each canonical LF file below in order, one complete transaction at a time.
   Compare the SHA-256 values before execution. Check each table, guard and
   permission postcondition before going to the next file. The clinical draft
   assumes the runtime role already exists. Draft 019 replaces its legacy
   permission allow-list while retaining existing grants, and 020 depends on
   019's scoped document key. On a failed or ambiguous change, inspect the
   catalog and committed transaction state before further action.

   | Order | SQL file | SHA-256 of committed LF bytes |
   | --- | --- | --- |
   | 1 | [Clinical integrity draft](../supabase/review/clinical_integrity_draft.sql) | `261d7f22b4ebb5bdf2231f2b10af8248a6faf6bb00dbcb1750a83907b42f4769` |
   | 2 | [018 patient overview](../migrations/018_patient_overview_draft.sql) | `af56a92db7c386b0e5992742344db736000d403d3e7bbbbf61389dac340bc4a7` |
   | 3 | [019 private documents](../migrations/019_private_documents_draft.sql) | `05171b6c6ddd28d81b202f95182686c8c5d044c4bb8685ae454221a7450ad242` |
   | 4 | [020 medications and resources](../migrations/020_medications_resources_draft.sql) | `72a6a23faf888045ec2ec1604d3199f9f723ab35835387694aa490a43ed1a9b0` |

   Keep the existing web login and its role memberships. These files define
   the permissions on the new objects. Retain the current clinical and
   authentication grants and the existing booking triggers and constraints.
   The [release review](patient-overview-release-review.md) records each new
   application's runtime privilege and repeatable hash convention.
3. Verify the resulting catalog and run `check-connections --only database`
   under the restricted staging web identity. A separately approved manual
   application update would first run with `PATIENT_OVERVIEW_ENABLED=0` and
   the existing MFA, fake mail, disabled SMS and private database settings.
   Verify sign-in, booking, scoped views and pre-existing bookings before an
   overview toggle is considered.
4. A later approved toggle uses `PATIENT_OVERVIEW_ENABLED=1` only after the
   schema and runtime checks pass. Keep `CLINICAL_INTEGRITY_ENABLED=0` unless
   the independent clinical authoring workflow is separately approved. The
   overview uses the workflow table to determine which signed diagnoses have
   been superseded even when that authoring flag is off. Keep
   `DOCUMENT_UPLOADS_ENABLED=0` and `MEDICAL_FINANCIAL_SUMMARY_ENABLED=0`.
   Keep `DOCUMENT_STORAGE_PROJECT`, `DOCUMENT_STORAGE_BUCKET` and
   `DOCUMENT_STORAGE_KEY` unset. In this configuration the document index can
   use metadata, while upload stays blocked. If the overview must be withdrawn,
   switch that flag off under the approved procedure and retain the additive
   tables and their records.

## Isolated PostgreSQL evidence

The integration rehearsal used a fresh loopback-only PostgreSQL
`17.12` instance, with server version number `170012`. It verified the
recorded hashes of the canonical LF SQL, recreated the reviewed synthetic
baseline through 017 and applied the reviewed runtime role setup before
testing the staging upgrade. It checked that the original schema passed
readiness with the overview off and reported all missing tables with it on.
It then applied the clinical workflow draft and 018–020 in order and verified
that readiness passed with the overview on.

The same restricted web identity served all five roles with real synthetic
sign-ins and staff authenticator enrolment, public booking submission with
CSRF validation, existing appointment visibility, patient and institution
scope, and forbidden uploads with no Storage settings. Pre-existing synthetic
patient, appointment, booking, admission, user, clinical, practitioner and
permission rows matched across the migration sequence. The rehearsal compared
all five appointment trigger definitions and their enabled state, rejected a
cross-institution appointment change, and verified the new clinical guards,
RLS and restricted application and API-role privileges. The fixture was local
and disposable. This evidence concerns the candidate and its synthetic
rehearsal, while the existing demonstration was inspected through catalog
queries only.

Run the targeted test in a disposable Windows PostgreSQL 17.12 environment
with `RAMOSOLO_POSTGRES_BIN` set to the reviewed 17.12 binary directory,
`RAMOSOLO_POSTGRES_MAJOR=17`, dotenv disabled and a synthetic process database
configuration. The fixture creates and cleans up its own loopback database.

```powershell
python -m pytest -q -s tests/test_staging_overview_integration.py
```
