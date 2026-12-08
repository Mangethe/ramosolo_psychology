# Staging patient-overview pilot report

## Deployment and deactivation

The staging service reported commit
`fbeffa946240c61ceabbced147dcf5e918b3d193` live after a manual Render
Dashboard deployment at **8 December 2026, 10:19 SAST (UTC+2)**. The same
commit was live after deactivation.

The operator saved `PATIENT_OVERVIEW_ENABLED=0` and manually deployed the same
commit. The Render environment-variable listing exposed the key name but not
its value, so the saved flag value could not be independently read. The
overview diagnosis route returned HTTP 404 after deployment, consistent with
the overview being off. Other flags and settings were not changed.

## Operator-reported results

| Account | Sign-in and MFA | Dashboard and role scope | Sign-out |
|---|---|---|---|
| Doctor | Pass | Pass | Pass |
| Nurse | Pass | Pass | Pass |
| Patient | Pass | Pass | Pass |
| Admin | Pass | Pass | Pass |
| Doctor assistant | Pass | Pass | Pass |

The patient reported that the Acorn overview showed no released diagnoses
while the synthetic diagnosis remained unreleased. This is operator-reported
evidence. Visibility after an explicit diagnosis release remains unverified.

## Preservation and retained pilot additions

Read-only pre- and post-pilot comparisons showed the baseline totals remained
at 12 patients, 13 appointments, 0 appointment classifications, 0 patient
permissions, 12 memberships and 3 care assignments. MFA enrolments remained
at 7. The existing clinical-record count remained at 2.

Two pilot additions remain in the synthetic staging dataset. One Acorn profile
has blank first-name, surname and preferred-name fields. One synthetic Acorn
diagnosis record remains unreleased. The diagnosis-review and appointment-
classification totals remain 0. No pilot-only permission grant was created.

The profile and diagnosis are retained additions, not part of the original
baseline. Clinical history and audit records were preserved. No hosted
document was uploaded or delivered. Hosted document delivery remains
unverified because Storage is unconfigured.

No migrations, reseeding, credential or MFA changes, practice-project changes
or further deployment changes were made during the pilot.
