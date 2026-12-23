import json
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path
import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'verification/staging_storage_operator.ps1'
CORE = ROOT / 'verification/staging_backup_core.ps1'
WORKFLOW = ROOT / 'verification/staging_storage_workflow.ps1'
SERVICE_ADAPTER_PS = ROOT / 'verification/staging_service_adapter.ps1'
FIXTURE_BYTES = b'%PDF-' + b'x' * 5000 + b'%%EOF'


def setup_case(tmp_path, *, fixture_bytes=FIXTURE_BYTES):
    fixture = tmp_path / 'synthetic.pdf'
    fixture.write_bytes(fixture_bytes)
    policy = tmp_path / 'policy.psql'
    policy.write_text('synthetic-policy')
    probe = tmp_path / 'probe.py'
    probe.write_text('synthetic probe')
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'files': [
        {'path': str(policy), 'sha256': sha256(policy.read_bytes()).hexdigest()},
        {'path': str(probe), 'sha256': sha256(probe.read_bytes()).hexdigest()},
    ]}))
    local = tmp_path / 'operator.ps1'
    script = SCRIPT.read_text()
    expected_sha = sha256(fixture_bytes).hexdigest()
    local.write_text(script.replace("$backupCore=Join-Path $PSScriptRoot 'staging_backup_core.ps1'",
                                    f"$backupCore='{CORE.as_posix()}'").replace(
                                        '5012', str(len(fixture_bytes))).replace(
                                            '528e20e30856d0cf09f45359851a0ad552dc8a6f88b92d477366135c2e87711e', expected_sha))
    workflow = WORKFLOW.read_text().replace(
        "$script:StagingSha = '528e20e30856d0cf09f45359851a0ad552dc8a6f88b92d477366135c2e87711e'",
        f"$script:StagingSha = '{expected_sha}'").replace(
        '$script:StagingSize = 5012', f'$script:StagingSize = {len(fixture_bytes)}')
    (tmp_path / 'staging_storage_workflow.ps1').write_text(workflow)
    shutil.copyfile(SERVICE_ADAPTER_PS, tmp_path / 'staging_service_adapter.ps1')
    return fixture, policy, manifest, tmp_path / 'backup-volume', expected_sha


def invoke(tmp_path, action, *, confirmed=False, fixture_bytes=FIXTURE_BYTES):
    fixture, policy, manifest, backup_root, expected_sha = setup_case(tmp_path, fixture_bytes=fixture_bytes)
    backup_root.mkdir(exist_ok=True)
    command = ['pwsh', '-NoProfile', '-File', str(tmp_path / 'operator.ps1'), '-Action', action,
               '-Fixture', str(fixture), '-Policy', str(policy), '-ArtifactManifest', str(manifest),
               '-BackupRoot', str(backup_root)]
    if confirmed:
        command.append('-OperatorConfirmedVeraCryptMounted')
    result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    target = backup_root / ('ramosolo-synthetic-' + expected_sha[:16])
    return result, target, backup_root, expected_sha


def run_core(tmp_path, *, hook='', manifest_hook='', expected_size=None,
             preexisting_partial=False, preexisting_target=False):
    fixture, _, _, backup_root, expected_sha = setup_case(tmp_path)
    backup_root.mkdir(exist_ok=True)
    target = backup_root / ('ramosolo-synthetic-' + expected_sha[:16])
    partial = Path(str(target) + '.partial')
    if preexisting_partial:
        partial.mkdir()
        (partial / 'sentinel').write_text('keep partial')
    if preexisting_target:
        target.mkdir()
        (target / 'sentinel').write_text('keep backup')
    local = tmp_path / 'core_case.ps1'
    core = CORE.read_text().replace('5012', str(fixture.stat().st_size)).replace(
        '528e20e30856d0cf09f45359851a0ad552dc8a6f88b92d477366135c2e87711e', expected_sha)
    local.write_text(core + f"\nNew-SyntheticBackup -Fixture '{fixture.as_posix()}' -BackupRoot '{backup_root.as_posix()}' -ExpectedSha '{expected_sha}' -ExpectedSize {expected_size if expected_size is not None else fixture.stat().st_size} -PolicySha 'policy-hash' -Candidate 'candidate' -ObjectKey 'key' {hook} {manifest_hook}\n")
    result = subprocess.run(['pwsh', '-NoProfile', '-File', str(local)], capture_output=True, text=True, timeout=10)
    return result, target, partial, expected_sha


