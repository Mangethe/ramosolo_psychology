# Diagnosis release verification

Local synthetic checks on the reviewed candidate `fbeffa946240c61ceabbced147dcf5e918b3d193` passed for withheld → released → withdrawn diagnosis review. Direct-access boundaries, sanitised release/withdrawal audit events, and preservation of unrelated diagnosis, booking and permission data also passed. A local Chrome check confirmed that an already-open patient page retains previously released wording until refreshed; refreshed and back/forward views omitted it after withdrawal.

Hosted diagnosis-release verification remains pending. No staging activation or hosted write is included in this evidence.

## Proposed staging follow-up

Use the existing withheld synthetic diagnosis and the exact deployed SHA `fbeffa946240c61ceabbced147dcf5e918b3d193`. The authorised operator must be available for both flag transitions and patient-view checks.

1. Confirm the operator is ready. Set only `PATIENT_OVERVIEW_ENABLED=1` using Save only, then manually deploy that SHA. Confirm Render reports the exact SHA live before testing.
2. Through the normal doctor workflow, release only the reviewed synthetic patient-facing wording. Verify the linked patient sees that wording in their own overview. Verify another patient, an unassigned clinician and a user from another institution cannot access it. Do not expose internal notes.
3. Through the normal doctor workflow, withdraw the release. Verify a fresh patient request and direct-access attempts no longer return the wording. Record separately if an already-open page retains prior content until refreshed.
4. Set only `PATIENT_OVERVIEW_ENABLED=0` using Save only and manually deploy the same SHA. Confirm the exact SHA is live and the overview is unavailable. Keep uploads and Storage disabled throughout.

Do not change credentials, MFA, other flags, hosted records, schema or deployment settings. Stop if scope or unrelated data changes unexpectedly.
