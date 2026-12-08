import shutil
import subprocess
from pathlib import Path

import pytest


def test_debounced_search_aborts_and_ignores_stale_responses():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required for the lightweight JavaScript race test.')
    script = Path(__file__).resolve().parents[1] / 'verification' / 'test_patient_search.mjs'
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
