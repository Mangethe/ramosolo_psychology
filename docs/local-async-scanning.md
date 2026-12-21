# Local asynchronous scanning exercise

Base commit 26c308d71fd469d15948892c23d33e45ef6a3ef7. Use manufactured PDF fixtures only. No clinical, legal or production readiness is implied.

See the [PostgreSQL 17.12 queue rehearsal](postgres-scan-rehearsal.md) for the durable path. The SQLite results below describe the earlier local pilot.

## Run the local checks

Use a fresh local checkout outside all synchronised or redirected folders. The existing Python environment needs the pinned project dependencies and pytest. On this workstation the pinned PDFium dependency already exists separately. From the isolated checkout in PowerShell run

~~~powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONPATH='C:\Temp\pdf-pilot-deps'
New-Item -ItemType Directory -Force .pilot | Out-Null
$env:TMPDIR=$env:TEMP=$env:TMP=(Resolve-Path .pilot).Path
$env:PYTEST_ADDOPTS='-p no:cacheprovider --tb=short'
python -m pytest -q tests/test_pilot_queue.py tests/test_patient_overview_release.py
python -m pytest -q
~~~

Keep external database and hosted integration test settings unset. Never supply live storage, database or worker credentials. The harness creates its own ephemeral workers, in-memory SQLite tables and memory object store. No daemon survives test exit. The normal Flask factory registers no pilot routes. Production, staging and Render upload guards remain in place.

## Implemented local behaviour

The existing scoped reviewer POST requests a scan. The test fixture explicitly installs the queue before the first request and registers known synthetic SHA-256 hashes. The regular synchronous callback remains the default. Patient submissions cannot claim jobs. Until a clean verdict, staff and patients cannot preview or download bytes. A clean result allows scoped reviewer preview. Approval and patient release remain separate authorised form posts. A blocked verdict cannot approve a file.

The worker only makes outbound POST calls through a Flask test client. No HTTP listener, internet request, background polling task or service is created. Machine requests require JSON and a random 256-bit opaque bearer credential parsed by Werkzeug. Cookies are refused. The machine endpoint alone is exempt from form CSRF. No signing protocol is used. Only the credential digest is stored. Local operator functions provision a medical institution worker or rotate or revoke its credential. Rotation increments its generation. Old leases cannot be used with either credential. Revocation is terminal. Existing leases age out before reassignment.

Claim, fetch and result authenticate inside a SQLite write transaction. A process lock protects the test app's shared in-memory connection between worker operations. One active job per worker, one job per document. All lease operations bind worker generation, institution, document ID, version, checksum and random lease. Fetch and result recheck stored bytes. A newer stored version invalidates earlier work. A matching repeat result during the original lease returns 204 without a second mutation. Conflicts, expired leases and superseded versions fail. No general patient search, bucket listing or review operation is exposed to the worker.

The five-minute lease has no heartbeat. A paused worker loses its claim. The next claim reaps expired leases and schedules retries from expiry. Explicit errors schedule from receipt. Delays are 1, 5, 15, 60 and 240 minutes. After six attempts the job remains exhausted and inaccessible. Investigate before any manual recovery. No automatic reset. Missing or future signature timestamps and ages over 24 hours prevent scanning. The server independently checks the reported timestamp for clean or blocked verdicts. The test double supplies timestamps and deterministic verdicts. This does not verify a signature database or prove a worker is honest.

One explicit run performs at most six polls with one job at a time. The delay resets to 60 seconds on success and doubles on idle or failure to 900 seconds. One immediate retry of the same result is allowed after a transport exception. Authentication denial stops the loop. No sleep prevention or keepalive. The simulated transport has no real cold start. Schedule finite sessions on operator demand or resume only after reviewing the Render usage budget.

## Plaintext and cleanup inventory

