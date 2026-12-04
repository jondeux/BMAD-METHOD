import json
import os
import shutil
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
SOURCE = "The team approved the Tuesday trial."

NATIVE_WORKER = r"""
import hashlib, json, os, subprocess, sys, time, tomllib
from pathlib import Path
job = json.loads(Path(sys.argv[1]).read_text())
assert "BMAD_PRIVATE_SENTINEL" not in os.environ
b = job["source_binding"]
workspace = Path.cwd() / "workspace"
config = tomllib.loads((workspace / "_bmad/config.toml").read_text())["core"]
assert all(config[key] == value for key, value in job["native_languages"].items())
raw = workspace / "raw" / (b["source_id"] + ".txt")
assert raw.read_text() == "The team approved the Tuesday trial."
assert os.environ["GIT_CEILING_DIRECTORIES"] == str(workspace.parent)
assert subprocess.run(["git", "-C", str(workspace), "rev-parse", "--show-toplevel"],
                      capture_output=True).returncode != 0
note = ("---\ntitle: Trial decision\ndescription: Cited trial decision\ntemplate: meeting\n"
        "ingested: 2026-12-03\nsource: ../../raw/transcript-1.txt\nsource_id: transcript-1\n"
        f"source_sha256: {b['source_sha256']}\nsource_snapshot_sha256: {b['intake_sha256']}\n---\n"
        "# Trial decision\n\n## Summary\n\nThe trial was approved. [transcript-1:L1-L1] No participants are named.\n"
        "\n## Decisions\n\n- The Tuesday trial was approved. [transcript-1:L1-L1]\n"
        "\n## Action items\n\nNo owner, due date, or additional action is stated.\n\n## Open questions\n\nNone stated.\n"
        "\n## Discussion\n\nNone stated.\n")
note_path = workspace / "_bmad-output/notes/transcript-1.md"
note_path.parent.mkdir(parents=True, exist_ok=True)
note_path.write_text(note)
template = "_bmad/v7-ingest/template-meeting.md"
(workspace / "ingest-result.json").write_text(json.dumps({
    "note": "_bmad-output/notes/transcript-1.md", "raw": "raw/transcript-1.txt",
    "template": template, "unclear": 0}))
(workspace / "ingest-review.json").write_text(json.dumps({
    "status": "pass", "writer": "fixture-writer", "reviewer": "fixture-reviewer", "findings": [],
    "source_sha256": b["source_sha256"], "source_snapshot_sha256": b["intake_sha256"],
    "note_sha256": hashlib.sha256(note.encode()).hexdigest(),
    "template_sha256": hashlib.sha256((workspace / template).read_bytes()).hexdigest()}))
subprocess.run([sys.executable, "-B", NATIVE_HOST, "submit", sys.argv[1], "--terminal", "ingest-result.json",
                "--artifact", "notes/transcript-1.md=_bmad-output/notes/transcript-1.md"], check=True)
control = Path.cwd().parents[2] / "ingest-tamper"
if control.is_file() and control.read_text() == "after-build":
    raw.write_text("changed source")
if (Path.cwd().parents[2] / "ingest-hold").is_file():
    Path("worker-held").touch()
    while not Path("release").exists():
        time.sleep(0.02)
"""

VERIFY_WORKER = r"""
import json, os, subprocess, sys
from pathlib import Path
job = json.loads(Path(sys.argv[1]).read_text())
assert "BMAD_PRIVATE_SENTINEL" not in os.environ
assert job["phase"] == "verify"
assert subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True).returncode != 0
assert job["ingest_evidence"]["review"]["writer"] != job["ingest_evidence"]["review"]["reviewer"]
assert job["ingest_evidence"]["source_binding"]["source_id"] == "transcript-1"
artifact = job["artifacts"][0]
lines = artifact["content"].splitlines()
number, quote = next((n, line) for n, line in enumerate(lines, 1) if "[transcript-1:L1-L1]" in line)
intake = job["request"]["intake"]["text"].splitlines()
source_line = intake.index("The team approved the Tuesday trial.") + 1
rows = [{"id": key, "kind": "source-inspection", "status": "pass", "evidence": "Synthetic check",
         "references": [{"source": "artifact", "path": artifact["path"], "line_start": number, "quote": quote},
                        {"source": "intake", "line_start": source_line, "quote": intake[source_line - 1]}]}
        for key in job["request"]["checks"]]
result = {"status": "ok", "checks": rows, "verification_version": job["verification_version"],
          "verification_id": job["verification_id"], "artifact_sha256": job["artifact_sha256"]}
control = Path.cwd().parents[2] / "ingest-tamper"
if control.is_file() and control.read_text() == "during-verify":
    (Path(sys.argv[1]).parents[2] / "raw/transcript-1.txt").write_text("changed source")
Path(sys.argv[2]).write_text(json.dumps(result))
"""


