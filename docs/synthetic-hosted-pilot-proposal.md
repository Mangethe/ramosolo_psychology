# Synthetic hosted pilot proposal

**Review only.** No migration, resource creation, billing, deployment or upload enablement is authorised. Keep the current local-only guard. Use only approved synthetic PDF checksums and disposable test identities. Exclude clinical data.

| Decision | Proposed rehearsal and acceptance evidence |
| --- | --- |
| Migration 022 | Choose the isolated target, owner and rollback window. Review the [draft](../migrations/022_scan_queue_draft.sql) against the actual baseline, validate a restorable snapshot and rehearse with non-owner grants. Check institution isolation, concurrent claims, lease expiry, worker revocation, stale results and idempotent acknowledgement. Stop claims and restore the isolated baseline if checks fail. |
| Private Storage | Approve region, cost ceiling, retention and a private bucket. Use opaque immutable version keys, server-only create and scoped reads. Deny public listing, direct browser reads and overwrites. Verify size and digest before scanning. Test denied access from a second institution. |
| Worker transport | Choose a restricted host and identity owner. Propose outbound authenticated HTTPS polling with short-lived scoped credentials and certificate validation. No database login or bucket keys on the scanner. Bind each fetch and result to one lease, version, institution and digest. Reject replay, stale signatures and mismatches. Keep the scanner isolated from web credentials. |
| Backup and restore | Assign recovery targets and a restore operator. Back up encrypted objects separately with matching metadata, checksums and review states. Restore into isolation, reconcile every version and quarantine missing or mismatched objects. Invalidate outstanding leases before resuming. Record recovery time and discrepancies. |
| Second computer | Use a separate browser and synthetic patient, reviewer and unrelated accounts. Confirm quarantine denies access, clean allows scoped reviewer preview only, and patient download requires explicit approval and release. Verify cross-institution denial, interrupted scans, timeout, cleanup and audit events. Keep only sanitised outcomes. |

Require separate authorisation for each hosted change. Agree on positive-detection evidence with Defender enabled, monitoring, stop conditions and cleanup ownership first. If isolation, restore or access checks fail, suspend intake and claims, preserve quarantine and review the rollback with the owner.
