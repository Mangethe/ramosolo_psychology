Set-StrictMode -Version Latest

# Adapter contract: one scriptblock call per operation, returning exactly one result.
# InspectTarget returns project, dispatch_active and conflicts. CreateResource must be
# create-only and return id/kind/project/run_id, or created=false/no_mutation=true.
# InspectResource returns identity, expected_state, absent and (for bucket) empty.
# DeleteObjectBytes must use Storage API; DeleteResource accepts only the recorded
# worker/job/document/bucket identity. Audit/history operations are intentionally absent.

$script:StagingProject = 'bxymcfepyqoxenysayoo'
$script:StagingBucket = 'ramosolo-scan-synthetic'
$script:StagingObject = 'quarantine/528e20e30856d0cf09f45359851a0ad5'
$script:StagingSha = '528e20e30856d0cf09f45359851a0ad552dc8a6f88b92d477366135c2e87711e'
$script:StagingSize = 5012

function Protect-StagingRunManifest {
    param([Parameter(Mandatory)][string]$Path)
    if(!$IsWindows){
        [IO.File]::SetUnixFileMode($Path,[IO.UnixFileMode]::UserRead -bor [IO.UnixFileMode]::UserWrite)
        return
    }
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent().Name
    $acl=Get-Acl -LiteralPath $Path
    $acl.SetAccessRuleProtection($true,$false)
    foreach($rule in @($acl.Access)){[void]$acl.RemoveAccessRuleAll($rule)}
    $rule=[Security.AccessControl.FileSystemAccessRule]::new($identity,'FullControl','Allow')
    [void]$acl.AddAccessRule($rule)
    Set-Acl -LiteralPath $Path -AclObject $acl
}

function Save-StagingRunManifest {
    param([Parameter(Mandatory)][string]$Path,[Parameter(Mandatory)]$Manifest,[switch]$Create)
    if($Manifest -is [System.Collections.IDictionary]){$Manifest.Remove('integrity_sha256')}else{$Manifest.PSObject.Properties.Remove('integrity_sha256')}
    $canonical=$Manifest|ConvertTo-Json -Depth 12 -Compress
    $seal=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($canonical))).ToLowerInvariant()
    if($Manifest -is [System.Collections.IDictionary]){$Manifest['integrity_sha256']=$seal}else{$Manifest|Add-Member -NotePropertyName integrity_sha256 -NotePropertyValue $seal -Force}
    $json=$Manifest|ConvertTo-Json -Depth 12
    if($Create){
        $stream=[IO.File]::Open($Path,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
        try{$bytes=[Text.UTF8Encoding]::new($false).GetBytes($json);$stream.Write($bytes,0,$bytes.Length)}finally{$stream.Dispose()}
    } else {
        $temp=$Path+'.'+[guid]::NewGuid().ToString('N')+'.tmp'
        try{[IO.File]::WriteAllText($temp,$json,[Text.UTF8Encoding]::new($false));Move-Item -LiteralPath $temp -Destination $Path -Force}
        finally{if(Test-Path -LiteralPath $temp){Remove-Item -LiteralPath $temp -Force}}
    }
    Protect-StagingRunManifest -Path $Path
}

function Invoke-StagingService {
    param([Parameter(Mandatory)][scriptblock]$Service,[Parameter(Mandatory)][string]$Operation,[Parameter(Mandatory)]$Request)
    $result=@(& $Service $Operation $Request)
    if($result.Count -ne 1 -or $null -eq $result[0]){throw 'service_adapter_invalid_response'}
    return $result[0]
}

function Test-StagingStateIncludes {
    param([Parameter(Mandatory)]$Expected,[Parameter(Mandatory)]$Actual)
    foreach($name in $Expected.Keys){
        if($Actual -is [System.Collections.IDictionary]){
            if(!$Actual.Contains($name)){return $false}
            $value=$Actual[$name]
        }else{
            $property=$Actual.PSObject.Properties[[string]$name]
            if($null -eq $property){return $false}
            $value=$property.Value
        }
        if((ConvertTo-Json -Compress -Depth 8 $value) -ne (ConvertTo-Json -Compress -Depth 8 $Expected[$name])){return $false}
    }
    return $true
}

