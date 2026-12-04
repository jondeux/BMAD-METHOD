import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1]
VENDOR = PACKAGE / "payload/bmad-deliver/assets/v7-build"
sys.path.insert(0, str(PACKAGE / "payload/bmad-deliver/scripts"))
import v7_build_contract  # noqa: E402


def plan(status="built", result="built", review="quick", lenses="[quick]", baseline="NO_VCS"):
    return (
        f"---\nstatus: {status}\nbaseline_revision: {baseline}\nreview: {review}\nlenses_ran: {lenses}\n"
        f"---\n# Plan\n\n## Auto Run Result\n\nStatus: {result}\n"
    )


def test_v7_terminal_accepts_a_reviewed_isolated_build():
    assert v7_build_contract.validate_terminal(plan(), reviewers_available=True) == "built"
    assert (
        v7_build_contract.validate_terminal(plan("done", "done"), reviewers_available=True, previous_status="done")
        == "done"
    )


@pytest.mark.parametrize(
    "text",
    [
        plan("ready-for-dev", "ready-for-dev"),
        plan("blocked", "blocked"),
        plan("done", "done"),
        plan("built", "blocked"),
        plan(review="none", lenses="[]"),
        plan(baseline="abc123"),
        plan() + "Status: built\n",
        plan() + "\n## Auto Run Result\n\nStatus: built\n",
        plan().replace("status: built", "status: built\nstatus: done"),
        plan().replace("status: built", 'status: built\n"status": blocked'),
    ],
)
def test_v7_terminal_rejects_ineligible_or_ambiguous_results(text):
    with pytest.raises(ValueError):
        v7_build_contract.validate_terminal(text, reviewers_available=True)


def test_v7_terminal_requires_blocking_reviewers():
    with pytest.raises(ValueError, match="blocking reviewer"):
        v7_build_contract.validate_terminal(plan(), reviewers_available=False)


def test_v7_build_uses_its_matching_version_two_renderer(tmp_path):
    run = tmp_path / "run"
    (run / "attempts/1").mkdir(parents=True)
    staged = v7_build_contract.stage_runtime(run, 1)
    assert v7_build_contract.stage_runtime(run, 1) == staged
    project = run / "attempts/1/workspace"
    bmad = project / "_bmad"
    renderer = project / staged["renderer"]
    skill = project / staged["skill"]
    env = {
        "PATH": os.environ["PATH"],
        "UV_OFFLINE": "1",
        "UV_NO_INDEX": "1",
        "UV_FIND_LINKS": str(project / "_bmad/v7-build/wheelhouse"),
        "UV_PYTHON": sys.executable,
        "TMPDIR": str(tmp_path),
    }
    result = subprocess.run(
        [
            "uv",
            "run",
            "--no-cache",
            str(renderer),
            "--project-root",
            str(project),
            "--skill",
            str(skill),
            "--require-version",
            "2",
            "--no-workspace",
            "--set",
            "workflow.route=oneshot",
            "--set",
            "workflow.review=quick",
        ],
        cwd=project,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    snapshots = list((bmad / "render/bmad-build-auto").glob("*/*/manifest.json"))
    assert len(snapshots) == 1
    manifest = json.loads(snapshots[0].read_text())
    assert manifest["inputs"]["renderer_sha256"] == hashlib.sha256(renderer.read_bytes()).hexdigest()
    assert manifest["inputs"]["jinja2_version"] == "3.1.6"
    assert manifest["inputs"]["resolved_values"]["customization.workflow.review"] == "quick"
    workflow = snapshots[0].parent / "workflow.md"
    assert hashlib.sha256(workflow.read_bytes()).hexdigest() == manifest["outputs"]["workflow.md"]
    assert result.stdout == workflow.read_text()
    manifest_name = snapshots[0].relative_to(project).as_posix()
    assert v7_build_contract.validate_render(project, manifest_name) == manifest
    workflow.chmod(0o600)
    workflow.write_text("changed output")
    with pytest.raises(ValueError, match="rendered output"):
        v7_build_contract.validate_render(project, manifest_name)
