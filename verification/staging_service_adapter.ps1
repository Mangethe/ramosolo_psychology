function Get-StagingOwnerStorageCredential {
    param([scriptblock]$CredentialReader)
    $target='Ramosolo/staging/bxymcfepyqoxenysayoo/storage-owner'
    if($CredentialReader){
        try{$value=& $CredentialReader $target}catch{throw 'protected_owner_storage_key_unavailable'}
    }else{
        if(-not ('RamosoloStorageCredentialManager' -as [type])){
            $null=Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class RamosoloStorageCredentialManager {
    [StructLayout(LayoutKind.Sequential)] struct CREDENTIAL {
        public UInt32 Flags, Type; public IntPtr TargetName, Comment; public Int64 LastWritten;
        public UInt32 CredentialBlobSize; public IntPtr CredentialBlob; public UInt32 Persist, AttributeCount;
        public IntPtr Attributes, TargetAlias, UserName;
    }
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern bool CredReadW(string target, UInt32 type, UInt32 flags, out IntPtr credential);
    [DllImport("advapi32.dll")] static extern void CredFree(IntPtr credential);
    public static string Read(string target) {
        IntPtr pointer;
        if (!CredReadW(target, 1, 0, out pointer)) return null;
        try {
            var item=(CREDENTIAL)Marshal.PtrToStructure(pointer, typeof(CREDENTIAL));
            if (item.CredentialBlobSize == 0 || item.CredentialBlobSize > 8192 || item.CredentialBlobSize % 2 != 0) return null;
            return Marshal.PtrToStringUni(item.CredentialBlob, (int)item.CredentialBlobSize / 2);
        } finally { CredFree(pointer); }
    }
}
'@
        }
        try{$value=[RamosoloStorageCredentialManager]::Read($target)}catch{throw 'protected_owner_storage_key_unavailable'}
    }
    if($value -isnot [string] -or !$value.StartsWith('sb_secret_', [StringComparison]::Ordinal) -or $value.Length -le 10){
        $value=$null
        throw 'owner_storage_secret_key_required'
    }
    return $value
}

function New-StagingProductionService {
    param([scriptblock]$ProtectedOwnerCredentialProvider = { Get-StagingOwnerStorageCredential },
          [Parameter(Mandatory)][string]$BindingManifest,
          [Parameter(Mandatory)][string]$ArtifactManifest,
          [string]$BridgeScriptPath)
    $adapterPath=if($BridgeScriptPath){(Resolve-Path -LiteralPath $BridgeScriptPath -ErrorAction Stop).Path}else{Join-Path $PSScriptRoot 'staging_service_adapter.py'}
    if(!(Test-Path -LiteralPath $adapterPath -PathType Leaf)){throw 'staging_service_adapter_missing'}
    $provider=$ProtectedOwnerCredentialProvider
    $binding=$BindingManifest
    $artifacts=$ArtifactManifest
    return {
        param($Operation,$Request)
        try{$credentialOutputs=@(& $provider)}catch{throw 'protected_owner_provider_failed'}
        if($credentialOutputs.Count -ne 1){$credentialOutputs=$null;throw 'protected_owner_credential_output_count_mismatch'}
        $credential=$credentialOutputs[0]
        $credentialOutputs=$null
        if($null -eq $credential -or $credential -isnot [string] -or [string]::IsNullOrEmpty($credential)){$credential=$null;throw 'protected_owner_credential_return_type_mismatch'}
        $key=$credential
        $credential=$null
        if(!$key.StartsWith('sb_secret_', [StringComparison]::Ordinal) -or $key.Length -le 10){$key=$null;throw 'owner_storage_key_type_mismatch'}
        $envelope=[ordered]@{operation=$Operation;request=$Request;binding_manifest=$binding;artifact_manifest=$artifacts;storage_key=$key}
        if($Operation -eq 'InspectTarget'){$envelope.diagnostic_mode='inspect_target'}
        $json=$envelope|ConvertTo-Json -Depth 14 -Compress
        $start=[Diagnostics.ProcessStartInfo]::new()
        $start.FileName='python'
        [void]$start.ArgumentList.Add('-I')
        [void]$start.ArgumentList.Add($adapterPath)
        [void]$start.ArgumentList.Add('--stdio')
        $start.UseShellExecute=$false
        $start.CreateNoWindow=$true
        $start.RedirectStandardInput=$true
        $start.RedirectStandardOutput=$true
        $start.RedirectStandardError=$true
        $process=[Diagnostics.Process]::new()
        $process.StartInfo=$start
        try{
            if(!$process.Start()){throw 'service_adapter_start_failed'}
            $process.StandardInput.WriteLine($json)
            $process.StandardInput.Close()
            if(!$process.WaitForExit(30000)){$process.Kill($true);throw 'service_adapter_timeout'}
            $output=$process.StandardOutput.ReadToEnd()
            try{$response=$output|ConvertFrom-Json}catch{throw 'staging_service_protocol_failed'}
            if($response.ok -ne $true){
                $errorInfo=$response.error
                $category='adapter_internal_error';$stage='adapter'
                if($errorInfo.code -is [string] -and $errorInfo.code -match '^[a-z0-9_]{1,64}$'){$category=$errorInfo.code}
                if($errorInfo.stage -is [string] -and $errorInfo.stage -match '^[a-z0-9_]{1,48}$'){$stage=$errorInfo.stage}
                $details=@("stage=$stage","category=$category")
                if(($errorInfo.http_status -is [int] -or $errorInfo.http_status -is [long]) -and $errorInfo.http_status -ge 100 -and $errorInfo.http_status -le 599){$details+="http_status=$($errorInfo.http_status)"}
                if($errorInfo.sqlstate -is [string] -and $errorInfo.sqlstate -match '^[0-9A-Z]{5}$'){$details+="sqlstate=$($errorInfo.sqlstate)"}
                if($errorInfo.query_category -is [string] -and $errorInfo.query_category -match '^[a-z0-9_]{1,48}$'){$details+="query_category=$($errorInfo.query_category)"}
                if($errorInfo.auth_state -is [string] -and $errorInfo.auth_state -in @('accepted','rejected')){$details+="auth_state=$($errorInfo.auth_state)"}
                if($errorInfo.content_type -is [string] -and $errorInfo.content_type -in @('application/json','application/problem+json','text/plain','other','missing')){$details+="content_type=$($errorInfo.content_type)"}
                if($errorInfo.error_envelope -is [string] -and $errorInfo.error_envelope -in @('current','legacy','invalid','oversized')){$details+="error_envelope=$($errorInfo.error_envelope)"}
                throw ('staging_service_operation_failed;'+($details -join ';'))
            }
            if($process.ExitCode -ne 0){throw 'staging_service_protocol_failed'}
            return $response.result
        } finally {
            $credential=$null;$key=$null;$json=$null;$envelope=$null
            $process.Dispose()
        }
    }.GetNewClosure()
}
