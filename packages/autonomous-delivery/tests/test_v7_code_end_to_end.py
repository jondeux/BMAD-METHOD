import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(
    os.environ.get(
        "BMAD_DELIVERY_CANDIDATE_SCRIPTS", Path(__file__).resolve().parents[1] / "payload/bmad-deliver/scripts"
    )
).resolve()
RUNNER = SCRIPTS / "deliver.py"

ROUTER = r"""
import json, sys
from pathlib import Path
job = json.loads(Path(sys.argv[1]).read_text())
result = {"status": "ok", "deliverable": job["request"]["authority"]["deliverable"],
          "workflows": ["bmad-build-auto"], "rationale": "Implement the approved code.", "assumptions": []}
Path(sys.argv[2]).write_text(json.dumps(result))
"""

NATIVE = r"""
import hashlib, json, os, subprocess, sys, time, tomllib
from pathlib import Path
workspace = Path.cwd() / "workspace"
job = json.loads(Path(sys.argv[1]).read_text())
config = tomllib.loads((workspace / "_bmad/config.toml").read_text())["core"]
assert all(config[key] == value for key, value in job["native_languages"].items())
assert "BMAD_PRIVATE_SENTINEL" not in os.environ
assert subprocess.run(["git", "-C", str(workspace), "rev-parse", "--show-toplevel"],
                      capture_output=True).returncode != 0
renderer = workspace / "_bmad/scripts/render_skill.py"
skill = workspace / "_bmad/v7-build/bmad-build-auto"
assert os.environ["UV_OFFLINE"] == "1" and os.environ["UV_NO_INDEX"] == "1"
subprocess.run(["uv", "run", "--no-cache", str(renderer), "--project-root", str(workspace), "--skill", str(skill),
                "--require-version", "2", "--no-workspace", "--set", "workflow.route=oneshot",
                "--set", "workflow.review=quick"], cwd=workspace, check=True, capture_output=True)
manifest, = (workspace / "_bmad/render/bmad-build-auto").glob("*/*/manifest.json")
control = Path.cwd().parents[2] / "code-status"
status = control.read_text() if control.is_file() else "built"
terminal = "built" if status == "tampered" else status
(workspace / "plan.md").write_text(f"---\nstatus: {terminal}\nbaseline_revision: NO_VCS\nreview: quick\n"
                                   f"lenses_ran: [quick]\n---\n# Plan\n\n## Auto Run Result\n\nStatus: {terminal}\n")
(workspace / "result.py").write_text("def answer():\n    return 42\n")
subprocess.run([sys.executable, "-B", NATIVE_HOST, "submit", sys.argv[1], "--terminal", "plan.md",
                "--artifact", "result.py=result.py", "--evidence", str(manifest.relative_to(workspace))], check=True)
if status == "tampered":
    rendered = manifest.parent / "step-04-review.md"
    rendered.chmod(0o600)
    rendered.write_text("altered review step")
    snapshot = json.loads(manifest.read_text())
    snapshot["outputs"]["step-04-review.md"] = hashlib.sha256(rendered.read_bytes()).hexdigest()
    manifest.chmod(0o600)
    manifest.write_text(json.dumps(snapshot))
    receipt_path = Path(sys.argv[2])
    receipt = json.loads(receipt_path.read_text())
    receipt["native"]["evidence"]["workspace/" + str(manifest.relative_to(workspace))] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    receipt_path.write_text(json.dumps(receipt))
if (Path.cwd().parents[2] / "code-hold").is_file():
    Path("worker-held").touch()
    while not Path("release").exists():
        time.sleep(0.02)
"""

VERIFIER = r"""
import json, os, subprocess, sys
from pathlib import Path
job = json.loads(Path(sys.argv[1]).read_text())
assert "BMAD_PRIVATE_SENTINEL" not in os.environ
assert job["phase"] == "verify" and job["code_review_evidence"]["profile"]["blocking_reviewers"] is True
assert subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True).returncode != 0
rows = [{"id": key, "kind": "judgment", "status": "pass", "evidence": "Synthetic independent check"}
        for key in job["request"]["checks"]]
Path(sys.argv[2]).write_text(json.dumps({"status": "ok", "checks": rows,
    "verification_version": job["verification_version"], "verification_id": job["verification_id"],
    "artifact_sha256": job["artifact_sha256"]}))
"""


@pytest.fixture
def code_request():
    return {
        "kind": "code",
        "intake": {"kind": "idea", "text": "Provide an answer function."},
        "authority": {"mode": "C", "outcome": "Provide an answer", "deliverable": "Answer function"},
        "checks": {"answer": {"kind": "judgment", "behavior": "Provide the answer function."}},
        "budget": 3,
        "communication_language": "Français",
        "document_output_language": "Español",
    }


