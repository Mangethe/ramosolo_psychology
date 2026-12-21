param(
    [string]$Repository = (Split-Path -Parent $PSScriptRoot),
    [string]$Python = (Join-Path $Repository '.venv/Scripts/python.exe'),
    [int]$DeadlineSeconds = 600
)
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'run_synthetic_clamav.ps1') -Repository $Repository -Python $Python -DeadlineSeconds $DeadlineSeconds
exit $LASTEXITCODE
