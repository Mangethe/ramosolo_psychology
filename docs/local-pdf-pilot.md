# Medical portal PDF pilot

Diagnosis base `a2c484d05f60b8568d523d9bb42acce753904d5f`. Integrated PDF candidate `fe44be1bf5a2295e143ba7c5d49b1ca471fc55cf`. This candidate is for synthetic medical portal records only. Hosted uploads remain disabled.

## Run locally

From the repository root in PowerShell, run the following with the project test dependencies installed.

```powershell
$env:PYTHON_DOTENV_DISABLED='1'
python -m pytest -q tests/test_patient_overview_release.py
```

For an optional keyboard, mobile, logout and expiry check, run `python verification/check_pdf_dialog.py` with Playwright and Edge installed. The browser uses an intercepted Flask test client, including a simulated expired-session response.

The fixture uses Flask test sessions, synthetic PDFs, in-memory SQLite and an in-memory object store. The test scanner only recognises fixture bytes. The private-bucket check uses mocked metadata. No live scan or cloud round trip is part of this test.

Outside tests the portal requires the existing overview and upload switches, PostgreSQL, a callable server-side `document_scanner` and the existing private Supabase Storage configuration. Both production and staging reject uploads even with the switch on. Leave hosted switches off. No bucket, key or schema setup is part of this pilot.

## Exercise the workflow

1. On the patient's Documents page submit a static PDF of at most 2 MiB. Choose prescription, ID copy or medical-aid card. Patients can track their submissions and replace only their own latest version. The category must match. Use the page containing the version to replace.
2. A scoped reviewer requests a scan. Missing scanners disable intake. Errors leave bytes quarantined. A blocked verdict prevents preview, approval and download. Only the treating doctor can review prescriptions. A clean scan permits reviewer preview while approval is pending.
3. Approve and then separately release. Approval supersedes prior approved versions without overwriting their bytes. Patients lose access to the superseded file at approval. The replacement stays withheld until explicit release.
4. Check the approved document with a second account. Existing administrative categories cover aid cards and blank forms. Identity copies require identification permission for administrators and assistants. Clinical access for admins and assigned nurses requires the doctor's clinical documents grant. Administrators also need export permission to download. Nurses and assistants have preview only within scope. Doctors can download approved files. Patients can preview and download only approved, released files.
5. Open Preview and close with Escape or Close preview. The dialog uses a same-origin frame. The full-page fallback has the same access checks. The PDF endpoint returns individual PNG pages. Only the download endpoint sends original PDF bytes. Preview users can still capture or save what they see. Logout or detected expiry closes the dialog, clears links and removes the frame. Previously received content cannot be recalled. Other tabs may need a session check to detect revocation.

## Review boundaries

- The document routes use the active Flask membership, scoped patient query and category checks. New submissions and replacements are CSRF-protected POSTs. Changing patient, category or version in a request cannot grant access. Versions use new random object keys with upsert disabled. Every version starts pending, unreleased and unscanned, even for identical bytes.
- Review, release and reconciliation require management rights. Clinical read and export grants do not confer clinical management. The existing administrative rules for aid cards and blank forms remain in place. Confirm these with the practice. The existing uploader ID identifies patient submissions by the linked patient account. Reassess provenance before changing account links.
- The scanner must return a boolean clean verdict, a non-sensitive engine identifier and an explicit true flag for current signatures. Missing, stale or unknown signature status, exceptions and timeouts cannot authorise a file. The request waits at most ten seconds for a verdict. A timed-out thread can occupy the single per-process scan slot until it exits. Its late result cannot update the record. Require a killable external worker with independent freshness monitoring before hosting.
- Validation, page inspection and rendering run in short-lived subprocesses with an eight-second deadline and a 384 MiB Linux address-space cap. One job can run per Flask process. Competing requests receive a temporary error. The cap is per child, not a host-wide limit. Other platforms lack this Linux limit. Measure aggregate memory under the intended process count and review isolation, parser updates and CPU limits before hosting. The subprocess is not a sandbox.
- The authorised preview offers an expandable text view when a page has an extractable layer of at most 50,000 characters. Treat extracted text as sensitive. It can include invisible text or poorly redacted material and lose reading order, tables and images. Require practice review of actual redaction and accessible copies before wider use. Image-only or unsupported pages direct users to request an accessible version through an established secure contact channel. No OCR or automatic clinical interpretation is included.
- The upload switch cannot override production, staging or Render environment guards. Keep hosted intake disabled. Tests use isolated synthetic fixtures and do not validate any live storage or scanning service.

## Minimal staging proposal for practice approval

Keep hosted intake off. No new resources, billing or permissions are requested in this review.

1. **Scope and storage.** Limit any later rehearsal to two synthetic patients, one treating doctor and a restricted administrator, with at most ten labelled PDFs. Approve a dedicated private staging bucket with PDF-only and 2 MiB restrictions. Deny public access, client listing, signing and direct object access. Permit the server to read bucket privacy metadata and create and read only pilot objects under quarantine. Forbid overwrite. Separate failed-object deletion into an operator role before granting cleanup access. The existing adapter attempts cleanup on failure. A project-wide privileged key can bypass [Storage policies](https://supabase.com/docs/guides/storage/security/access-control). Verify effective privileges and negative tests with a restricted server identity before any pilot.
2. **Scanner and budget.** [Render Free](https://render.com/pricing) provides 512 MB. [ClamAV](https://docs.clamav.net/) recommends 3 to 4 GiB. No verified always-on private scanner fits the free to USD 1 monthly ceiling. A possible later option is an existing practice-managed machine running ClamAV with FreshClam and outbound-only authenticated work retrieval. Confirm equipment, power, connectivity, patching and staffing costs first. This needs a separate worker integration and approval for where bytes travel. Require verified signature age, no public scanning service, bounded processing and a retry owner. Offline machines leave documents quarantined. Do not enable hosted uploads until the budget and failure tests pass.
3. **Retention and cleanup.** Have the practice approve an owner and periods for originals, all versions, rejected or blocked files, abandoned uploads, audit and backup copies. For synthetic data only, propose daily reconciliation and removal within seven days after rehearsal, subject to holds. Match reservations to keys and review orphan candidates before deletion. Record only IDs, reason codes and outcomes. No scheduled deletion is included.
4. **Restore rehearsal.** [Database backups exclude object bytes](https://supabase.com/docs/guides/platform/backups). Agree recovery targets, encryption, access and expiry. Pause writes and capture the object set with matching metadata, permissions, audit records and a protected manifest of keys, sizes and digests. Restore to an isolated private target with access withheld. Compare every digest, series, version, scan and release state. Recheck patient separation, revoked grants and quarantine. Record recovery time and obtain sign-off before destroying rehearsal copies.
