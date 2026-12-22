function New-SyntheticBackup {
    param([string]$Fixture,[string]$BackupRoot,[string]$ExpectedSha,[long]$ExpectedSize,
          [string]$PolicySha,[string]$Candidate,[string]$ObjectKey,
          [scriptblock]$AfterCopy={},[scriptblock]$AfterManifest={})
    $target=Join-Path $BackupRoot ('ramosolo-synthetic-'+$ExpectedSha.Substring(0,16))
    $partial=$target+'.partial'
    if(Test-Path -LiteralPath $target){throw 'backup_target_exists'}
    if(Test-Path -LiteralPath $partial){throw 'partial_target_exists'}
    $createdPartial=$false
    try {
        New-Item -ItemType Directory -Path $partial | Out-Null
        $createdPartial=$true
        Copy-Item -LiteralPath $Fixture -Destination (Join-Path $partial 'synthetic.pdf')
        & $AfterCopy $partial
        $file=Join-Path $partial 'synthetic.pdf'
        if((Get-Item -LiteralPath $file).Length -ne $ExpectedSize -or (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant() -ne $ExpectedSha){throw 'backup_readback_mismatch'}
        $manifest=[ordered]@{schema=1;candidate=$Candidate;policy_sha256=$PolicySha;object_key=$ObjectKey;size=$ExpectedSize;mime='application/pdf';sha256=$ExpectedSha;encryption='operator-confirmed-mounted-VeraCrypt-container'}
        $manifestPath=Join-Path $partial 'manifest.json'
        $manifest|ConvertTo-Json -Depth 4|Set-Content -LiteralPath $manifestPath -Encoding utf8NoBOM
        & $AfterManifest $manifestPath
        $read=Get-Content -LiteralPath $manifestPath -Raw|ConvertFrom-Json
        if($read.schema -ne 1 -or $read.candidate -ne $Candidate -or $read.policy_sha256 -ne $PolicySha -or $read.object_key -ne $ObjectKey -or $read.size -ne $ExpectedSize -or $read.mime -ne 'application/pdf' -or $read.sha256 -ne $ExpectedSha -or $read.encryption -ne 'operator-confirmed-mounted-VeraCrypt-container'){throw 'backup_manifest_incomplete'}
        Move-Item -LiteralPath $partial -Destination $target
        return $target
    } catch {
        if($createdPartial -and (Test-Path -LiteralPath $partial)){Remove-Item -LiteralPath $partial -Recurse -Force}
        throw
    }
}