function Assert-StagingVerifiedInputs {
    param([Parameter(Mandatory)][string]$BackupManifest,[Parameter(Mandatory)][string]$ArtifactManifest)
    if(!(Test-Path -LiteralPath $BackupManifest -PathType Leaf)){throw 'verified_backup_manifest_required'}
    if(!(Test-Path -LiteralPath $ArtifactManifest -PathType Leaf)){throw 'reviewed_artifact_manifest_required'}
    $backup=Get-Content -LiteralPath $BackupManifest -Raw|ConvertFrom-Json
    if($backup.schema -ne 1 -or $backup.size -ne $script:StagingSize -or $backup.sha256 -ne $script:StagingSha -or $backup.mime -ne 'application/pdf' -or $backup.object_key -ne $script:StagingObject -or $backup.candidate -ne 'ce28d23b37c133110f65e27b1b456d52c0dbc2e5' -or $backup.encryption -ne 'operator-confirmed-mounted-VeraCrypt-container'){throw 'verified_backup_manifest_mismatch'}
    $backupFile=Join-Path (Split-Path -Parent $BackupManifest) 'synthetic.pdf'
    if(!(Test-Path -LiteralPath $backupFile -PathType Leaf) -or (Get-Item -LiteralPath $backupFile).Length -ne $script:StagingSize -or (Get-FileHash -LiteralPath $backupFile -Algorithm SHA256).Hash.ToLowerInvariant() -ne $script:StagingSha){throw 'verified_backup_bytes_mismatch'}
    $review=Get-Content -LiteralPath $ArtifactManifest -Raw|ConvertFrom-Json
    if(@($review.files).Count -lt 1){throw 'reviewed_artifact_manifest_incomplete'}
    foreach($entry in $review.files){if(!$entry.path -or !$entry.sha256 -or !(Test-Path -LiteralPath $entry.path -PathType Leaf) -or (Get-FileHash -LiteralPath $entry.path -Algorithm SHA256).Hash.ToLowerInvariant() -ne $entry.sha256.ToLowerInvariant()){throw 'reviewed_artifact_hash_mismatch'}}
    return [pscustomobject]@{Backup=$backup;ArtifactCount=@($review.files).Count}
}

function Invoke-StagingPrepare {
    param([Parameter(Mandatory)][scriptblock]$Service,[Parameter(Mandatory)][string]$RunManifestPath,
          [Parameter(Mandatory)][string]$BackupManifest,[Parameter(Mandatory)][string]$ArtifactManifest)
    $verified=Assert-StagingVerifiedInputs -BackupManifest $BackupManifest -ArtifactManifest $ArtifactManifest
    $runId=[guid]::NewGuid().ToString('D')
    $inspection=Invoke-StagingService $Service 'InspectTarget' ([ordered]@{project=$script:StagingProject;run_id=$runId})
    if($inspection.project -ne $script:StagingProject){throw 'service_wrong_target'}
    if($inspection.dispatch_active){throw 'dispatch_active'}
    if(@($inspection.conflicts).Count -gt 0){throw 'preexisting_or_conflicting_resource'}
    $manifest=[ordered]@{schema=1;run_id=$runId;project=$script:StagingProject;bucket=$script:StagingBucket;object_key=$script:StagingObject;status='preparing';pending_kind=$null;backup_sha256=$verified.Backup.sha256;backup_size=$verified.Backup.size;artifact_count=$verified.ArtifactCount;resources=@()}
    Save-StagingRunManifest -Path $RunManifestPath -Manifest $manifest -Create
    $resources=@(
        [ordered]@{kind='bucket';expected_state=[ordered]@{public=$false;mime='application/pdf';max_bytes=2097152}},
        [ordered]@{kind='object';expected_state=[ordered]@{bucket=$script:StagingBucket;key=$script:StagingObject;sha256=$script:StagingSha;size=$script:StagingSize;mime='application/pdf';overwrite=$false}},
        [ordered]@{kind='document';expected_state=[ordered]@{status='pending';candidate='ce28d23b37c133110f65e27b1b456d52c0dbc2e5';object_key=$script:StagingObject;sha256=$script:StagingSha;size=$script:StagingSize;mime='application/pdf'}},
        [ordered]@{kind='job';expected_state=[ordered]@{status='pending';object_key=$script:StagingObject}},
        [ordered]@{kind='worker';expected_state=[ordered]@{enabled=$false;dispatch='disabled'}}
    )
    foreach($resource in $resources){
        $manifest.pending_kind=$resource.kind
        Save-StagingRunManifest -Path $RunManifestPath -Manifest $manifest
        if($resource.kind -eq 'job'){$resource.expected_state.document_id=(@($manifest.resources|Where-Object{$_.kind -eq 'document'})[0].id)}
        if($resource.kind -eq 'worker'){$resource.expected_state.job_id=(@($manifest.resources|Where-Object{$_.kind -eq 'job'})[0].id)}
        $request=[ordered]@{project=$script:StagingProject;run_id=$runId;kind=$resource.kind;expected_state=$resource.expected_state;backup_manifest=$BackupManifest;created_resources=@($manifest.resources)}
        $created=Invoke-StagingService $Service 'CreateResource' $request
        if($created -is [System.Collections.IDictionary]){
            $hasCreationMarkers=$created.Contains('created') -and $created.Contains('no_mutation')
            $wasCreated=if($hasCreationMarkers){$created['created']}else{$true}
            $noMutation=if($hasCreationMarkers){$created['no_mutation']}else{$false}
        }else{
            $createdMarker=$created.PSObject.Properties['created']
            $noMutationMarker=$created.PSObject.Properties['no_mutation']
            $hasCreationMarkers=$null -ne $createdMarker -and $null -ne $noMutationMarker
            $wasCreated=if($hasCreationMarkers){$createdMarker.Value}else{$true}
            $noMutation=if($hasCreationMarkers){$noMutationMarker.Value}else{$false}
        }
        if($hasCreationMarkers -and !$wasCreated -and $noMutation -eq $true){
            $manifest.pending_kind=$null
            $manifest.status='partial'
            Save-StagingRunManifest -Path $RunManifestPath -Manifest $manifest
            throw 'prepare_resource_creation_failed_without_mutation'
        }
        if(!$created.id -or $created.project -ne $script:StagingProject -or $created.run_id -ne $runId -or $created.kind -ne $resource.kind -or !(Test-StagingStateIncludes -Expected $resource.expected_state -Actual $created.expected_state)){throw 'service_created_resource_identity_mismatch'}
        $manifest.resources+=,[ordered]@{kind=$resource.kind;id=[string]$created.id;run_id=$runId;expected_state=$created.expected_state;status='created'}
        $manifest.pending_kind=$null
        Save-StagingRunManifest -Path $RunManifestPath -Manifest $manifest
    }
    $manifest.status='prepared'
    Save-StagingRunManifest -Path $RunManifestPath -Manifest $manifest
    return $RunManifestPath
}

