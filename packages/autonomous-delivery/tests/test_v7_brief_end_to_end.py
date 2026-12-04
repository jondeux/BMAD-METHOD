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
SOURCE = "The simulation excluded false releases."

ROUTER = r"""
import json, sys
from pathlib import Path
job = json.loads(Path(sys.argv[1]).read_text())
kind = job["request"]["kind"]
workflows = (["bmad-build-auto", "bmad-product-brief"] if kind == "mixed" else ["bmad-product-brief"])
Path(sys.argv[2]).write_text(json.dumps({"status": "ok", "deliverable": job["request"]["authority"]["deliverable"],
                                       "workflows": workflows, "rationale": "Produce the approved brief.", "assumptions": []}))
"""

NATIVE = r"""
import hashlib, json, os, subprocess, sys, time, tomllib
from pathlib import Path
job = json.loads(Path(sys.argv[1]).read_text())
workspace = Path.cwd() / "workspace"
assert "BMAD_PRIVATE_SENTINEL" not in os.environ and os.environ["UV_OFFLINE"] == "1"
assert subprocess.run(["git", "-C", str(workspace), "rev-parse", "--show-toplevel"], capture_output=True).returncode != 0
if job["native_workflow"] == "bmad-build-auto":
    subprocess.run([sys.executable, "-B", NATIVE_HOST, "prepare", sys.argv[1]], check=True)
    (workspace / "plan.md").write_text("---\nstatus: built\n---\n## Auto Run Result\n")
    (workspace / "code.py").write_text("def answer():\n    return 42\n")
    subprocess.run([sys.executable, "-B", NATIVE_HOST, "submit", sys.argv[1], "--terminal", "plan.md",
                    "--artifact", "code.py=code.py"], check=True)
    if (Path.cwd().parents[2] / "brief-hold-code").exists():
        Path("worker-held").touch()
        while not Path("release").exists():
            time.sleep(0.02)
    sys.exit(0)
b = job["source_binding"]
config = tomllib.loads((workspace / "_bmad/config.toml").read_text())["core"]
assert all(config[key] == value for key, value in job["native_languages"].items())
assert (workspace / "raw/brief-source.txt").read_text() == job["request"]["intake"]["text"]
skill = workspace / "_bmad/v7-brief/bmad-facilitate"
template = workspace / "_bmad/v7-brief/templates/template-brief.md"
merged = workspace / "merged-template.md"
report = subprocess.run(["uv", "run", "--no-cache", str(workspace / "_bmad/scripts/list_templates.py"),
                         "--libraries-of", str(skill), str(template), "--project-root", str(workspace),
                         "--template", "brief", "--merge", str(merged)], cwd=workspace, check=True,
                        capture_output=True, text=True)
(workspace / "brief-template-report.json").write_text(report.stdout)
document = ("---\ntitle: Synthetic Product Brief\nstatus: final\ntemplate: brief\n"
            "sources: [../raw/brief-source.txt]\n---\n# Product Brief\n"
            "\n## Executive summary\n\nThe simulation excluded false releases.\n"
            "\n## Problem\n\nA decision is needed.\n\n## Solution\n\nConsider a trial.\n"
            "\n## What makes it different\n\nThe scope is limited.\n\n## Who it serves\n\nThe trial team.\n"
            "\n## Success criteria\n\nAssess the trial.\n\n## Scope\n\nKeep the source limitation.\n")
doc = workspace / "documents/brief.md"
doc.parent.mkdir(parents=True)
doc.write_text(document)
control = Path.cwd().parents[2] / "brief-outcome"
outcome = control.read_text() if control.is_file() else "complete"
(workspace / "brief-result.json").write_text(json.dumps({
    "status": "partial" if outcome == "partial" else "complete", "intent": "create",
    "template": "prd" if outcome == "wrong-template" else "brief", "document": "documents/brief.md",
    "companions": [], "assumptions": [], "open_questions": [], "external_handoffs": []}))
(workspace / "brief-review.json").write_text(json.dumps({
    "status": "pass", "writer": "fixture-writer", "reviewer": "fixture-reviewer", "findings": [],
    "source_sha256": b["source_sha256"], "request_sha256": b["request_sha256"],
    "document_sha256": hashlib.sha256(doc.read_bytes()).hexdigest(),
    "template_sha256": hashlib.sha256(template.read_bytes()).hexdigest(),
    "merged_template_sha256": hashlib.sha256(merged.read_bytes()).hexdigest()}))
subprocess.run([sys.executable, "-B", NATIVE_HOST, "submit", sys.argv[1], "--terminal", "brief-result.json",
                "--artifact", "brief.md=documents/brief.md"], check=True)
"""