def command(*args, expected=0):
    result = subprocess.run([sys.executable, "-B", str(RUNNER), *map(str, args)], capture_output=True, text=True)
    assert result.returncode == expected, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def workers(directory):
    native = directory / "native-worker"
    native.write_text(f"#!{sys.executable}\nNATIVE_HOST = {str(SCRIPTS / 'native_host.py')!r}\n" + NATIVE_WORKER)
    native.chmod(0o700)
    verifier = directory / "verify-worker"
    verifier.write_text(f"#!{sys.executable}\n" + VERIFY_WORKER)
    verifier.chmod(0o700)
    return native, verifier


@pytest.fixture
def intake():
    return {
        "text": "Turn the supplied transcript into a cited note.",
        "route_id": "sources",
        "subtype": "ingest-note",
        "kind": "non-code",
        "authority": {
            "mode": "C",
            "outcome": "Produce a cited transcript note",
            "deliverable": "Cited transcript note",
        },
        "checks": {
            "source_note_fidelity": {
                "kind": "source-inspection",
                "behavior": "Cite the source.",
                "required_sources": ["intake", "artifact"],
            }
        },
        "sources": [{"id": "transcript-1", "excerpt": SOURCE, "readable": True}],
        "budget": 3,
        "communication_language": "Français",
        "document_output_language": "Español",
    }


@pytest.mark.parametrize("original_fixture", [False, True])
def test_saved_ingest_gate_resumes_without_reclassification(tmp_path, intake, original_fixture, monkeypatch):
    monkeypatch.setenv("BMAD_PRIVATE_SENTINEL", "synthetic-private-value")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    request = tmp_path / "intake.json"
    request.write_text(json.dumps(intake))
    run = tmp_path / "run"
    if original_fixture:
        shutil.copytree(Path(__file__).parent / "fixtures/v041-ingest-saved-run", run)
        (run / "attempts").mkdir(exist_ok=True)
        initial = command("status", run)
        intake = json.loads((run / "state.json").read_text())["intake"]
    else:
        initial = command("start", run, "--intake", request, expected=2)
    assert initial["intake_gate"]["code"] == "unsupported-selection"
    original = json.loads((run / "state.json").read_text())
    no_native = command("resume", run, "--experimental-ingest", expected=2)
    assert no_native["intake_gate"]["code"] == "native-unavailable"
    native, verifier = workers(tmp_path)
    no_verifier = command("resume", run, "--experimental-ingest", "--native-worker", native, expected=2)
    assert no_verifier["intake_gate"]["code"] == "checker-unavailable"
    complete = command("resume", run, "--experimental-ingest", "--verify-worker", verifier)
    state = json.loads((run / "state.json").read_text())
    assert (complete["status"], complete["dispatched"], state["attempt_version"]) == ("complete", 2, 3)
    assert state["run_id"] == original["run_id"] and state["intake_revision"] == original["intake_revision"] == 1
    assert state["request"]["authority"] == intake["authority"] and state["request"]["checks"] == intake["checks"]
    assert (run / "raw/transcript-1.txt").read_text() == SOURCE
    assert (run / "artifacts/notes/transcript-1.md").is_file()
    assert {
        path.relative_to(run / "artifacts").as_posix() for path in (run / "artifacts").rglob("*") if path.is_file()
    } == {"notes/transcript-1.md"}
    assert [attempt["phase"] for attempt in state["attempts"]] == ["build", "verify"]


