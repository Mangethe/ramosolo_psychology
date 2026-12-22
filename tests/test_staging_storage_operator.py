import json
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path
import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'verification/staging_storage_operator.ps1'
CORE = ROOT / 'verification/staging_backup_core.ps1'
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
    local.write_text(script)
    result = subprocess.run(['pwsh', '-NoProfile', '-File', str(local), '-Action', 'backup',
        '-Fixture', str(fixture), '-Policy', str(policy), '-ArtifactManifest', str(manifest),
        '-BackupRoot', str(backup_root), '-OperatorConfirmedVeraCryptMounted'],
        capture_output=True, text=True, timeout=10)
    target = backup_root / ('ramosolo-synthetic-' + expected_sha[:16])
    assert result.returncode == 0, result.stderr
    assert 'protected_backup=PASS' in result.stdout
    assert target.is_dir()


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