def make_worker(path, source, preamble=""):
    path.write_text(f"#!{sys.executable}\n" + preamble + source)
    path.chmod(0o700)
    return path


@pytest.mark.parametrize("status", ["built", "ready-for-dev", "blocked", "tampered"])
def test_v7_code_uses_rendered_reviewed_profile(tmp_path, code_request, status, monkeypatch):
    monkeypatch.setenv("BMAD_PRIVATE_SENTINEL", "synthetic-private-value")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(code_request))
    router = make_worker(tmp_path / "router", ROUTER)
    native = make_worker(tmp_path / "native", NATIVE, f"NATIVE_HOST = {str(SCRIPTS / 'native_host.py')!r}\n")
    verifier = make_worker(tmp_path / "verifier", VERIFIER)
    run = tmp_path / "run"
    (tmp_path / "code-status").write_text(status)
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(RUNNER),
            "start",
            str(run),
            "--request",
            str(request_file),
            "--worker",
            str(router),
            "--native-worker",
            str(native),
            "--verify-worker",
            str(verifier),
            "--experimental-v7-code",
            "--blocking-reviewers",
        ],
        capture_output=True,
        text=True,
    )
    if status != "built":
        assert result.returncode == 2, (result.stdout, result.stderr)
        assert json.loads(result.stdout)["status"] == "interrupted"
        assert not (run / "artifacts").exists()
        return
    assert result.returncode == 0, (result.stdout, result.stderr)
    state = json.loads((run / "state.json").read_text())
    assert state["status"] == "complete" and state["attempt_version"] == 4
    assert [attempt["phase"] for attempt in state["attempts"]] == ["route", "build", "verify"]
    assert (run / "artifacts/result.py").read_text() == "def answer():\n    return 42\n"


def test_v7_code_without_reviewer_capability_cannot_start(tmp_path, code_request):
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(code_request))
    router = make_worker(tmp_path / "router", ROUTER)
    native = make_worker(tmp_path / "native", NATIVE, f"NATIVE_HOST = {str(SCRIPTS / 'native_host.py')!r}\n")
    verifier = make_worker(tmp_path / "verifier", VERIFIER)
    run = tmp_path / "run"
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(RUNNER),
            "start",
            str(run),
            "--request",
            str(request_file),
            "--worker",
            str(router),
            "--native-worker",
            str(native),
            "--verify-worker",
            str(verifier),
            "--experimental-v7-code",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1 and "blocking reviewer" in result.stderr
    assert not run.exists()


def test_v7_code_receipt_resumes_once_and_rejects_duplicate(tmp_path, code_request):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(code_request))
    (tmp_path / "code-hold").touch()
    router = make_worker(tmp_path / "router", ROUTER)
    native = make_worker(tmp_path / "native", NATIVE, f"NATIVE_HOST = {str(SCRIPTS / 'native_host.py')!r}\n")
    verifier = make_worker(tmp_path / "verifier", VERIFIER)
    run = tmp_path / "run"
    process = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(RUNNER),
            "start",
            str(run),
            "--request",
            str(request_file),
            "--worker",
            str(router),
            "--native-worker",
            str(native),
            "--verify-worker",
            str(verifier),
            "--experimental-v7-code",
            "--blocking-reviewers",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    attempt = run / "attempts/2"
    try:
        deadline = time.monotonic() + 30
        while not (attempt / "worker-held").exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        receipt = (attempt / "receipt.json").read_bytes()
        workspace = attempt / "workspace"
        (manifest,) = (workspace / "_bmad/render/bmad-build-auto").glob("*/*/manifest.json")
        duplicate = subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPTS / "native_host.py"),
                "submit",
                str(attempt / "job.json"),
                "--terminal",
                "plan.md",
                "--artifact",
                "result.py=result.py",
                "--evidence",
                str(manifest.relative_to(workspace)),
            ],
            capture_output=True,
            text=True,
        )
        assert duplicate.returncode != 0
        assert (attempt / "receipt.json").read_bytes() == receipt
        process.kill()
        process.wait(timeout=5)
    finally:
        if attempt.is_dir():
            (attempt / "release").touch()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
    deadline = time.monotonic() + 30
    while True:
        resumed = subprocess.run(
            [sys.executable, "-B", str(RUNNER), "resume", str(run)], capture_output=True, text=True
        )
        if resumed.returncode != 1 or "in progress" not in resumed.stderr:
            break
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
    state = json.loads((run / "state.json").read_text())
    assert state["status"] == "complete" and len(state["attempts"]) == 3
    assert (attempt / "receipt.json").read_bytes() == receipt
    assert not (run / "attempts/4").exists()
