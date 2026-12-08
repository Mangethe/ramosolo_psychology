# Staging role verification evidence

The operator reported successful authenticated checks against the deployed
integration commit `d0014c5356d85630b92df2abd2c9661525018de9`. This preserves
the supplied evidence; it is not a claim that this checkout independently
replayed the hosted sign-ins.

| Role | MFA | Dashboard | Scope | Logout |
|---|---|---|---|---|
| Doctor (`dr`) | pass | pass | pass | pass |
| Nurse (`nurse`) | pass | pass | pass | pass |
| Admin (`admin`) | pass | pass | pass | pass |
| Doctor assistant (`dr_assist`) | pass | pass | pass | pass |
| Patient (`patient`) | pass | pass | pass | pass |

The release verification work retains this matrix as operator-reported
evidence. It does not imply that the new role display, search, breadcrumbs or
account-activity changes have been deployed or verified on staging.

## Patient-search hotfix staging verification

The authorised operator reported the following results for the live staging
commit `fbeffa946240c61ceabbced147dcf5e918b3d193`. This matrix records the operator's
checks. It is separate from automated verification.

| Account label | Normal sign-in and MFA | Expected dashboard | Role and institution scope | Sign-out |
|---|---|---|---|---|
| Doctor | Pass | Pass | Pass | Pass |
| Nurse | Pass | Pass | Pass | Pass |
| Patient | Pass | Pass | Pass | Pass |
| Admin | Pass | Pass | Pass | Pass |
| Doctor assistant | Pass | Pass | Pass | Pass |

Live pagination beyond page one remains unverified because the existing
permitted staging dataset fits on one page. Pagination passed in the larger
local synthetic browser fixture.

The protected handoff marks the five legacy MFA entries as superseded.
The operator verified access with the current authenticators.