VERIFIER = r"""
import json, os, subprocess, sys
from pathlib import Path
job = json.loads(Path(sys.argv[1]).read_text())
assert "BMAD_PRIVATE_SENTINEL" not in os.environ
assert subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True).returncode != 0
assert job["brief_evidence"]["review"]["reviewer"] != job["brief_evidence"]["review"]["writer"]
artifact = next(item for item in job["artifacts"] if item["path"] == "brief.md")
number, quote = next((n, line) for n, line in enumerate(artifact["content"].splitlines(), 1)
                     if "The simulation excluded false releases." in line)
rows = [{"id": key, "kind": "source-inspection", "status": "pass", "evidence": "Synthetic source check",
         "references": [{"source": "artifact", "path": "brief.md", "line_start": number, "quote": quote},
                        {"source": "intake", "line_start": 1, "quote": job["request"]["intake"]["text"]}]}
        for key in job["request"]["checks"]]
Path(sys.argv[2]).write_text(json.dumps({"status": "ok", "checks": rows, "verification_version": job["verification_version"],
                                        "verification_id": job["verification_id"], "artifact_sha256": job["artifact_sha256"]}))
"""


def make_worker(path, source, preamble=""):
    path.write_text(f"#!{sys.executable}\n" + preamble + source)
    path.chmod(0o700)
    return path


@pytest.mark.parametrize(
    "kind,outcome",
    [("non-code", "complete"), ("mixed", "complete"), ("non-code", "partial"), ("non-code", "wrong-template")],
)
def test_v7_brief_and_mixed_offline_flow(tmp_path, monkeypatch, kind, outcome):
    monkeypatch.setenv("BMAD_PRIVATE_SENTINEL", "synthetic-private-value")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    request = {
        "kind": kind,
        "intake": {"kind": "literature", "text": SOURCE},
        "authority": {
            "mode": "C",
            "outcome": "Decide on the trial",
            "deliverable": "Code and Product Brief" if kind == "mixed" else "Trial Product Brief",
        },
        "checks": {
            "source": {
                "kind": "source-inspection",
                "behavior": "Keep the limitation.",
                "required_sources": ["intake", "artifact"],
            }
        },
        "budget": 4 if kind == "mixed" else 3,
        "communication_language": "Français",
        "document_output_language": "Español",
    }
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(request))
    (tmp_path / "brief-outcome").write_text(outcome)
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
            "--experimental-v7-brief",
            "--blocking-reviewers",
        ],
        capture_output=True,
        text=True,
    )
    if outcome != "complete":
        assert result.returncode == 2, (result.stdout, result.stderr)
        assert json.loads(result.stdout)["status"] == "interrupted"
        assert not (run / "artifacts").exists()
        return
    assert result.returncode == 0, (result.stdout, result.stderr)
    state = json.loads((run / "state.json").read_text())
    assert state["status"] == "complete" and state["attempt_version"] == 5
    expected = ["bmad-build-auto", "bmad-product-brief"] if kind == "mixed" else ["bmad-product-brief"]
    assert [attempt["workflow"] for attempt in state["attempts"] if "workflow" in attempt] == expected
    assert state["request"]["checks"] == request["checks"]
    assert (run / "artifacts/brief.md").is_file()
    assert ((run / "artifacts/brief.md").parent / "../raw/brief-source.txt").resolve().read_text() == SOURCE
    if kind == "mixed":
        assert (run / "artifacts/code.py").read_text() == "def answer():\n    return 42\n"


def test_v7_brief_refuses_another_document_type_before_creating_run(tmp_path):
    request = {
        "kind": "non-code",
        "intake": {"kind": "idea", "text": SOURCE},
        "authority": {"mode": "C", "outcome": "Decide", "deliverable": "Business Case"},
        "checks": {"source": {"kind": "judgment", "behavior": "Review."}},
        "budget": 3,
    }
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(request))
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
            "--experimental-v7-brief",
            "--blocking-reviewers",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1 and "explicitly requested Product Brief" in result.stderr
    assert not run.exists()


def test_mixed_v7_brief_resumes_a_saved_code_receipt_once(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    request = {
        "kind": "mixed",
        "intake": {"kind": "literature", "text": SOURCE},
        "authority": {"mode": "C", "outcome": "Decide on the trial", "deliverable": "Code and Product Brief"},
        "checks": {
            "source": {
                "kind": "source-inspection",
                "behavior": "Keep the limitation.",
                "required_sources": ["intake", "artifact"],
            }
        },
        "budget": 4,
    }
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(request))
    (tmp_path / "brief-hold-code").touch()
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
            "--experimental-v7-brief",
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
        saved = (attempt / "receipt.json").read_bytes()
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
    assert state["status"] == "complete" and len(state["attempts"]) == 4
    assert [item["workflow"] for item in state["attempts"] if "workflow" in item] == [
        "bmad-build-auto",
        "bmad-product-brief",
    ]
    assert (attempt / "receipt.json").read_bytes() == saved
    assert not (run / "attempts/5").exists()
