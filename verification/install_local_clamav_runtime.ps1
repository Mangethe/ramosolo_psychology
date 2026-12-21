param(
    [string]$Package = (Join-Path (Split-Path -Parent $PSScriptRoot) 'runtime-package\1.0.1'),
    [string]$RollbackPath
)
$ErrorActionPreference = 'Stop'
$root = 'C:\ProgramData\RamosoloScanPilot'
$target = Join-Path $root 'engine\local-adapter'

function Write-ExistingFile([string]$Path, [byte[]]$Bytes) {
    $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try { $stream.SetLength(0); $stream.Write($Bytes, 0, $Bytes.Length); $stream.Flush($true) }
    finally { $stream.Dispose() }
}
function HashBytes([byte[]]$Bytes) {
    [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($Bytes)).ToLowerInvariant()
}

if (!(Test-Path -LiteralPath $target -PathType Container)) { throw 'protected_target_missing' }
if ($RollbackPath) {
    $saved = Get-Content -LiteralPath (Join-Path $RollbackPath 'rollback.json') -Raw | ConvertFrom-Json
    foreach ($entry in $saved.files) {
        $dest = Join-Path $target $entry.name
        if (!(Test-Path -LiteralPath $dest -PathType Leaf)) { throw 'rollback_target_missing' }
        $acl = (Get-Acl -LiteralPath $dest).Sddl
        if ($acl -cne $entry.sddl) { throw 'rollback_acl_changed' }
        $bytes = [IO.File]::ReadAllBytes((Join-Path $RollbackPath $entry.name))
        if ((HashBytes $bytes) -cne $entry.sha256) { throw 'rollback_backup_hash_mismatch' }
        Write-ExistingFile $dest $bytes
        if ((Get-Acl -LiteralPath $dest).Sddl -cne $entry.sddl) { throw 'rollback_acl_verification_failed' }
    }
    'rollback_complete'
    exit 0
}

$manifest = Get-Content -LiteralPath (Join-Path $Package 'manifest.json') -Raw | ConvertFrom-Json
if ($manifest.version -cne 'ramosolo-local-clamav-1.0.1') { throw 'package_version_mismatch' }
$names = @('clamav_runtime.py', 'clamav_adapter.py')
foreach ($name in $names) {
    $source = Join-Path $Package $name
    if (!(Test-Path -LiteralPath $source -PathType Leaf)) { throw 'package_file_missing' }
    if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash.ToLowerInvariant() -cne $manifest.files.PSObject.Properties[$name].Value) {
        throw 'package_hash_mismatch'
    }
    if (!(Test-Path -LiteralPath (Join-Path $target $name) -PathType Leaf)) { throw 'protected_file_missing' }
}
$backup = Join-Path $root ('rollback\' + $manifest.version + '-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ'))
New-Item -ItemType Directory -Path $backup -Force | Out-Null
$savedFiles = @()
foreach ($name in $names) {
    $dest = Join-Path $target $name
    $bytes = [IO.File]::ReadAllBytes($dest)
    [IO.File]::WriteAllBytes((Join-Path $backup $name), $bytes)
    $savedFiles += [pscustomobject]@{ name = $name; sha256 = (HashBytes $bytes); sddl = (Get-Acl -LiteralPath $dest).Sddl }
}
@{ version = $manifest.version; files = $savedFiles } |
    ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $backup 'rollback.json') -Encoding utf8
try {
    foreach ($name in $names) {
        $dest = Join-Path $target $name
        $beforeAcl = ($savedFiles | Where-Object { $_.name -ceq $name }).sddl
        Write-ExistingFile $dest ([IO.File]::ReadAllBytes((Join-Path $Package $name)))
        if ((Get-Acl -LiteralPath $dest).Sddl -cne $beforeAcl) { throw 'install_acl_verification_failed' }
        if ((Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash.ToLowerInvariant() -cne $manifest.files.PSObject.Properties[$name].Value) {
            throw 'installed_hash_mismatch'
        }
    }
}
catch {
    foreach ($entry in $savedFiles) {
        $dest = Join-Path $target $entry.name
        if ((Get-Acl -LiteralPath $dest).Sddl -ceq $entry.sddl) {
            Write-ExistingFile $dest ([IO.File]::ReadAllBytes((Join-Path $backup $entry.name)))
        }
    }
    throw
}
"install_complete;rollback=$backup"