@pytest.mark.parametrize(
    ("sources", "reason"),
    [
        ([], "source-count"),
        ([{"id": "transcript-1", "excerpt": ""}], "unreadable-source"),
        ([{"id": "transcript-1", "readable": False}], "unreadable-source"),
        ([{"id": "transcript-1", "excerpt": SOURCE}, {"id": "extra", "excerpt": "Extra"}], "source-count"),
    ],
)
def test_ingest_requires_one_readable_source(tmp_path, intake, sources, reason):
    intake["sources"] = sources
    request = tmp_path / "intake.json"
    request.write_text(json.dumps(intake))
    paused = command("start", tmp_path / "run", "--intake", request, "--experimental-ingest", expected=2)
    assert (paused["status"], paused["intake_gate"]["code"], paused["dispatched"]) == ("answer-required", reason, 0)


@pytest.mark.parametrize("subtype", ["research-process", "maintained-document"])
def test_adjacent_source_routes_remain_held(tmp_path, intake, subtype):
    intake["subtype"] = subtype
    request = tmp_path / "intake.json"
    request.write_text(json.dumps(intake))
    paused = command("start", tmp_path / "run", "--intake", request, "--experimental-ingest", expected=2)
    assert (paused["intake_gate"]["code"], paused["dispatched"]) == ("unsupported-selection", 0)


@pytest.mark.parametrize("mode", ["A", "B"])
def test_ingest_respects_owner_authority(tmp_path, intake, mode):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    intake["authority"] = {"mode": mode, "outcome": "Produce a cited transcript note"}
    if mode == "B":
        intake["authority"].update(
            deliverable="Cited transcript note", boundaries={"allowed_output_classes": ["non-code"]}
        )
    request = tmp_path / "intake.json"
    request.write_text(json.dumps(intake))
    native, verifier = workers(tmp_path)
    run = tmp_path / "run"
    args = (
        "start",
        run,
        "--intake",
        request,
        "--experimental-ingest",
        "--native-worker",
        native,
        "--verify-worker",
        verifier,
    )
    if mode == "A":
        proposal = command(*args, expected=2)
        assert proposal["status"] == "approval-required" and proposal["dispatched"] == 0
        assert proposal["proposal"]["route"]["deliverable"] == "Cited source note"
        complete = command("resume", run, "--experimental-ingest", "--approve", proposal["proposal"]["id"])
    else:
        complete = command(*args)
    assert (complete["status"], complete["dispatched"]) == ("complete", 2)


def test_late_ingest_receipt_is_adopted_once(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    run = tmp_path / "run"
    shutil.copytree(Path(__file__).parent / "fixtures/v041-ingest-saved-run", run)
    (run / "attempts").mkdir(exist_ok=True)
    native, verifier = workers(tmp_path)
    (tmp_path / "ingest-hold").touch()
    process = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(RUNNER),
            "resume",
            str(run),
            "--experimental-ingest",
            "--native-worker",
            str(native),
            "--verify-worker",
            str(verifier),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    attempt = run / "attempts/1"
    try:
        deadline = time.monotonic() + 30
        while not (attempt / "worker-held").exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        saved_receipt = (attempt / "receipt.json").read_bytes()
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
    assert json.loads(resumed.stdout)["dispatched"] == 2
    state = json.loads((run / "state.json").read_text())
    assert state["status"] == "complete" and state["intake_revision"] == 1
    assert state["attempts"][0]["receipt_source"] == "resumed-controller"
    assert (attempt / "receipt.json").read_bytes() == saved_receipt
    assert not (run / "attempts/3").exists()


@pytest.mark.parametrize("tamper", ["after-build", "during-verify"])
def test_changed_source_cannot_be_published(tmp_path, intake, tamper):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    request = tmp_path / "intake.json"
    request.write_text(json.dumps(intake))
    run = tmp_path / "run"
    native, verifier = workers(tmp_path)
    (tmp_path / "ingest-tamper").write_text(tamper)
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(RUNNER),
            "start",
            str(run),
            "--intake",
            str(request),
            "--experimental-ingest",
            "--native-worker",
            str(native),
            "--verify-worker",
            str(verifier),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert json.loads(result.stdout)["status"] == "interrupted"
    assert not (run / "artifacts").exists()
