function ConvertTo-StagingCredentialText {
    param([Parameter(Mandatory)]$Credential)
    if($Credential -is [Security.SecureString]){
        $ptr=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($Credential)
        try{return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)}
        finally{[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)}
    }
    if($Credential -is [Management.Automation.PSCredential]){return $Credential.GetNetworkCredential().Password}
    if($Credential -is [string] -and $Credential.Length -gt 0){return $Credential}
    throw 'protected_credential_unavailable'
}

function Get-StagingOwnerStorageCredential {
    param([scriptblock]$CredentialReader)
    $target='Ramosolo/staging/bxymcfepyqoxenysayoo/storage-owner'
    if($CredentialReader){
        try{$value=& $CredentialReader $target}catch{throw 'protected_owner_storage_key_unavailable'}
    }else{
        if(-not ('RamosoloStorageCredentialManager' -as [type])){
            Add-Type -TypeDefinition @'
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
        try{$credential=& $provider}catch{throw 'protected_owner_provider_failed'}
        try{$key=ConvertTo-StagingCredentialText -Credential $credential}catch{$credential=$null;throw 'protected_owner_credential_return_type_mismatch'}
        $credential=$null
        if(!$key.StartsWith('sb_secret_', [StringComparison]::Ordinal) -or $key.Length -le 10){$key=$null;throw 'owner_storage_key_type_mismatch'}
        $envelope=[ordered]@{operation=$Operation;request=$Request;binding_manifest=$binding;artifact_manifest=$artifacts;storage_key=$key}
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
            if($process.ExitCode -ne 0){throw 'staging_service_operation_failed'}
            $response=$output|ConvertFrom-Json
            if($response.ok -ne $true){throw 'staging_service_operation_failed'}
            return $response.result
        } finally {
            $credential=$null;$key=$null;$json=$null;$envelope=$null
            $process.Dispose()
        }
    }.GetNewClosure()
}
