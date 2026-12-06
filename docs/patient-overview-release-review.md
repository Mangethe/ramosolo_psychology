# Ramosolo patient overview release

The feature branch uses Flask and Jinja in the medical portal. The release switch
`PATIENT_OVERVIEW_ENABLED` defaults to off. For a local synthetic demonstration,
create a fresh test database with the application metadata, then enable the
switch. Existing PostgreSQL installations need the reviewed appointment scope
migration (017), the reviewed clinical workflow tables and drafts 018–020 before
enabling it. These drafts are for local rehearsal and review.

## Delivery 1 · Patient overview and care team

Draft 018 adds optional structured names in a scoped profile. The existing
display name remains the fallback and is never split automatically. Older
external practitioner references retain their original psychiatrist meaning.
Internal appointments without a recorded classification show “Discipline
unrecorded”. A treating doctor can classify them without changing the booking
time, duration, status, locking or availability. Ramosolo's stored `scheduled`
status corresponds to a confirmed booking. The overview selects future
confirmed and past completed appointments, with a separate label for
patient-reported visits. A group entry represents the current patient's visit.
Current and most recent past admissions are displayed separately.

The diagnosis controls append status and release history to clinician-authored
diagnosis records. The doctor provides separate patient-facing wording.
Signed amendments supersede an earlier disclosure and require a fresh release.
The migration leaves legacy diagnosis text withheld and creates no diagnoses.

Review the initial discipline list and assign classifications from known records
only. Confirm who maintains the external contact list. Legacy records need
individual review before staff fill any missing profile fields.

## Delivery 2 · Documents

Draft 019 adds patient-scoped metadata and extends the existing explicit,
revocable patient permissions. Documents use immutable version keys. The
treating doctor can manage clinical categories. Administrators and assistants
work with blank medical-aid forms, medical-aid cards and explicitly granted
identity copies. An assigned nurse or administrator requires a treating
doctor's clinical-document grant to access clinical files. Patients have access
to their own approved and explicitly released versions. Patient uploads are
disabled. Administrative completeness uses approved identity copies and
medical-aid cards, and reveals no identity value or clinical title.

Approve a private bucket and a server-side Storage credential before configuring
`DOCUMENT_STORAGE_PROJECT`, `DOCUMENT_STORAGE_BUCKET` and `DOCUMENT_STORAGE_KEY`.
Keep the credential in the protected host configuration and out of logs.
The bucket must deny browser clients and public reads. Storage authority comes
from the server's credential. Portal authority comes from Flask-Login, active
membership and patient permissions. Files are served via authorised Flask
responses with no-store and a generic filename. Signed URLs are unnecessary.
A bearer signed URL would remain usable until expiry and would not recheck
a withdrawn portal grant.

The upload route has a 2 MiB file cap and a small multipart allowance. The
application retains its existing request limit elsewhere. PDFs must be static
and unencrypted. JPEG and PNG must decode. Format validation does not certify
malware safety. Storage keys are random and live in a private quarantine prefix.
A database reservation is committed before upload. Every retrieved object must
match the stored size and SHA-256 digest. A private scanner must be installed as
the server-side `document_scanner` extension and return a verdict and engine
reference for the bytes it is given. It must fail closed on scanner errors, use
bounded processing and keep bytes within the approved environment. Users cannot
submit scan verdicts. `DOCUMENT_UPLOADS_ENABLED` by itself cannot enable uploads
without a scanner. The checkout ships with this upload switch off and no live
scanner adapter.

A lost upload response is handled using the durable reservation. Immediate
cleanup is attempted. Authorised staff can reconcile failed or still-reserved
uploads older than 15 minutes through the document page. A pending replacement
does not supersede an approved version. Approving a replacement supersedes the
previous version and release requires a separate action. Historical version
metadata remains. The existing audit log records document access, version
creation, scan, approval, release, revocation and reconciliation.

