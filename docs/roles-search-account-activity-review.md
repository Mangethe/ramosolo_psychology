# Roles, patient search and account activity release review

## Scope and base

This change is reviewed against `integration/staging-patient-overview-pr6`
at `d0014c5356d85630b92df2abd2c9661525018de9`. The integration base already
contains PR #6 and the reviewed staging configuration. Using it keeps the
PR focused on role display, patient search, breadcrumbs and account activity;
it does not re-propose the patient-management commits or remove staging files.

## Draft 021

`migrations/021_account_activity_draft.sql` SHA-256:

`a28cb879d96583a64811b584263c50aadc30a7370a2616593b3b97b673c56079`

Dependencies:

- `ramosolo.audit_events` exists with the existing institution, actor, action,
  resource, timestamp and primary-key columns.
- Migration execution has `ALTER TABLE` and index-creation rights.
- The application role has `USAGE` on `ramosolo`, table-level `INSERT` on
  `audit_events`, and sequence access for its existing audit inserts. The
  PostgreSQL rehearsal confirmed the existing table-level insert grant also
  permits writing the added column. If an installation uses column-level
  grants, grant `INSERT (event_key)` to the restricted runtime role as part of
  the approved rollout.
- Supabase API roles (`anon`, `authenticated` and `service_role`) require no
  access to the private `ramosolo` schema.

The migration adds a nullable `varchar(64)` key and a partial unique index for
non-null keys. It does not update or backfill existing rows. Legacy audit
records keep `event_key = NULL` and remain unchanged. New keyed account events
are deduplicated by PostgreSQL's unique index; keys are SHA-256 of the
institution, user, action and operation identifier. Different institutions,
users, actions or operation identifiers therefore have separate keys.

The migration uses `IF NOT EXISTS` for the column and index. A rerun was
verified after the column/index existed and reported both objects as skipped.
Before rerunning after partial or unexpected DDL, inspect the column type and
the unique partial-index definition; do not treat a same-named but different
index as success or blindly retry after drift.

## Compatibility and rollout

The application checks that `event_key` exists and that the named index is a
unique single-column partial index on `event_key IS NOT NULL`. When that schema
is absent or does not match, it writes the same sanitised account event using
the legacy audit columns. Authentication and the existing audit insert path
continue to work. **This compatibility path does not guarantee deduplication**:
retries can create repeated rows until the correct migration is present and
the application process has restarted with the migrated schema.

Recommended order: verify the target and recovery checkpoint; apply draft 021
as one transaction; verify its column, index, grants and legacy-row counts;
then deploy/restart the feature application and check sign-in, activity writes
and private-schema boundaries. If code is deployed before SQL, keep the
compatibility path in place and restart the process after migration so it
detects the unique index. No hosted SQL, grants, flags or deployment were
changed for this review.

## Isolated PostgreSQL 17.12 rehearsal

Rehearsal used the existing audit-table shape with synthetic institution and
user foreign keys, a restricted runtime role, three API roles, and two
pre-existing legacy rows. Results:

- PostgreSQL reported version 17.12; draft 021 applied and reran successfully.
- Both legacy rows and their action values remained unchanged; both keys stayed
  null.
- Twenty concurrent inserts for the same event key produced one row.
- Four event keys derived from the same operation text but varying institution,
  user or action remained distinct.
- A success-event insert rolled back with its transaction and left no row.
- The runtime role could insert the added key using its existing table-level
  `INSERT` grant and could not alter the table.
- `anon`, `authenticated` and `service_role` had no private-schema `USAGE` and
  could not read the audit table.
- A subsequent migration rerun was idempotent and did not change the rows.

The PostgreSQL rehearsal was local and synthetic. It does not constitute
approval to apply this draft to hosted schemas.

## Verification and outstanding decisions

The final complete local suite passed with **417 passed, 1 skipped and 3
expected failures** after the pagination-focus and index-definition checks.
The staging evidence in
`docs/staging-role-verification-evidence.md` remains operator-reported
evidence for the deployed staging commit; it does not verify this feature.

Practice review is still required for the display wording for role
assignments and whether failed sign-in attempts for an existing account should
appear in that account's activity. The current code records only supported
events for a known account. No identity-provider unlink flow currently exists,
so there is no unlink event to record. Migration 021 remains a draft pending
review and an explicitly authorised hosted rollout.
