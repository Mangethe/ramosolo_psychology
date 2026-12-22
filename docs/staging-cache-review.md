# Staging cache finding and local diagnostic notes

## What the evidence establishes

On 22 December 2026, the first authenticated fixture GET was a MISS. The reader verified the 5,012 bytes and the approved SHA-256. During shutdown the owner withdrew read policies, deleted the dedicated reader and verified session removal. The saved Python probe reused the same URL and bearer. Auth rejected the user (403), bucket lookup returned 400, and the object GET returned 200. The saved edge query for 19:14:24–19:14:37 UTC reported HIT, application/pdf and Content-Length 5012. There was no corresponding object operation in the Storage-origin results for that interval.

The probe used a new Python HTTPS connection with no browser or client cache. The HIT identifies the CDN in front of Storage. The probe raised on the unexpected status before reading the body. Those headers establish a failed denial check. The number of bytes actually received by the application and their digest are unknown. No evidence of a different user accessing the file was obtained. Deletion was later verified at origin. There was no post-deletion replay.

[Supabase CDN fundamentals](https://supabase.com/docs/guides/storage/cdn/fundamentals) describe user-specific access for private objects and an edge HIT that avoids origin. [Authenticated URL caching](https://supabase.com/docs/guides/storage/cdn/smart-cdn#authenticated-urls-and-cdn-caching) describes reuse of a previous access decision until JWT expiry. This does not establish the full cache key, actual TTL or Smart CDN entitlement here. Session deletion, the 15-minute policy cutoff and JWT expiry are distinct. The uploaded max-age=0 and Flask response no-store do not evict an upstream entry. Query variation cannot enforce revocation. Purge availability on this plan is unverified and propagation can take up to 60 seconds.

## Proposed delivery boundary

Keep the bucket private and the restricted reader exclusively server-side. No client or scanner receives its bearer, Storage URL, signed link or administrator key. Authorize every Flask request against current session and database state before fetching and again immediately before sending a bounded, verified response. For clinical delivery enforce institution, assignment, current version, quarantine, review, release and separate preview/download rights. For the synthetic scanner enforce worker generation, digest, lease, fixture and deadline. Check live reader session and a revocable application grant independent of Storage RLS. Revoke that grant first, abort outstanding work and fail closed on uncertainty. Keep responses private and no-store and exclude the route from intermediary caching.

A revocation committed before the final check must deny that response. Already admitted transfers and previously received bytes cannot be recalled. This boundary cannot revoke direct use of a leaked unexpired Storage bearer. Require the reader JWT to expire by the approved cutoff before relying on that bound. The current candidate instead permits later JWT expiry. If even a leaked bearer must never yield usable plaintext after revocation, keep uploads blocked until separately reviewed application-layer encryption and independent server-side key authorization are proven. Cache purge is additional containment only.

## Smallest proposed synthetic check (not run)

Use one private synthetic fixture, one reader session and one server-only delivery route. No scanner, queue or clinical release. Warm the exact authenticated GET through the gate and require the approved digest. Repeat once to establish a HIT if the first request missed. Revoke the application grant and reader access while the JWT is otherwise valid. Repeat the identical gated request and require denial, no file bytes and no upstream fetch. In a separate isolated owner-controlled diagnostic use the same restricted reader, URL and headers once to measure residual CDN access before deletion. Never log URLs, headers, identifiers or bodies.

[Offline evaluator](../verification/synthetic_cache_probe.py) accepts a fresh response before status rejection and reads at most 5,013 bytes. Retain only its fixed fields. A direct 200 fails strict upstream denial even if the body is unavailable. A matching digest proves returned bytes. A timeout, other payload or missing HIT cannot prove cache invalidation. Stop on failure and revoke and clean up the exact fixture. Separate approval is required.

## Worker failure boundary

The saved launcher caught all child failures as exit 1 and the parent retained only selected success and HTTP lines. The observed failure took about 19 seconds. No per-operation result survived. Two Auth successes do not prove a successful claim response reached the laptop.

The local diagnostic adapter is opt-in. In a future reviewed launcher set `worker.diagnostics = True`, emit fixed pipe and cleanup events around those operations, and use `pilot_diagnostics.run_observed` in the parent instead of forwarding child output. Keep the existing process deadline, protected stdin and environment isolation. Use the process exit status independently of scanner codes. The helper never returns raw stderr, exception messages or arbitrary output. The retained operator scripts were left intact.

The offline child test feeds a valid chunked 200 to the real HTTP parser. The transport requires a declared length and rejects it before the old status print. The cause of the hosted failure remains unknown. No transport acceptance rule changed.
