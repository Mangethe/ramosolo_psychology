param(
    [Parameter(Mandatory)][ValidateSet('preflight','dry-run','backup','prepare','activate','cleanup')][string]$Action,
    [string]$Fixture = 'C:\Temp\Ramosolo-Storage-Review\synthetic.pdf',
    [string]$Policy = (Join-Path (Split-Path -Parent $PSScriptRoot) 'docs\staging-reader-policies.psql'),
    [string]$ArtifactManifest = (Join-Path (Split-Path -Parent $PSScriptRoot) 'verification\staging-storage-artifacts.json'),
    [string]$BackupRoot,
    [switch]$OperatorConfirmedVeraCryptMounted
)
$ErrorActionPreference='Stop'
$backupCore=Join-Path $PSScriptRoot 'staging_backup_core.ps1'
if(!(Test-Path -LiteralPath $backupCore -PathType Leaf)){throw 'backup_core_missing'}
. $backupCore
$workflowCore=Join-Path $PSScriptRoot 'staging_storage_workflow.ps1'
if(!(Test-Path -LiteralPath $workflowCore -PathType Leaf)){throw 'storage_workflow_core_missing'}
. $workflowCore
$serviceAdapter=Join-Path $PSScriptRoot 'staging_service_adapter.ps1'
if(!(Test-Path -LiteralPath $serviceAdapter -PathType Leaf)){throw 'storage_service_adapter_missing'}
. $serviceAdapter
$bucket='ramosolo-scan-synthetic'; $project='bxymcfepyqoxenysayoo'
$size=5012; $sha='528e20e30856d0cf09f45359851a0ad552dc8a6f88b92d477366135c2e87711e'
function Get-VerifiedLocalInputs {
    if (!(Test-Path -LiteralPath $Fixture -PathType Leaf)) { throw 'fixture_missing' }
    $item=Get-Item -LiteralPath $Fixture
    if ($item.Length -ne $size -or (Get-FileHash -LiteralPath $Fixture -Algorithm SHA256).Hash.ToLowerInvariant() -ne $sha) { throw 'fixture_integrity_mismatch' }
    if (!(Test-Path -LiteralPath $Policy -PathType Leaf)) { throw 'policy_template_missing' }
    $policyHash=(Get-FileHash -LiteralPath $Policy -Algorithm SHA256).Hash.ToLowerInvariant()
    if (!(Test-Path -LiteralPath $ArtifactManifest -PathType Leaf)) { throw 'artifact_manifest_missing' }
    $manifest=Get-Content -LiteralPath $ArtifactManifest -Raw | ConvertFrom-Json
    foreach($entry in $manifest.files){ if(!(Test-Path -LiteralPath $entry.path -PathType Leaf) -or (Get-FileHash -LiteralPath $entry.path -Algorithm SHA256).Hash.ToLowerInvariant() -ne $entry.sha256){throw 'reviewed_artifact_hash_mismatch'} }
    [pscustomobject]@{size=$item.Length;sha256=$sha;policy_sha256=$policyHash;artifact_count=@($manifest.files).Count}
}
$facts=Get-VerifiedLocalInputs
if($Action -eq 'preflight') { 'offline_preflight=PASS'; "fixture_bytes=$($facts.size);fixture_sha256=$($facts.sha256);policy_sha256=$($facts.policy_sha256);artifact_count=$($facts.artifact_count)"; exit 0 }
if($Action -eq 'dry-run') { 'hosted_calls=0'; "target_project=$project;bucket=$bucket;object_bytes=$size;object_sha256=$sha;policy_sha256=$($facts.policy_sha256)"; 'prepare_activate_cleanup=not_run'; exit 0 }
if($Action -eq 'backup') {
    if(!$OperatorConfirmedVeraCryptMounted) { throw 'operator_confirmation_required_veracrypt_container' }
    if(!$BackupRoot -or !(Test-Path -LiteralPath $BackupRoot -PathType Container)) { throw 'mounted_protected_backup_volume_required' }
    $drive=[IO.Path]::GetPathRoot((Resolve-Path -LiteralPath $BackupRoot).Path)
    if($drive -eq [IO.Path]::GetPathRoot((Resolve-Path -LiteralPath $Fixture).Path)) { throw 'backup_must_be_separate_volume' }
    $root=(Resolve-Path -LiteralPath $BackupRoot).Path
    $target=New-SyntheticBackup -Fixture $Fixture -BackupRoot $root -ExpectedSha $sha -ExpectedSize $size `
        -PolicySha $facts.policy_sha256 -Candidate 'ce28d23b37c133110f65e27b1b456d52c0dbc2e5' `
        -ObjectKey 'quarantine/528e20e30856d0cf09f45359851a0ad5'
    'protected_backup=PASS;encrypted_container=operator_mounted;key_material=separate;object_bytes=5012;checksum=match'
    exit 0
}
if($Action -eq 'activate'){throw 'activation_disabled'}
if($Action -in @('prepare','cleanup')){throw 'hosted_actions_locked_mocked_service_tests_only'}
throw 'hosted_execution_not_implemented_or_authorized'
