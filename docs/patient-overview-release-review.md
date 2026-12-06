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