Decide on a private scan adapter, quarantine retention and removal policy, and
who monitors failed reservations. Review the bucket credential and access
policies in an isolated staging rehearsal. Decide whether blank interactive PDFs
need a separate validation path. Synthetic tests use fixtures marked
“NOT VALID FOR IDENTIFICATION” and “NOT A VALID PRESCRIPTION” with in-memory
storage and an explicitly synthetic scanner.

## Delivery 3 · Medications, dashboards and resources

Draft 020 adds append-only medication history and institution-scoped resource
approvals. Patients can report medication. Only the treating doctor records
a clinical reconciliation and can link a medication entry to a particular
prescription version. Uploading a prescription creates no medication entries.
The portal records existing treatment information and has no prescribing or
recommendation workflow.

The patient dashboard shows the linked care record, appointments, admissions,
released diagnoses and documents, and medication entries. The assistant
dashboard has a paginated search within the supervising doctor's patient list,
contact and aid information, care-team details in the patient overview and
administrative completeness. A deliberate request for a full identification
value requires an explicit grant for admin and assistant accounts and is
audited. The administrator dashboard includes bookings, admissions and
document coverage. Its financial summary uses existing invoice and payment
tables only when `MEDICAL_FINANCIAL_SUMMARY_ENABLED` is on and the database
role can read them. The summary shows issued totals and net receipts by
currency within the current institution. The unrestricted ledger and
underlying patient details are outside that dashboard.

The resource library links directly to official SADAG and Netcare Akeso pages
with the referring URL suppressed. Only entries approved by a clinician in
the current institution appear for other roles. The project copies no source
content. Review the candidate links in the clinician view and approve the
appropriate resources for each institution. Confirm the financial reporting
scope and approved read privileges before activating that panel. No layout
reference PDF was available during implementation.

## Review candidate and CI

