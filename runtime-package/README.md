# Ramosolo local ClamAV runtime package

Version `ramosolo-local-clamav-1.0.1` contains only the protected Python
entry point and its classifier/adapter module. The runtime uses CPython 3.14
x64 and Python standard-library modules; there are no third-party runtime
dependencies. `manifest.json` contains SHA-256 hashes for both code files.

| Protected file | SHA-256 |
| --- | --- |
| clamav_runtime.py | `5f522a7f01280d3173699a9fd6ead51419e622482715a56c578b2245ef08c182` |
| clamav_adapter.py | `cbe4129dbcc31e2f5754ee2100b2a72b51eb976df39defe18f6e5a2773112c05` |

These are byte hashes including CRLF and trailing blank lines. Git preserves the verified bytes. Compare against [the manifest](1.0.1/manifest.json) and the launcher pins before installation.

## Installation and rollback

Only the authorised installer may write the pre-existing protected files. Stop scanner sessions first. From the checkout root run `./verification/install_local_clamav_runtime.ps1` with the required operator permissions. Retain the protected rollback directory printed on success. The installer verifies both hashes, saves the original bytes and security descriptors, writes in place and checks hashes and ACLs. For a separately authorised rollback use the same installer with `-RollbackPath` and the recorded directory. Stop on any mismatch.

## Restricted launch

Use an ordinary operator session for [local verification](../docs/local-clamav-adapter.md). The scanner runs only as RamosoloScan with isolated Python, no site packages and a hash check before importing the protected files. The runtime checks its import origin. The server verifies the pipe peer SID and random session. Never put credentials in scripts, arguments or logs.
