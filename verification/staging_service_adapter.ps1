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

function New-StagingProductionService {
    param([Parameter(Mandatory)][scriptblock]$ProtectedOwnerCredentialProvider,
          [Parameter(Mandatory)][string]$BindingManifest,
          [Parameter(Mandatory)][string]$ArtifactManifest)
    $adapterPath=Join-Path $PSScriptRoot 'staging_service_adapter.py'
    if(!(Test-Path -LiteralPath $adapterPath -PathType Leaf)){throw 'staging_service_adapter_missing'}
    $provider=$ProtectedOwnerCredentialProvider
    $binding=$BindingManifest
    $artifacts=$ArtifactManifest
    return {
        param($Operation,$Request)
        $credential=& $provider
        $key=ConvertTo-StagingCredentialText -Credential $credential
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