The review base is `release/ramosolo-patient-management-rc` at
`d0c60c023ddbce10f5b0278cc16d51e6b1444c72`, the patient-management integration
branch under review in [PR #4](https://github.com/Mangethe/ramosolo_psychology/pull/4).
The three feature patches were replayed in an isolated checkout and verified
with `git range-diff`. The separate staging work is in
[PR #5](https://github.com/Mangethe/ramosolo_psychology/pull/5).

| Delivery | Published implementation commit | Original reviewed commit |
| --- | --- | --- |
| 1 · Care overview | `14ba29ba0c47994bd57621799737dcee31e2724e` | `5ddfb9d8637e90b1e9f4f678004c633e233efcc2` |
| 2 · Documents | `2e9421b64187fb5d3a53df3f52b81cbb7569bd18` | `15dc267ef2f79d31276ceffd4320452bf26b25aa` |
| 3 · Medications and dashboards | `ffb1b8ba32af4efa9718c814e7f3753f26cba328` | `360c16b2f25807b7cfb27f4d2a35653bec5d7e9d` |

[Draft PR #6](https://github.com/Mangethe/ramosolo_psychology/pull/6) contains
the implementation commits and this review record. The
[implementation push run](https://github.com/Mangethe/ramosolo_psychology/actions/runs/47698458435)
passed for `ffb1b8ba32af4efa9718c814e7f3753f26cba328`. The
[feature-branch Actions list](https://github.com/Mangethe/ramosolo_psychology/actions?query=branch%3Afeature%2Fpatient-overview-documents-dashboards+event%3Apush)
and [PR checks](https://github.com/Mangethe/ramosolo_psychology/pull/6/checks)
track the documentation commit and current head. For exact-head evidence use
the push run whose head SHA matches the branch, since the pull-request check
can run on GitHub's temporary merge commit.

## Migration dependencies and checksums

These SHA-256 values cover the committed Git bytes with LF line endings.
Use those bytes for rehearsal. A Windows checkout that converted migration
010 to CRLF caused its PL/pgSQL routine fingerprint check to reject the
baseline before the new drafts ran. Use the established reconciliation
preflight and reviewed chain through 017.

| Draft | SHA-256 | Dependencies |
| --- | --- | --- |
| [018](../migrations/018_patient_overview_draft.sql) | `af56a92db7c386b0e5992742344db736000d403d3e7bbbbf61389dac340bc4a7` | Reviewed 017 composite patient and institution key, and existing users, clinical records, external practitioners and appointments. The application also reads the reviewed clinical workflow tables to identify superseded diagnoses. |
| [019](../migrations/019_private_documents_draft.sql) | `05171b6c6ddd28d81b202f95182686c8c5d044c4bb8685ae454221a7450ad242` | After 018 in review order. The SQL uses the patient and institution key from 017, existing users and the existing patient permission check. Storage provisioning is separate. |
| [020](../migrations/020_medications_resources_draft.sql) | `72a6a23faf888045ec2ec1604d3199f9f723ab35835387694aa490a43ed1a9b0` | After 019 because medication entries can reference the scoped document version. Also requires the existing patient, institution and user keys. |

## Runtime access and flags

The web database login uses the existing restricted `ramosolo_app_runtime`
role, schema usage on `ramosolo`, and the reviewed baseline privileges for
appointments, admissions, clinical workflows, patient permissions and audit
events. In the drafts, that role gets `SELECT, INSERT` on
`diagnosis_reviews`, `practitioner_disciplines` and `medication_records`.
It also gets `UPDATE` on the five mutable release tables
`patient_overviews`, `appointment_classifications`, `external_visits`,
`patient_documents` and `resource_approvals`, alongside `SELECT, INSERT`.
Sequence usage is required for generated IDs in diagnosis reviews, external
visits, documents, medication records and resource approvals. New tables
enable RLS with policies for the web role. The portal enforces individual
patient, membership and role scope in Flask. Patient and staff portal accounts
use that application path for access.

- `PATIENT_OVERVIEW_ENABLED=0` is the default. Enabling the release requires
  the reviewed clinical workflow tables and all three locally rehearsed drafts.
- Keep `DOCUMENT_UPLOADS_ENABLED=0`. An eventual upload pilot also requires
  PostgreSQL, an approved private bucket and server credential, and an installed
  private scanner. `DOCUMENT_STORAGE_PROJECT`, `DOCUMENT_STORAGE_BUCKET`
  and `DOCUMENT_STORAGE_KEY` can all be absent while ordinary portal flows run.
- `MEDICAL_FINANCIAL_SUMMARY_ENABLED=0` is the default. The optional admin
  summary requires approved read access to `medical_invoices` and
  `medical_payment_entries` in the current institution's reporting scope.

## Synthetic verification and outstanding decisions

The clean candidate passed explicit smoke checks with the overview flag both
off and on, all three document-storage settings absent, uploads off and no
Storage or scanner adapter installed. The checks used a real synthetic test
sign-in, the public booking page, all five medical dashboards, scoped patient
details and own appointments. With the overview on, the document index still
loaded and an upload was rejected.

The isolated PostgreSQL 18.0 rehearsal passed on the release candidate with
the canonical SQL bytes. It reconstructed the synthetic baseline, ran the
reviewed preflight and migrations 010–017, then applied 018–020. It compared
patient, appointment, admission, clinical record, practitioner and permission
rows before and after and verified that booking trigger definitions and their
enabled states were preserved. It checked all eight new tables for matching
ORM columns and nullability, empty initial data, RLS and exclusion of
`anon` and `authenticated` reads. It also checked that the web role cannot
update the append-only diagnosis and medication tables. The targeted portal
regressions passed 100 tests. The separate canonical PostgreSQL rerun passed
the one migration preservation test.

Practice review still needs decisions on:

- The approved discipline list, ownership of external care-team contacts and
  manual review of legacy names and appointment classifications.
- Private bucket and credential approval, scanner ownership and failure
  handling, quarantine retention and cleanup, and handling of interactive
  blank medical-aid PDFs.
- Clinician approval of the resource links in each institution and the
  permitted financial reporting scope and database access.
