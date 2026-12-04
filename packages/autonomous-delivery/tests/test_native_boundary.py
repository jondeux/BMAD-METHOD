import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "payload/bmad-deliver/scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("candidate_native_host", SCRIPTS / "native_host.py")
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


def test_unknown_workflow_is_rejected_before_reading_result(tmp_path):
    terminal = tmp_path / "missing.json"
    with pytest.raises(ValueError, match="unsupported native workflow"):
        native.terminal_evidence("unrecognized-workflow", tmp_path, terminal)


def test_mismatched_checkout_is_rejected_before_workspace_creation(tmp_path, monkeypatch):
    job = tmp_path / "run/attempts/1/job.json"
    job.parent.mkdir(parents=True)
    job.write_text("{}")
    root = tmp_path / "wrong-checkout"
    core = root / "skills/core-tools/bmad/scripts"
    core.mkdir(parents=True)
    for name in native.RUNTIME_FILES:
        (core / name).write_bytes((native.BUNDLED_NATIVE / "runtime" / name).read_bytes())
    (core / native.RUNTIME_FILES[0]).write_text("changed")
    monkeypatch.setattr(native, "read_job", lambda path: {"attempt": 1})
    with pytest.raises(ValueError, match="does not match the pinned runtime"):
        native.setup(job, root)
    assert not (job.parent / "workspace").exists()
