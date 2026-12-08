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
