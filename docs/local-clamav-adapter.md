# Real local ClamAV adapter

Branch from 6d2ecfaf6c19c81b7848bb69c6360fdcee4121ab. This is a local synthetic integration candidate. It does not enable hosted uploads or register ClamAV in the default web factory.

## Runtime

Only clamav_runtime.py and clamav_adapter.py are copied into C:\ProgramData\RamosoloScanPilot\engine\local-adapter. The local worker keeps the bearer credential and makes existing authenticated queue calls. The restricted scanner process receives a single synthetic document stream over one session-specific Windows named pipe. The pipe DACL grants access to the scanner SID only and sets PIPE_REJECT_REMOTE_CLIENTS. The scanner gets no DB handle, worker bearer token, patient ID, queue request or development checkout access. The parent validates the actual engine label, UTC daily signature build timestamp, SHA-256, lease and existing institution/version rules before the document can become clean.

RamosoloUpdate separately runs one-shot FreshClam. Scanner never writes database files. ClamAV runs as a fresh subprocess inside a Windows Job Object, assigned while suspended, with kill-on-close, one active process and 4 GiB process/job memory bound. Application stdin and ClamAV stdout/stderr are anonymous inherited handles. ClamAV has per-job scan-tmp TEMP/TMP/TMPDIR and --tempdir, 8 MiB file, 32 MiB expanded scan, 100 files, depth 8, 60-second engine limit and 120-second parent deadline. Any uncertain output, nonzero unsupported status, time limit, missing database, stale signatures or cleanup mismatch returns an error and leaves the PDF inaccessible. Worker result returns over the authenticated application transport only after pipe digest and signature identity agree.

The operator enters the password privately at the Windows prompt. The launcher starts the restricted process and pytest, checks both exit codes and rejects a skipped test. A separate installer handles protected writes. Never start the scanner as administrator.

## Evidence and limits

- Automated Windows suite before review packaging — 463 passed, 2 skipped, 3 expected failures and 14 warnings. The stale demo-seed prototype lacked its model dependencies. The Windows integration needs a private launcher session. These were the two skips.
- Separate Windows integration — passed using the protected 1.0.1 package, RamosoloScan SID and session-bound pipe, isolated PostgreSQL 17.12 and real ClamAV 1.4.7. Only synthetic PDF bytes were used. The automated count excludes this run.
- Positive detection is unverified. Defender intercepted EICAR before ClamAV. Keep Defender enabled.
- Review packaging changed interpreter defaults and Linux test imports after the real run. Use the project virtual environment with the PDF dependencies installed, or supply its path with `-Python`. Linux automation cannot attest to Windows process isolation.

The first clean run returned exit 0 but failed closed. Splitting once at colon-space left two alignment spaces before the final timestamp. The anchored End Date pattern now permits precisely zero or two remaining ASCII spaces. The regression test `test_windows_147_aligned_end_date` reproduces the Windows CRLF report and rejects two or four total spaces, tab padding, malformed dates and extra warnings. The ordinary single-space fixture still passes. See the [package manifest and rollback procedure](../runtime-package/README.md).

## Run the local Windows rehearsal

From the pilot checkout, run the following in an ordinary PowerShell 7 operator session with the protected package 1.0.1 already installed.

~~~powershell
& ./verification/run_synthetic_clamav.ps1
~~~

Enter the RamosoloScan password only at the private prompt. Leave the Python window open until the launcher finishes. The launcher uses the project virtual environment, its PDFium dependencies and PostgreSQL 17.12 binaries under .pilot/pgsql/bin. The separate scanner runs as RamosoloScan using isolated Python. It checks both installed hashes before loading the protected modules. The server verifies the pipe peer SID and session. Both processes must succeed. A normal scanner exit can precede pytest teardown.

## Local verification on 21 December 2026

The real ClamAV 1.4.7 scan of a synthetic PDF passed on isolated PostgreSQL 17.12. Version 1.0.1 accepts the observed three spaces after the End Date colon as well as the prior single space. All other report checks remain in place. Interruption (-2), timeout (-1) and size limit (1) returned errors with cleanup. The ordinary scan (0) returned clean with cleanup. The document remained unreleased pending clinical approval. Reviewer preview succeeded and patient download remained blocked. The disposable cluster stops after the test. No hosted upload or clinical release was exercised.

## Earlier standalone checks (historical)

- Signed ClamAV 1.4.7 x64 package extracted after GPG GOODSIG and VALIDSIG.
- FreshClam succeeded under RamosoloUpdate.
- Real signature files: main 63, daily 28218, bytecode 339. Daily build age at test time was about 10.5 hours.
- Standalone real harmless PDF: exit 0, one scanned file, clean summary.
- Standalone timeout and Job Object kill tests: child terminated and scratch cleaned.
- Real EICAR: Defender intercepted the test file before ClamAV. ClamAV positive detection remains inconclusive.


## Cleanup

The launcher waits for normal exit and test teardown. Confirm no rehearsal clamscan process remains. Retain the protected runtime, signatures and rollback copy. Keep Defender enabled and hosted intake blocked.