function Invoke-StagingCleanup {
    param([Parameter(Mandatory)][scriptblock]$Service,[Parameter(Mandatory)][string]$RunManifestPath)
    if(!(Test-Path -LiteralPath $RunManifestPath -PathType Leaf)){throw 'run_manifest_missing'}
    try{$manifest=Get-Content -LiteralPath $RunManifestPath -Raw|ConvertFrom-Json}catch{throw 'run_manifest_corrupt'}
    if($manifest.schema -ne 1 -or $manifest.project -ne $script:StagingProject -or $manifest.bucket -ne $script:StagingBucket -or $manifest.object_key -ne $script:StagingObject -or !$manifest.run_id){throw 'run_manifest_wrong_target_or_tampered'}
    $providedSeal=[string]$manifest.integrity_sha256
    $manifest.PSObject.Properties.Remove('integrity_sha256')
    $canonical=$manifest|ConvertTo-Json -Depth 12 -Compress
    $actualSeal=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($canonical))).ToLowerInvariant()
    if(!$providedSeal -or $providedSeal -ne $actualSeal){throw 'run_manifest_integrity_mismatch'}
    if(@($manifest.resources|Where-Object{$_.kind -notin @('bucket','object','document','job','worker') -or $_.run_id -ne $manifest.run_id -or !$_.id}).Count -gt 0){throw 'run_manifest_resource_invalid'}
    if($manifest.pending_kind){throw 'run_manifest_has_uncertain_creation'}
    $inspection=Invoke-StagingService $Service 'InspectTarget' ([ordered]@{project=$script:StagingProject;run_id=$manifest.run_id})
    if($inspection.project -ne $script:StagingProject){throw 'service_wrong_target'}
    if($inspection.dispatch_active){throw 'dispatch_active'}
    $order=@('worker','job','document','object','bucket')
    foreach($kind in $order){
        foreach($resource in @($manifest.resources|Where-Object{$_.kind -eq $kind -and $_.status -ne 'deleted'})){
            $verify=Invoke-StagingService $Service 'InspectResource' ([ordered]@{project=$script:StagingProject;run_id=$manifest.run_id;kind=$resource.kind;id=$resource.id})
            if($verify.absent){if($resource.status -eq 'deleting'){$resource.status='deleted';Save-StagingRunManifest -Path $RunManifestPath -Manifest $manifest;continue};throw 'recorded_resource_missing_unexpectedly'}
            if($verify.project -ne $script:StagingProject -or $verify.run_id -ne $manifest.run_id -or $verify.kind -ne $resource.kind -or $verify.id -ne $resource.id -or (ConvertTo-Json -Compress -Depth 8 $verify.expected_state) -ne (ConvertTo-Json -Compress -Depth 8 $resource.expected_state)){throw 'recorded_resource_identity_or_state_mismatch'}
            if($kind -eq 'bucket' -and !$verify.empty){throw 'created_bucket_not_empty'}
            $resource.status='deleting';Save-StagingRunManifest -Path $RunManifestPath -Manifest $manifest
            if($kind -eq 'object'){$null=Invoke-StagingService $Service 'DeleteObjectBytes' ([ordered]@{project=$script:StagingProject;run_id=$manifest.run_id;bucket=$script:StagingBucket;id=$resource.id;key=$script:StagingObject;api='storage'})}
            else{$null=Invoke-StagingService $Service 'DeleteResource' ([ordered]@{project=$script:StagingProject;run_id=$manifest.run_id;kind=$resource.kind;id=$resource.id;expected_state=$resource.expected_state;empty_only=($kind -eq 'bucket')})}
            $resource.status='deleted';Save-StagingRunManifest -Path $RunManifestPath -Manifest $manifest
        }
    }
    $manifest.status='cleaned'
    Save-StagingRunManifest -Path $RunManifestPath -Manifest $manifest
    return 'staging_cleanup=PASS'
}