| Location | Exposure and control |
|---|---|
| Test process, Flask client and memory storage | Multipart bodies, PDF buffers, response bytes, decrypted scanner input, keys and verdicts exist in RAM. Python does not guarantee zeroisation. No persistent document database. |
| PDF validation and preview subprocess | Standard input and output pipes, parser and renderer memory contain original or derived content. The existing upload parser runs before scanning. Treat this as a separate untrusted parser boundary before considering real files. |
| Worker spool under pytest temporary directory | TemporaryFile receives only Fernet ciphertext with a fresh memory-only key per attempt. Context exit closes and deletes the file on normal return, exceptions and tested interruption. No persistent key or plaintext fallback. Hard power loss, filesystem recovery and secure erasure were not tested. Inspect orphaned files before restarting a future worker. |
| Process TEMP, TMP, Python tempfile fallback and current directory | Werkzeug may spool multipart uploads over its memory threshold. Libraries, pytest capture, failure reports and subprocesses may use these paths. Run only in a dedicated nonsynced checkout with TMPDIR, TEMP and TMP pointing into its private scratch directory. Check effective tempfile.gettempdir() and fail closed if redirected. Use only small synthetic fixtures. |
| Future scanner working directory, configured TemporaryDirectory, archive extraction, unpacking, stream buffers, quarantine, evidence copies, updater staging, debug output and stdout/stderr redirects | No ClamAV runs here. Exact paths depend on binary and account. Require a dedicated encrypted, ACL-restricted nonsynced volume and explicit scratch path. Avoid preserve-temp, copy/move, sample submission and verbose content logs. Check account profile temp and Windows Temp fallbacks. Verify effective paths with file tracing on success, detection, timeout, process death and reboot before use. |
| Windows user-mode crashes | Check %LOCALAPPDATA%\CrashDumps, per-executable and global WER LocalDumps DumpFolder overrides, service profiles under %WINDIR%\ServiceProfiles or %WINDIR%\System32\config\systemprofile, and custom debugger or diagnostic dump destinations. |
| Error reporting and system memory | Inspect %ProgramData%\Microsoft\Windows\WER and %LOCALAPPDATA%\Microsoft\Windows\WER including Temp, ReportQueue and ReportArchive. Also consider %WINDIR%\MEMORY.DMP, %WINDIR%\Minidump, LiveKernelReports, configured dump paths, pagefile.sys, swapfile.sys and hiberfil.sys on every relevant volume. Dumps can contain both data and encryption keys. |
| Other software | Review antivirus quarantine and cloud submission, endpoint telemetry, event logs, backups, shadow copies, indexing, sync roots and junctions. A future browser or proxy may cache or spool responses and downloads. No browser or proxy is used by this test worker. |

The table identifies potential locations, without asserting these features are enabled. Windows and third-party paths are configurable. No machine-wide trace or crash inspection was performed. Before any future installation, account for every observed write and any remote reporting. Do not delete diagnostic evidence or weaken endpoint protection as part of this exercise.

## Private Windows encryption check

1. On the laptop open Settings, then Privacy & security, then Device encryption. Read the status only. Leave the switch untouched.
2. If the page is unavailable or unclear, an authorised administrator can privately run the following read-only command in elevated PowerShell for the system volume. Check other proposed scratch and paging volumes separately.

   ~~~powershell
   Get-BitLockerVolume -MountPoint $env:SystemDrive | Select-Object VolumeStatus,ProtectionStatus,EncryptionPercentage
   ~~~
3. Confirm FullyEncrypted, protection On and 100 percent. Treat missing, suspended, partial or unavailable status as unverified. Record only the pass or unresolved decision privately. Never share keys, screenshots, identifiers or full command output. No recovery key is needed.

See [Device encryption in Windows](https://support.microsoft.com/en-us/windows/security/encryption/device-encryption-in-windows) and [Windows user-mode dump locations](https://learn.microsoft.com/en-us/windows/win32/wer/collecting-user-mode-dumps).

## Proposed next gates

- Decide whether to use a supported stable Windows build, restricted local account and encrypted scratch volume. Review crash reporting and logout, sleep and restart cleanup.
- Select and validate a private scanner build, local streaming interface, update source, engine limits, strict wall timeout shorter than the lease, signature authenticity and fail-closed handling of incomplete scans. Verify stale definitions and service outages independently.
- Before any network trial design short-lived worker credentials, protected credential storage, TLS verification, redirect refusal, bounded connection/read timeouts, 429 and Retry-After handling, and controlled resume scheduling. Test cold starts without periodic keepalive traffic.
- Review the rehearsed PostgreSQL draft, concurrent review and replacement races, audit and retention, recovery of exhausted jobs, storage permissions and multi-process load. The SQLite test lock is local only. No hosted migration or deployment is included.

## Local verification on 21 December 2026

The full suite returned 425 passed, 1 skipped, 3 expected failures and 14 SQLite datetime adapter warnings. The dedicated pilot suite passed all 13 tests, including a rerun with all three temporary path variables set to the checkout scratch directory. The original run resolved Python temporary storage to C:\Temp. Both locations were outside OneDrive. The tests used existing Python dependencies and the existing PDFium 5.15.2 directory.

The tests simulate lease time, outages and lost acknowledgements. They exercise two concurrent claimants, credential invalidation, scope and checksum failures, stale definitions, replacement and replay, retry limits, browser isolation, staged access and exception cleanup. They do not suspend the machine or inject actual malware. No live network, power-loss recovery, hosted database, real scanner or encryption status was verified.
