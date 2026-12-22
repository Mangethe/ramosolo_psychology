param(
    [string]$Repository = (Split-Path -Parent $PSScriptRoot),
    [string]$Python = (Join-Path $Repository '.venv/Scripts/python.exe'),
    [string]$PostgresBin = (Join-Path $Repository '.pilot/pgsql/bin'),
    [string]$RuntimePackage = (Join-Path $Repository 'runtime-package/1.0.1'),
    [string]$PdfDependencies,
    [int]$DeadlineSeconds = 600
)
$ErrorActionPreference = 'Stop'
$runtime = 'C:\ProgramData\RamosoloScanPilot\engine\local-adapter\clamav_runtime.py'
$scratch = 'C:\ProgramData\RamosoloScanPilot\scan-tmp'
$package = $RuntimePackage
$session = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(16)).ToLowerInvariant()
$sid = ([Security.Principal.NTAccount]::new("$env:COMPUTERNAME\RamosoloScan")).Translate([Security.Principal.SecurityIdentifier]).Value
if (!(Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'launcher_python_missing' }


$postgresExe = Join-Path $postgresBin 'postgres.exe'
if (!(Test-Path -LiteralPath (Join-Path $postgresBin 'initdb.exe') -PathType Leaf) -or !(Test-Path -LiteralPath $postgresExe -PathType Leaf)) {
    throw 'isolated_postgres_17_12_binary_missing'
}
$postgresVersion = (& $postgresExe --version 2>$null | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $postgresVersion -notmatch '\b17\.12\b') { throw 'isolated_postgres_version_mismatch' }
$manifest = Get-Content -LiteralPath (Join-Path $package 'manifest.json') -Raw | ConvertFrom-Json
foreach ($name in @('clamav_runtime.py', 'clamav_adapter.py')) {
    $actual = (Get-FileHash -LiteralPath (Join-Path $package $name) -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -cne $manifest.files.PSObject.Properties[$name].Value) { throw 'protected_package_hash_mismatch' }
}

# Environment is inherited only by this pytest child. No session value is logged.
$psi = [Diagnostics.ProcessStartInfo]::new()
$psi.FileName = $Python
$psi.WorkingDirectory = $Repository
$psi.UseShellExecute = $false
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.ArgumentList.Add('-m')
$psi.ArgumentList.Add('pytest')
$psi.ArgumentList.Add('-q')
$psi.ArgumentList.Add('-s')
$psi.ArgumentList.Add('--tb=short')
$psi.ArgumentList.Add('tests/test_windows_clamav.py')
$psi.Environment['RAMOSOLO_CLAM_SESSION'] = $session
$psi.Environment['RAMOSOLO_CLAM_SID'] = $sid
$psi.Environment['PYTHONPATH'] = "$Repository;$Repository\tests"
if ($PdfDependencies) {
    $psi.Environment['PYTHONPATH'] += ";" + (Resolve-Path -LiteralPath $PdfDependencies).Path
}
$psi.Environment['PYTHON_DOTENV_DISABLED'] = '1'
$psi.Environment['RAMOSOLO_POSTGRES_BIN'] = $postgresBin
$psi.Environment['RAMOSOLO_POSTGRES_MAJOR'] = '17'
$psi.Environment['RAMOSOLO_SCAN_REQUIRE_1712'] = '1'
$psi.Environment['RAMOSOLO_WORKER_DIAGNOSTICS'] = '1'
$psi.Environment['TEMP'] = 'C:\Temp'
$psi.Environment['TMP'] = 'C:\Temp'
$psi.Environment['TMPDIR'] = 'C:\Temp'
$test = [Diagnostics.Process]::new()
$test.StartInfo = $psi
$scanner = $null
try {
    $credential = Get-Credential -UserName "$env:COMPUTERNAME\RamosoloScan" -Message 'Enter the existing RamosoloScan password privately'
    if ($null -eq $credential) { throw 'restricted_credential_prompt_cancelled' }
    if ($credential.UserName -ine "$env:COMPUTERNAME\RamosoloScan") {throw "unexpected_account"}
    $code="import sys,os,ctypes,hashlib,pathlib,runpy;u=ctypes.create_unicode_buffer(257);ctypes.windll.advapi32.GetUserNameW(u,ctypes.byref(ctypes.c_ulong(257))) and u.value=='RamosoloScan' and not ctypes.windll.shell32.IsUserAnAdmin() or sys.exit(31);os.chdir(r'$scratch');os.environ.update(TMP=os.getcwd(),TEMP=os.getcwd(),TMPDIR=os.getcwd());sys.argv.pop(0);p=pathlib.Path(sys.argv[0]);d=p.parent;all(f.resolve()==f and hashlib.sha256(f.read_bytes()).hexdigest()==h for f,h in [(p,'5f522a7f01280d3173699a9fd6ead51419e622482715a56c578b2245ef08c182'),(d/'clamav_adapter.py','cbe4129dbcc31e2f5754ee2100b2a72b51eb976df39defe18f6e5a2773112c05')]) or sys.exit(32);sys.path.insert(0,str(d));runpy.run_path(str(p),run_name='__main__')"
    $launch=[Diagnostics.ProcessStartInfo]::new()
    $launch.FileName='C:\Python314\python.exe'
    $launch.WorkingDirectory='C:\Python314'
    $launch.UseShellExecute=$false
    $launch.LoadUserProfile=$true
    $launch.UserName='RamosoloScan'
    $launch.Domain=$env:COMPUTERNAME
    $launch.Password=$credential.Password
    foreach($arg in @('-I','-S','-B','-c',$code,$runtime,$session)){ $launch.ArgumentList.Add($arg) }
    if(($launch.ArgumentList -join ' ').Length + 30 -ge 1024){throw 'command_too_long'}
    $scanner=[Diagnostics.Process]::Start($launch)
    $launch.Password=$null
$psi.Environment['RAMOSOLO_STOP_AT_REVIEW']='1'
$null = $test.Start()
$stdoutTask = $test.StandardOutput.ReadToEndAsync()
$stderrTask = $test.StandardError.ReadToEndAsync()
    $watch = [Diagnostics.Stopwatch]::StartNew()
    while ($watch.Elapsed.TotalSeconds -lt $DeadlineSeconds) {
        $test.Refresh(); $scanner.Refresh()
        if ($test.HasExited) {
            if ($null -ne $scanner -and !$scanner.HasExited) {
                try { $scanner.WaitForExit(5000) | Out-Null } catch {}
                $scanner.Refresh()
                if (!$scanner.HasExited) { try { $scanner.Kill($true); $null=$scanner.WaitForExit(5000) } catch {} }
            }
            $output = $stdoutTask.GetAwaiter().GetResult() + "`n" + $stderrTask.GetAwaiter().GetResult()
            $events = @([regex]::Matches($output, '(?m)^pilot-event (startup|pipe|budget|signatures|claim|decode|fetch|checksum|heartbeat|spool|scan|result|cleanup|complete) (started|ok|response_format|timeout|dns|tls|permission|eof|io|unexpected|window|unavailable|http|invalid|scanner_error|limit|blocked|cleanup_failed) (-|-?[0-9]{1,3})$'))
            $last = if ($events.Count) { $events[-1].Groups } else { $null }
            $failureCategory = if ($test.ExitCode -eq 0) { 'ok' } elseif ($null -ne $last -and $last[2].Value -notin @('started','ok')) { $last[2].Value } else { 'test_failure' }
            $failureStage = if ($null -ne $last) { $last[1].Value } else { 'startup' }
            "worker_stage=$failureStage;exit_code=$($test.ExitCode);error_category=$failureCategory;elapsed_ms=$([int]$watch.Elapsed.TotalMilliseconds)"
            if ($test.ExitCode -ne 0) {
                foreach($m in [regex]::Matches($output, "(?:test_windows_clamav|clamav_adapter|pilot_pipe|pilot_worker|test_independent_postgres)\.py:\d+|Isolated scan rehearsal server_version_num \d+")) { $m.Value }
                $output -split "`r?`n" | Where-Object {
                    $_ -match '^(interrupt|timeout|limit|scan) (ClamAV |None )' -or
                    $_ -match '^FAILED tests/test_windows_clamav\.py::test_real_adapter' -or
                    $_ -match '^=+ .* (failed|error) .* =+$'
                }
                throw 'focused_test_failed;see_sanitised_lines_above'
            }
            if (!$scanner.HasExited -or $scanner.ExitCode -ne 0) {throw "scanner_exit_unverified"}
            if ($output -match '(?i)\bskipped\b' -or $output -notmatch '\b1 passed\b') { throw 'focused_test_not_confirmed_or_skipped' }
            $output -split "`r?`n" | Where-Object { $_ -match '^Isolated scan rehearsal server_version_num ' -or $_ -match '^(interrupt|timeout|limit|scan) (ClamAV |None )' }
            'restricted_runtime_identity=RamosoloScan;sid_verified=true;pipe_session_verified=true'
            'focused_test_passed;postgresql_17_12_verified;worker_loopback_https=true'
            exit 0
        }
        if ($scanner.HasExited -and $scanner.ExitCode -ne 0) { throw "restricted_exit_$($scanner.ExitCode)" }
        Start-Sleep -Milliseconds 100
    }
    throw 'launcher_deadline_expired'
}
catch {
    if ($null -ne $stdoutTask -and !$test.HasExited) { try { $test.Kill($true); $null=$test.WaitForExit(5000) } catch {} }
    if ($null -ne $scanner -and !$scanner.HasExited) { try { $scanner.Kill($true); $null=$scanner.WaitForExit(5000) } catch {} }
    throw
}
finally {
    if ($null -ne $credential) { $credential = $null }
}