def test_core_creates_verified_backup(tmp_path):
    result, target, _, expected_sha = run_core(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (target / 'synthetic.pdf').read_bytes() == FIXTURE_BYTES
    data = json.loads((target / 'manifest.json').read_text(encoding='utf-8-sig'))
    assert data['sha256'] == expected_sha and data['size'] == len(FIXTURE_BYTES)


def test_operator_requires_veracrypt_confirmation(tmp_path):
    result, target, _, _ = invoke(tmp_path, 'backup')
    assert result.returncode != 0
    assert 'operator_confirmation_required_veracrypt_container' in result.stderr
    assert not target.exists()


def test_operator_confirmed_backup_delegates_to_core(tmp_path):
    fixture, policy, manifest, backup_root, expected_sha = setup_case(tmp_path)
    backup_root.mkdir()
    local = tmp_path / 'operator.ps1'
    script = SCRIPT.read_text().replace("$backupCore=Join-Path $PSScriptRoot 'staging_backup_core.ps1'",
                                        "$backupCore=$PSScriptRoot+'\\staging_backup_core.ps1'").replace(
                                            '5012', str(fixture.stat().st_size)).replace(
                                                '528e20e30856d0cf09f45359851a0ad552dc8a6f88b92d477366135c2e87711e', expected_sha)
    script = script.replace("if($drive -eq [IO.Path]::GetPathRoot((Resolve-Path -LiteralPath $Fixture).Path)) { throw 'backup_must_be_separate_volume' }", "if($false) { throw 'backup_must_be_separate_volume' }")
    shutil.copyfile(CORE, tmp_path / 'staging_backup_core.ps1')
    shutil.copyfile(WORKFLOW, tmp_path / 'staging_storage_workflow.ps1')
    shutil.copyfile(SERVICE_ADAPTER_PS, tmp_path / 'staging_service_adapter.ps1')
    local.write_text(script)
    result = subprocess.run(['pwsh', '-NoProfile', '-File', str(local), '-Action', 'backup',
        '-Fixture', str(fixture), '-Policy', str(policy), '-ArtifactManifest', str(manifest),
        '-BackupRoot', str(backup_root), '-OperatorConfirmedVeraCryptMounted'],
        capture_output=True, text=True, timeout=10)
    target = backup_root / ('ramosolo-synthetic-' + expected_sha[:16])
    assert result.returncode == 0, result.stderr
    assert 'protected_backup=PASS' in result.stdout
    assert target.is_dir()


@pytest.mark.parametrize('action,error', [
    ('prepare', 'operator_approval_required_for_prepare'),
    ('cleanup', 'operator_approval_required_for_cleanup'),
    ('activate', 'activation_disabled'),
])
def test_operator_keeps_hosted_actions_locked(tmp_path, action, error):
    result, target, _, _ = invoke(tmp_path, action)
    assert result.returncode != 0 and error in result.stderr
    assert not target.exists()


def setup_operator_mock_case(tmp_path, *, conflict):
    fixture, policy, artifact_manifest, backup_root, expected_sha = setup_case(tmp_path)
    binding = tmp_path / 'protected-binding.json'
    binding.write_text(json.dumps({'schema': 1, 'project': 'bxymcfepyqoxenysayoo', 'synthetic': True,
        'institution_id': 11, 'patient_id': 12, 'patient_institution_id': 11,
        'uploader_id': 13, 'uploader_institution_id': 11,
        'operator_approval': 'approved', 'status': 'approved_for_single_document_rehearsal'}))
    artifact_manifest.write_text(json.dumps({'files': [
        {'path': str(policy), 'sha256': sha256(policy.read_bytes()).hexdigest()},
        {'path': str(tmp_path / 'probe.py'), 'sha256': sha256((tmp_path / 'probe.py').read_bytes()).hexdigest()},
        {'path': str(binding), 'sha256': sha256(binding.read_bytes()).hexdigest()},
    ]}))
    backup_root.mkdir(exist_ok=True)
    backup_dir = backup_root / ('ramosolo-synthetic-' + expected_sha[:16])
    backup_dir.mkdir()
    (backup_dir / 'synthetic.pdf').write_bytes(fixture.read_bytes())
    backup_manifest = backup_dir / 'manifest.json'
    backup_manifest.write_text(json.dumps({'schema': 1, 'candidate': 'ce28d23b37c133110f65e27b1b456d52c0dbc2e5',
        'policy_sha256': sha256(policy.read_bytes()).hexdigest(),
        'object_key': 'quarantine/528e20e30856d0cf09f45359851a0ad5', 'size': fixture.stat().st_size,
        'mime': 'application/pdf', 'sha256': expected_sha,
        'encryption': 'operator-confirmed-mounted-VeraCrypt-container'}))
    calls = tmp_path / 'mock-calls.txt'
    mock = tmp_path / 'mock-service.ps1'
    conflict_value = '$true' if conflict else '$false'
    mock.write_text(f"""
function New-StagingMockService {{
 return {{ param($operation,$request)
   Add-Content -LiteralPath '{calls.as_posix()}' -Value $operation
   if($operation -eq 'InspectTarget'){{return @{{project=$request.project;dispatch_active=$false;conflicts=$(if({conflict_value}){{@('occupied')}}else{{@()}})}}}}
   if($operation -eq 'CreateResource'){{return @{{id=([string]$request.kind+'-mock');kind=$request.kind;project=$request.project;run_id=$request.run_id;expected_state=$request.expected_state}}}}
   throw 'unexpected_mock_operation'
 }}
}}
""")
    return fixture, policy, artifact_manifest, backup_root, backup_manifest, binding, mock, calls


def test_operator_prepare_entrypoint_rejects_missing_approval_before_service_call(tmp_path):
    fixture, policy, artifacts, backup_root, backup_manifest, binding, mock, calls = setup_operator_mock_case(tmp_path, conflict=False)
    command = ['pwsh', '-NoProfile', '-File', str(tmp_path / 'operator.ps1'), '-Action', 'prepare',
               '-Fixture', str(fixture), '-Policy', str(policy), '-ArtifactManifest', str(artifacts),
               '-BackupRoot', str(backup_root), '-BackupManifest', str(backup_manifest),
               '-BindingManifest', str(binding), '-RunManifestPath', str(tmp_path / 'run.json'),
               '-UseMockService', '-MockServiceScript', str(mock)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    assert result.returncode != 0 and 'operator_approval_required_for_prepare' in result.stderr
    assert not calls.exists() and not (tmp_path / 'run.json').exists()


def test_operator_prepare_entrypoint_rejects_conflict_before_create(tmp_path):
    fixture, policy, artifacts, backup_root, backup_manifest, binding, mock, calls = setup_operator_mock_case(tmp_path, conflict=True)
    command = ['pwsh', '-NoProfile', '-File', str(tmp_path / 'operator.ps1'), '-Action', 'prepare',
               '-Fixture', str(fixture), '-Policy', str(policy), '-ArtifactManifest', str(artifacts),
               '-BackupRoot', str(backup_root), '-BackupManifest', str(backup_manifest),
               '-BindingManifest', str(binding), '-RunManifestPath', str(tmp_path / 'run.json'),
               '-OperatorConfirmedVeraCryptMounted', '-OperatorConfirmedStagingTarget',
               '-OperatorConfirmedSingleDocumentRehearsal', '-UseMockService', '-MockServiceScript', str(mock)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    assert result.returncode != 0 and 'preexisting_or_conflicting_resource' in result.stderr
    assert calls.read_text().splitlines() == ['InspectTarget']
    assert 'CreateResource' not in calls.read_text()
    assert not (tmp_path / 'run.json').exists()


def test_operator_prepare_and_cleanup_entrypoints_use_only_mock_services(tmp_path):
    fixture, policy, artifacts, backup_root, backup_manifest, binding, mock, calls = setup_operator_mock_case(tmp_path, conflict=False)
    run_manifest = tmp_path / 'run.json'
    common = ['-Fixture', str(fixture), '-Policy', str(policy), '-ArtifactManifest', str(artifacts),
              '-BackupRoot', str(backup_root), '-BackupManifest', str(backup_manifest),
              '-BindingManifest', str(binding), '-RunManifestPath', str(run_manifest),
              '-UseMockService', '-MockServiceScript', str(mock)]
    prepare = subprocess.run(['pwsh', '-NoProfile', '-File', str(tmp_path / 'operator.ps1'), '-Action', 'prepare',
        *common, '-OperatorConfirmedVeraCryptMounted', '-OperatorConfirmedStagingTarget',
        '-OperatorConfirmedSingleDocumentRehearsal'], capture_output=True, text=True, timeout=20)
    assert prepare.returncode == 0, prepare.stderr
    manifest = json.loads(run_manifest.read_text())
    assert manifest['status'] == 'prepared'
    assert [row['kind'] for row in manifest['resources']] == ['bucket', 'object', 'document', 'job', 'worker']

    cleanup_mock = tmp_path / 'cleanup-mock.ps1'
    cleanup_mock.write_text(f"""
function New-StagingMockService {{
 return {{ param($operation,$request)
   Add-Content -LiteralPath '{calls.as_posix()}' -Value $operation
   if($operation -eq 'InspectTarget'){{return @{{project=$request.project;dispatch_active=$false;conflicts=@()}}}}
   if($operation -eq 'InspectResource'){{
     $m=Get-Content -LiteralPath '{run_manifest.as_posix()}' -Raw|ConvertFrom-Json
     $x=@($m.resources|Where-Object{{$_.kind -eq $request.kind -and $_.id -eq $request.id}})[0]
     if(!$x){{throw 'mock_unowned_resource'}}
     return @{{id=$x.id;kind=$x.kind;project=$m.project;run_id=$m.run_id;expected_state=$x.expected_state;absent=$false;empty=$true}}
   }}
   if($operation -eq 'DeleteObjectBytes'){{return @{{deleted=$true;api='storage'}}}}
   if($operation -eq 'DeleteResource'){{return @{{deleted=$true}}}}
   throw 'unexpected_mock_operation'
 }}
}}
""")
    cleanup = subprocess.run(['pwsh', '-NoProfile', '-File', str(tmp_path / 'operator.ps1'), '-Action', 'cleanup',
        '-Fixture', str(fixture), '-Policy', str(policy), '-ArtifactManifest', str(artifacts),
        '-BindingManifest', str(binding), '-RunManifestPath', str(run_manifest), '-OperatorConfirmedStagingTarget',
        '-UseMockService', '-MockServiceScript', str(cleanup_mock)], capture_output=True, text=True, timeout=20)
    assert cleanup.returncode == 0, cleanup.stderr
    manifest = json.loads(run_manifest.read_text())
    assert manifest['status'] == 'cleaned'
    assert all(row['status'] == 'deleted' for row in manifest['resources'])


def test_operator_entrypoint_serializes_owner_key_only_to_mock_bridge_stdin(tmp_path):
    fixture, policy, artifacts, backup_root, backup_manifest, binding, _, _ = setup_operator_mock_case(tmp_path, conflict=False)
    bridge = tmp_path / 'mock_bridge.py'
    report = tmp_path / 'bridge_report.json'
    bridge.write_text(f"""
import json, os, sys
envelope=json.loads(sys.stdin.readline())
key=envelope.pop('storage_key')
report={{'operation': envelope.get('operation'), 'credential_category': 'secret_api_key' if key.startswith('sb_secret_') else 'mismatch',
        'fields': sorted([*envelope.keys(), 'storage_key']), 'credential_in_args': key in sys.argv,
        'credential_in_environment': any(key in value for value in os.environ.values()),
        'project': envelope.get('request', {{}}).get('project')}}
with open({str(report)!r}, 'w', encoding='utf-8') as stream: json.dump(report, stream)
op=envelope['operation']; request=envelope['request']
if op == 'InspectTarget': result={{'project': request['project'], 'dispatch_active': False, 'conflicts': []}}
elif op == 'CreateResource': result={{'id': request['kind']+'-bridge-test', 'kind': request['kind'], 'project': request['project'], 'run_id': request['run_id'], 'expected_state': request['expected_state']}}
else: raise SystemExit(9)
print(json.dumps({{'ok': True, 'result': result}}, separators=(',', ':')))
""")
    mock = tmp_path / 'bridge_factory.ps1'
    mock.write_text(f"""
function New-StagingMockService {{
  $provider = {{ Get-StagingOwnerStorageCredential -CredentialReader {{ param($target) if($target -cne 'Ramosolo/staging/bxymcfepyqoxenysayoo/storage-owner'){{throw 'target_mismatch'}}; 'sb_secret_test' }} }}
  New-StagingProductionService -ProtectedOwnerCredentialProvider $provider -BindingManifest '{binding.as_posix()}' -ArtifactManifest '{artifacts.as_posix()}' -BridgeScriptPath '{bridge.as_posix()}'
}}
""")
    run_manifest = tmp_path / 'bridge-run.json'
    command = ['pwsh', '-NoProfile', '-File', str(tmp_path / 'operator.ps1'), '-Action', 'prepare',
               '-Fixture', str(fixture), '-Policy', str(policy), '-ArtifactManifest', str(artifacts),
               '-BackupRoot', str(backup_root), '-BackupManifest', str(backup_manifest),
               '-BindingManifest', str(binding), '-RunManifestPath', str(run_manifest),
               '-OperatorConfirmedVeraCryptMounted', '-OperatorConfirmedStagingTarget',
               '-OperatorConfirmedSingleDocumentRehearsal', '-UseMockService', '-MockServiceScript', str(mock)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    manifest = json.loads(run_manifest.read_text())
    assert manifest['status'] == 'prepared'
    assert [row['kind'] for row in manifest['resources']] == ['bucket', 'object', 'document', 'job', 'worker']
    bridge_result = json.loads(report.read_text())
    assert bridge_result == {
        'operation': 'CreateResource', 'credential_category': 'secret_api_key',
        'fields': ['artifact_manifest', 'binding_manifest', 'operation', 'request', 'storage_key'],
        'credential_in_args': False, 'credential_in_environment': False, 'project': 'bxymcfepyqoxenysayoo',
    }
    assert 'sb_secret_test' not in result.stdout + result.stderr
    assert 'sb_secret_test' not in report.read_text()


def test_operator_direct_production_scope_converts_string_and_reaches_mock_bridge(tmp_path):
    fixture, policy, artifacts, backup_root, backup_manifest, binding, _, _ = setup_operator_mock_case(tmp_path, conflict=False)
    operator = tmp_path / 'operator.ps1'
    source = operator.read_text()
    adapter = tmp_path / 'staging_service_adapter.ps1'
    adapter_source = adapter.read_text()
    shape_report = tmp_path / 'direct_scope_shape.json'
    shape_anchor = '$credential=$credentialOutputs[0]'
    shape_probe = f"""$credential=$credentialOutputs[0]
        $base=$credential.PSObject.BaseObject
        $shape=[ordered]@{{clr_type=$credential.GetType().FullName;base_clr_type=$base.GetType().FullName;is_string=($credential -is [string]);base_is_string=($base -is [string]);expected_provider_invoked=[object]::ReferenceEquals($provider,$ProtectedOwnerCredentialProvider)}}
        [IO.File]::WriteAllText('{shape_report.as_posix()}',($shape|ConvertTo-Json -Compress),[Text.UTF8Encoding]::new($false))"""
    assert shape_anchor in adapter_source
    adapter.write_text(adapter_source.replace(shape_anchor, shape_probe, 1))
    old = 'return New-StagingProductionService -BindingManifest $Binding -ArtifactManifest $Artifacts'
    bridge = tmp_path / 'direct_scope_bridge.py'
    report = tmp_path / 'direct_scope_report.json'
    bridge.write_text(f"""
import json, os, sys
envelope=json.loads(sys.stdin.readline())
key=envelope.pop('storage_key')
with open({str(report)!r}, 'w', encoding='utf-8') as stream:
    json.dump({{'operation':envelope['operation'], 'credential_type':'string' if type(key) is str else 'mismatch',
               'credential_in_args':key in sys.argv, 'credential_in_environment':any(key in value for value in os.environ.values()),
               'project':envelope['request']['project']}}, stream)
print(json.dumps({{'ok':True,'result':{{'project':envelope['request']['project'],'dispatch_active':False,'conflicts':['diagnostic_mock_conflict']}}}},separators=(',',':')))
""")
    replacement = (
        "return New-StagingProductionService -ProtectedOwnerCredentialProvider "
        "{ Get-StagingOwnerStorageCredential -CredentialReader { param($target) "
        "if($target -cne 'Ramosolo/staging/bxymcfepyqoxenysayoo/storage-owner'){throw 'target_mismatch'}; "
        "'sb_secret_test' } } -BindingManifest $Binding -ArtifactManifest $Artifacts "
        f"-BridgeScriptPath '{bridge.as_posix()}'"
    )
    assert old in source
    source = source.replace(old, replacement)
    volume_guard = "if(!$UseMockService -and $rootDrive -eq $fixtureDrive){throw 'backup_must_be_separate_volume'}"
    assert volume_guard in source
    # The test uses a synthetic backup on the fixture's temp volume; keep the
    # production guard in the checkout and bypass only this precondition here.
    operator.write_text(source.replace(volume_guard, "if($false){throw 'backup_must_be_separate_volume'}"))
    run_manifest = tmp_path / 'direct-scope-run.json'
    command = ['pwsh', '-NoProfile', '-File', str(operator), '-Action', 'prepare',
               '-Fixture', str(fixture), '-Policy', str(policy), '-ArtifactManifest', str(artifacts),
               '-BackupRoot', str(backup_root), '-BackupManifest', str(backup_manifest),
               '-BindingManifest', str(binding), '-RunManifestPath', str(run_manifest),
               '-OperatorConfirmedVeraCryptMounted', '-OperatorConfirmedStagingTarget',
               '-OperatorConfirmedSingleDocumentRehearsal']
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    shape = json.loads(shape_report.read_text())
    assert shape == {
        'clr_type': 'System.String', 'base_clr_type': 'System.String', 'is_string': True,
        'base_is_string': True, 'expected_provider_invoked': True,
    }
    assert result.returncode != 0 and 'preexisting_or_conflicting_resource' in result.stderr
    assert 'protected_owner_credential_return_type_mismatch' not in result.stderr
    assert 'sb_secret_test' not in result.stdout + result.stderr
    assert json.loads(report.read_text()) == {
        'operation': 'InspectTarget', 'credential_type': 'string', 'credential_in_args': False,
        'credential_in_environment': False, 'project': 'bxymcfepyqoxenysayoo',
    }
    assert not run_manifest.exists()


def test_operator_bridge_exposes_only_allowlisted_diagnostic_fields(tmp_path):
    fixture, policy, artifacts, backup_root, backup_manifest, binding, _, _ = setup_operator_mock_case(tmp_path, conflict=False)
    operator = tmp_path / 'operator.ps1'
    source = operator.read_text()
    bridge = tmp_path / 'diagnostic_error_bridge.py'
    bridge.write_text("""
import json,sys
json.loads(sys.stdin.readline())
print(json.dumps({'ok':False,'error':{'code':'database_query_failed','stage':'database_query',
    'sqlstate':'57014','query_category':'inspect_target_state','auth_state':'accepted',
    'content_type':'application/json','error_envelope':'legacy',
    'raw':'body-and-secret-sentinel'}},separators=(',',':')))
""")
    old = 'return New-StagingProductionService -BindingManifest $Binding -ArtifactManifest $Artifacts'
    replacement = (
        "return New-StagingProductionService -ProtectedOwnerCredentialProvider "
        "{ Get-StagingOwnerStorageCredential -CredentialReader { param($target) "
        "if($target -cne 'Ramosolo/staging/bxymcfepyqoxenysayoo/storage-owner'){throw 'target_mismatch'}; "
        "'sb_secret_test' } } -BindingManifest $Binding -ArtifactManifest $Artifacts "
        f"-BridgeScriptPath '{bridge.as_posix()}'"
    )
    assert old in source
    source = source.replace(old, replacement)
    guard = "if(!$UseMockService -and $rootDrive -eq $fixtureDrive){throw 'backup_must_be_separate_volume'}"
    assert guard in source
    operator.write_text(source.replace(guard, "if($false){throw 'backup_must_be_separate_volume'}"))
    run_manifest = tmp_path / 'diagnostic-error-run.json'
    result = subprocess.run(['pwsh', '-NoProfile', '-File', str(operator), '-Action', 'prepare',
        '-Fixture', str(fixture), '-Policy', str(policy), '-ArtifactManifest', str(artifacts),
        '-BackupRoot', str(backup_root), '-BackupManifest', str(backup_manifest),
        '-BindingManifest', str(binding), '-RunManifestPath', str(run_manifest),
        '-OperatorConfirmedVeraCryptMounted', '-OperatorConfirmedStagingTarget',
        '-OperatorConfirmedSingleDocumentRehearsal'], capture_output=True, text=True, timeout=20)
    assert result.returncode != 0
    assert 'stage=database_query' in result.stderr and 'category=database_query_failed' in result.stderr
    assert 'sqlstate=57014' in result.stderr and 'query_category=inspect_target_state' in result.stderr
    assert 'auth_state=accepted' in result.stderr
    assert 'content_type=application/json' in result.stderr and 'error_envelope=legacy' in result.stderr
    assert 'body-and-secret-sentinel' not in result.stdout + result.stderr
    assert 'sb_secret_test' not in result.stdout + result.stderr
    assert not run_manifest.exists()


@pytest.mark.parametrize(('shape', 'category'), [
    ('null', 'protected_owner_credential_return_type_mismatch'),
    ('multiple', 'protected_owner_credential_output_count_mismatch'),
    ('dictionary', 'protected_owner_credential_return_type_mismatch'),
    ('custom_object', 'protected_owner_credential_return_type_mismatch'),
])
def test_operator_entrypoint_rejects_noncontract_credential_shapes_without_leaking(tmp_path, shape, category):
    fixture, policy, artifacts, backup_root, backup_manifest, binding, _, _ = setup_operator_mock_case(tmp_path, conflict=False)
    bridge = tmp_path / 'reject_bridge.py'
    bridge.write_text("import sys; sys.stdin.read(); print('bridge_reached')\n")
    provider_body = {
        'null': '$null',
        'multiple': "'sb_secret_test'; 'incidental-output-sentinel'",
        'dictionary': "@{api_key='sb_secret_test'; unexpected='synthetic-field'}",
        'custom_object': "[pscustomobject]@{api_key='sb_secret_test'; unexpected='synthetic-field'}",
    }[shape]
    mock = tmp_path / 'shape_factory.ps1'
    mock.write_text(f"""
function New-StagingMockService {{
  $provider = {{ {provider_body} }}
  New-StagingProductionService -ProtectedOwnerCredentialProvider $provider -BindingManifest '{binding.as_posix()}' -ArtifactManifest '{artifacts.as_posix()}' -BridgeScriptPath '{bridge.as_posix()}'
}}
""")
    run_manifest = tmp_path / 'shape-run.json'
    command = ['pwsh', '-NoProfile', '-File', str(tmp_path / 'operator.ps1'), '-Action', 'prepare',
               '-Fixture', str(fixture), '-Policy', str(policy), '-ArtifactManifest', str(artifacts),
               '-BackupRoot', str(backup_root), '-BackupManifest', str(backup_manifest),
               '-BindingManifest', str(binding), '-RunManifestPath', str(run_manifest),
               '-OperatorConfirmedVeraCryptMounted', '-OperatorConfirmedStagingTarget',
               '-OperatorConfirmedSingleDocumentRehearsal', '-UseMockService', '-MockServiceScript', str(mock)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    assert result.returncode != 0
    assert category in result.stderr
    assert 'sb_secret_test' not in result.stdout + result.stderr
    assert 'incidental-output-sentinel' not in result.stdout + result.stderr
    assert 'synthetic-field' not in result.stdout + result.stderr
    assert 'bridge_reached' not in result.stdout + result.stderr
    assert not run_manifest.exists()


def test_storage_owner_credential_provider_uses_exact_target_and_validates_type(tmp_path):
    helper = tmp_path / 'provider.ps1'
    helper.write_text(f"""
. '{SERVICE_ADAPTER_PS.as_posix()}'
$script:seen=$null
$value=Get-StagingOwnerStorageCredential -CredentialReader {{ param($target) $script:seen=$target; 'sb_secret_x' }}
if($script:seen -cne 'Ramosolo/staging/bxymcfepyqoxenysayoo/storage-owner' -or $value -cne 'sb_secret_x'){{exit 2}}
foreach($bad in @($null,'','sb_publishable_fake','eyJ.legacy.jwt')){{
  try{{ Get-StagingOwnerStorageCredential -CredentialReader {{ param($target) $bad }}; exit 3 }}catch{{ if($_.Exception.Message -ne 'owner_storage_secret_key_required'){{exit 4}} }}
}}
Write-Output 'provider=mocked;target=match;wrong_types=rejected'
""")
    result = subprocess.run(['pwsh', '-NoProfile', '-File', str(helper)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'provider=mocked;target=match;wrong_types=rejected'


def test_storage_owner_provider_errors_are_redacted(tmp_path):
    helper = tmp_path / 'redaction.ps1'
    helper.write_text(f"""
. '{SERVICE_ADAPTER_PS.as_posix()}'
try{{ Get-StagingOwnerStorageCredential -CredentialReader {{ param($target) throw 'secret-sentinel-DO-NOT-PRINT' }}; exit 2 }}catch{{
  if($_.Exception.Message -ne 'protected_owner_storage_key_unavailable' -or $_.ToString().Contains('secret-sentinel')){{exit 3}}
}}
Write-Output 'provider_error=redacted'
""")
    result = subprocess.run(['pwsh', '-NoProfile', '-File', str(helper)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'provider_error=redacted'


def test_core_readback_failure_cleans_owned_partial(tmp_path):
    result, target, partial, _ = run_core(tmp_path, hook="-AfterCopy { param($p) Set-Content -LiteralPath (Join-Path $p 'synthetic.pdf') -Value 'corrupt' }")
    assert result.returncode != 0 and 'backup_readback_mismatch' in result.stderr
    assert not target.exists() and not partial.exists()


@pytest.mark.parametrize('failure', ['hash', 'size'])
def test_core_hash_and_size_mismatch_clean_owned_partial(tmp_path, failure):
    kwargs = {'expected_size': len(FIXTURE_BYTES) + 1} if failure == 'size' else {
        'hook': "-AfterCopy { param($p) Set-Content -LiteralPath (Join-Path $p 'synthetic.pdf') -Value 'wrong bytes' }"}
    result, target, partial, _ = run_core(tmp_path, **kwargs)
    assert result.returncode != 0 and 'backup_readback_mismatch' in result.stderr
    assert not target.exists() and not partial.exists()


@pytest.mark.parametrize('manifest_failure,expected_error', [
    ('missing', 'backup_manifest_incomplete'),
    ('incomplete', 'backup_manifest_incomplete'),
    ('corrupt', 'ConvertFrom-Json'),
])
def test_core_manifest_failures_clean_owned_partial(tmp_path, manifest_failure, expected_error):
    if manifest_failure == 'missing':
        action = "Remove-Item -LiteralPath $p"
    elif manifest_failure == 'incomplete':
        action = "Set-Content -LiteralPath $p -Value '{\"schema\":1}'"
    else:
        action = "Set-Content -LiteralPath $p -Value '{invalid json'"
    result, target, partial, _ = run_core(tmp_path, manifest_hook=f'-AfterManifest {{ param($p) {action} }}')
    assert result.returncode != 0 and expected_error in result.stderr
    assert not target.exists() and not partial.exists()


def test_core_interrupted_write_cleans_owned_partial(tmp_path):
    result, target, partial, _ = run_core(tmp_path, hook="-AfterCopy { throw 'synthetic_interrupted_write' }")
    assert result.returncode != 0 and 'synthetic_interrupted_write' in result.stderr
    assert not target.exists() and not partial.exists()


def test_core_preserves_preexisting_partial_on_failure(tmp_path):
    result, target, partial, _ = run_core(tmp_path, preexisting_partial=True)
    assert result.returncode != 0 and 'partial_target_exists' in result.stderr
    assert not target.exists()
    assert (partial / 'sentinel').read_text() == 'keep partial'


def test_core_preserves_preexisting_backup_on_failure(tmp_path):
    result, target, _, _ = run_core(tmp_path, preexisting_target=True)
    assert result.returncode != 0 and 'backup_target_exists' in result.stderr
    assert (target / 'sentinel').read_text() == 'keep backup'


def workflow_case(tmp_path, prepare=True, fail_create='', fail_delete='', conflict=False, wrong_target=False,
                  dispatch=False, tamper=False, repeat_cleanup=False, cleanup_partial=False):
    fixture, _, _, backup_root, expected_sha = setup_case(tmp_path)
    run_manifest = tmp_path / 'run-manifest.json'
    backup_dir = tmp_path / 'verified-backup'
    backup_dir.mkdir()
    (backup_dir / 'synthetic.pdf').write_bytes(FIXTURE_BYTES)
    backup_manifest = backup_dir / 'manifest.json'
    backup_manifest.write_text(json.dumps({'schema': 1, 'candidate': 'ce28d23b37c133110f65e27b1b456d52c0dbc2e5',
        'policy_sha256': 'policy', 'object_key': 'quarantine/528e20e30856d0cf09f45359851a0ad5',
        'size': len(FIXTURE_BYTES), 'mime': 'application/pdf', 'sha256': expected_sha,
        'encryption': 'operator-confirmed-mounted-VeraCrypt-container'}))
    artifacts = tmp_path / 'reviewed.json'
    reviewed_paths = [WORKFLOW, CORE, SCRIPT]
    artifacts.write_text(json.dumps({'files': [{'path': str(p), 'sha256': sha256(p.read_bytes()).hexdigest()}
                                                for p in reviewed_paths]}))
    powershell = tmp_path / 'mock-workflow.ps1'
    p = lambda value: str(value).replace("'", "''").replace('\\', '/')
    source = WORKFLOW.read_text().replace("$script:StagingProject = 'bxymcfepyqoxenysayoo'", "$script:StagingProject = 'bxymcfepyqoxenysayoo'")
    source += f"\n$script:StagingSha='{expected_sha}'\n$script:StagingSize={len(FIXTURE_BYTES)}\n$script:StagingObject='quarantine/528e20e30856d0cf09f45359851a0ad5'\n"
    ps_bool = lambda value: '$true' if value else '$false'
    mock = f'''
$script:state=@{{resources=@{{}};calls=[Collections.Generic.List[string]]::new();fail_create='{fail_create}';fail_delete='{fail_delete}';conflict={ps_bool(conflict)};wrong_target={ps_bool(wrong_target)};dispatch={ps_bool(dispatch)};deleted_once=$false}}
$service={{ param($op,$r)
  $kindLabel=if($r -is [System.Collections.IDictionary] -and $r.Contains('kind')){{[string]$r.kind}}else{{''}}
  $script:state.calls.Add([string]$op+':'+$kindLabel)
  switch($op) {{
    'InspectTarget' {{ return @{{project=$(if($script:state.wrong_target){{'wrong-project'}}else{{$r.project}});dispatch_active=$script:state.dispatch;conflicts=$(if($script:state.conflict){{@('occupied')}}else{{@()}})}} }}
    'CreateResource' {{ if($script:state.fail_create -eq $r.kind){{return @{{created=$false;no_mutation=$true;error='synthetic_create_failure'}}}}; if($script:state.resources.ContainsKey([string]$r.kind)){{throw 'synthetic_conflict'}}; $id=[string]$r.kind+'-'+[string]$r.run_id; $script:state.resources[[string]$r.kind]=@{{id=$id;kind=$r.kind;project=$r.project;run_id=$r.run_id;expected_state=$r.expected_state}}; return @{{id=$id;kind=$r.kind;project=$r.project;run_id=$r.run_id;expected_state=$r.expected_state}} }}
    'InspectResource' {{ if(!$script:state.resources.ContainsKey([string]$r.kind)){{return @{{absent=$true}}}}; $x=$script:state.resources[[string]$r.kind]; return @{{id=$x.id;kind=$x.kind;project=$x.project;run_id=$x.run_id;expected_state=$x.expected_state;absent=$false;empty=($r.kind -eq 'bucket' -and !$script:state.resources.ContainsKey('object'))}} }}
    'DeleteObjectBytes' {{ $script:state.resources.Remove('object'); return @{{ok=$true;api='storage'}} }}
    'DeleteResource' {{ $script:state.resources.Remove([string]$r.kind); if($script:state.fail_delete -eq $r.kind -and !$script:state.deleted_once){{$script:state.deleted_once=$true;throw 'synthetic_interrupted_cleanup'}}; return @{{ok=$true}} }}
    default {{ throw 'mock_unknown_operation' }}
  }}
}}
'''
    call = f"Invoke-StagingPrepare -Service $service -RunManifestPath '{p(run_manifest)}' -BackupManifest '{p(backup_manifest)}' -ArtifactManifest '{p(artifacts)}'" if prepare else ''
    if prepare and not fail_create and not conflict and not wrong_target and not dispatch:
        call += f"; Invoke-StagingCleanup -Service $service -RunManifestPath '{p(run_manifest)}'"
        if tamper:
            call = f"Invoke-StagingPrepare -Service $service -RunManifestPath '{p(run_manifest)}' -BackupManifest '{p(backup_manifest)}' -ArtifactManifest '{p(artifacts)}'; $m=Get-Content '{p(run_manifest)}' -Raw|ConvertFrom-Json; $m.resources=@(); $m|ConvertTo-Json -Depth 12|Set-Content '{p(run_manifest)}'; Invoke-StagingCleanup -Service $service -RunManifestPath '{p(run_manifest)}'"
        if fail_delete:
            call = f"Invoke-StagingPrepare -Service $service -RunManifestPath '{p(run_manifest)}' -BackupManifest '{p(backup_manifest)}' -ArtifactManifest '{p(artifacts)}'; try{{Invoke-StagingCleanup -Service $service -RunManifestPath '{p(run_manifest)}'}}catch{{'cleanup_interrupted'}}; Invoke-StagingCleanup -Service $service -RunManifestPath '{p(run_manifest)}'"
        if repeat_cleanup:
            call += f"; Invoke-StagingCleanup -Service $service -RunManifestPath '{p(run_manifest)}'"
    elif prepare and fail_create and cleanup_partial:
        call = f"try{{Invoke-StagingPrepare -Service $service -RunManifestPath '{p(run_manifest)}' -BackupManifest '{p(backup_manifest)}' -ArtifactManifest '{p(artifacts)}'}}catch{{'prepare_failed'}}; Invoke-StagingCleanup -Service $service -RunManifestPath '{p(run_manifest)}'"
    powershell.write_text(source + '\n' + mock + '\ntry {' + call + "; 'calls='+($script:state.calls -join ','); exit 0 } catch { Write-Error $_; exit 1 }\n")
    result = subprocess.run(['pwsh', '-NoProfile', '-File', str(powershell)], capture_output=True, text=True, timeout=60)
    return result, run_manifest


def test_mock_prepare_and_cleanup_use_reviewed_order_and_repeat_safely(tmp_path):
    result, manifest_path = workflow_case(tmp_path, repeat_cleanup=True)
    assert result.returncode == 0, result.stderr
    manifest = json.loads(manifest_path.read_text())
    assert manifest['status'] == 'cleaned'
    assert all(resource['status'] == 'deleted' for resource in manifest['resources'])
    assert 'DeleteObjectBytes:' in result.stdout
    ordered_deletes = ['DeleteResource:worker', 'DeleteResource:job', 'DeleteResource:document',
                       'DeleteObjectBytes:', 'DeleteResource:bucket']
    positions = [result.stdout.index(operation) for operation in ordered_deletes]
    assert positions == sorted(positions)


def test_mock_prepare_partial_failure_records_owned_resources_for_cleanup(tmp_path):
    result, manifest_path = workflow_case(tmp_path, fail_create='job')
    assert result.returncode != 0 and 'prepare_resource_creation_failed_without_mutation' in result.stderr
    manifest = json.loads(manifest_path.read_text())
    assert manifest['pending_kind'] is None and manifest['status'] == 'partial'
    assert [resource['kind'] for resource in manifest['resources']] == ['bucket', 'object', 'document']


def test_mock_cleanup_completes_known_partial_preparation(tmp_path):
    cleaned, manifest_path = workflow_case(tmp_path, fail_create='job', cleanup_partial=True)
    assert cleaned.returncode == 0, cleaned.stderr
    assert 'prepare_failed' in cleaned.stdout
    assert json.loads(manifest_path.read_text())['status'] == 'cleaned'


@pytest.mark.parametrize('options,error', [
    ({'conflict': True}, 'preexisting_or_conflicting_resource'),
    ({'wrong_target': True}, 'service_wrong_target'),
    ({'dispatch': True}, 'dispatch_active'),
])
def test_mock_prepare_stops_before_changes_on_target_conflict(tmp_path, options, error):
    result, manifest_path = workflow_case(tmp_path, **options)
    assert result.returncode != 0 and error in result.stderr
    assert not manifest_path.exists()
    assert 'CreateResource' not in result.stdout


def test_mock_cleanup_rejects_tampered_run_manifest(tmp_path):
    result, _ = workflow_case(tmp_path, tamper=True)
    assert result.returncode != 0 and 'run_manifest_integrity_mismatch' in result.stderr


def test_mock_cleanup_resumes_interruption_after_service_delete(tmp_path):
    result, manifest_path = workflow_case(tmp_path, fail_delete='job')
    assert result.returncode == 0, result.stderr
    assert 'cleanup_interrupted' in result.stdout
    assert json.loads(manifest_path.read_text())['status'] == 'cleaned'

