import fcntl
import hashlib
import json
import os
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from zipfile import ZipFile

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
RUNNER = SCRIPTS / "deliver.py"
NATIVE_HOST = SCRIPTS / "native_host.py"
REPO = SCRIPTS.parents[3]
INTAKE_CASES = Path(__file__).with_name("fixtures") / "intake-route-cases.json"
LEGACY_BASELINE = json.loads(INTAKE_CASES.read_text())["legacy_baseline"]
AVAILABILITY_SQL = (
    "SELECT NOT EXISTS (SELECT 1 FROM bookings WHERE room_id = :room_id "
    "AND starts_at < ends_at AND starts_at < :requested_end AND :requested_start < ends_at);\n"
)
BRIEF_LIMITATION = "The simulation excluded false releases."
SQLITE_CHECK = """\
from pathlib import Path
import sqlite3
import sys

query = Path(sys.argv[1]).read_text()
with sqlite3.connect(":memory:") as db:
    db.execute("CREATE TABLE bookings(room_id TEXT, starts_at INTEGER, ends_at INTEGER)")
    db.execute("INSERT INTO bookings VALUES ('A', 600, 660)")
    db.commit()
    allowed = (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ)
    db.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY)
    for start, end, expected in [(630, 690, 0), (540, 600, 1), (660, 720, 1)]:
        actual = db.execute(query, {"room_id": "A", "requested_start": start, "requested_end": end}).fetchone()
        assert actual == (expected,), (start, end, actual)
print("SQLite confirmed overlap and adjacent boundaries")
"""
TYPED_CHECKS = {
    "booking": {"kind": "executable", "behavior": "Reject overlap and allow adjacent intervals"},
    "caveat": {"kind": "source-inspection", "behavior": "State that the simulation excluded false releases"},
    "decision": {"kind": "judgment", "behavior": "Make the proposed decision easy to find"},
}
FIXTURE = r"""
from pathlib import Path
import os
import subprocess
import sys
import time

from deliver import digest, read_json, write_json

job_file, receipt_file = map(Path, sys.argv[1:])
job = read_json(job_file)
if job.get("intake_version") == 1:
    scenario = job["intake"]["text"].splitlines()[0]
    assert job["phase"] == "route" and job["attempt_version"] == 2
    assert "request" not in job and "authority" not in job["intake"]
    assert any(route["id"] == "small" for route in job["routes"])
    result = {
        "status": "ok", "run_id": job["run_id"], "attempt": job["attempt"],
        "intake_revision": job["intake_revision"], "route_id": "small", "subtype": "code",
    }
    if scenario == "intake-defer" and not job["answers"]:
        result.update(route_id=None)
        result.pop("subtype")
    if scenario == "intake-stale":
        result.update(intake_revision=job["intake_revision"] - 1)
    if scenario == "intake-unknown-route":
        result.update(route_id="made-up-route")
    if scenario == "intake-wrong-subtype":
        result.update(subtype="prd")
    if scenario == "intake-injected-field":
        result.update(workflows=["untrusted-executable"])
    if scenario == "intake-document":
        result.update(route_id="thinking", subtype="product-brief")
    if scenario == "intake-mixed":
        result.update(subtype="code-and-product-brief")
    if scenario == "intake-route-only":
        result.pop("subtype")
    if scenario == "intake-no-receipt":
        sys.exit(0)
    write_json(receipt_file, result)
    sys.exit(0)
request = job["request"]
phase = job["phase"]
scenario = request["intake"]["text"].splitlines()[0]
workflow = job.get("native_workflow")
code = request["kind"] == "code" or (scenario == "legacy-baseline" and workflow == "bmad-build-auto")
name = "Booking prototype" if code else "Director decision brief"
route = {
    "deliverable": name,
    "workflows": job.get("native_workflows", ["bmad-build-auto" if code else "bmad-product-brief"]),
    "rationale": "The local deliverable preserves the specified behavior.",
    "assumptions": [],
}


def hold():
    Path("worker-held").touch()
    for _ in range(500):
        if Path("release").exists():
            return
        time.sleep(.02)
    raise RuntimeError("test never released worker")


def typed_result():
    artifacts = {item["path"]: item["content"] for item in job["artifacts"]}
    hashes = {path: digest(content.encode()) for path, content in artifacts.items()}
    assert job["artifact_sha256"] == hashes
    if scenario == "evidence-checker-fault" and not (job_file.parents[3] / "checker-repaired").is_file():
        return {
            "status": "checker-fault", "error": "The checker configuration is missing.",
            "diagnostic_code": "configuration",
            "verification_version": 2, "verification_id": job["verification_id"], "artifact_sha256": hashes,
        }
    rows = []
    for check_id, check in request["checks"].items():
        kind = check["kind"]
        row = {"id": check_id, "kind": kind, "status": "pass"}
        if kind == "executable":
            path = Path("availability.sql")
            path.write_bytes(artifacts[path.name].encode())
            process = subprocess.run(
                [sys.executable, "-B", "-c", SQLITE_CHECK, path.name], capture_output=True, text=True
            )
            row.update(
                status="pass" if process.returncode == 0 else "fail",
                evidence=process.stdout.strip() or process.stderr.strip(),
                observation={"argv": process.args, "exit_code": process.returncode,
                             "stdout": process.stdout, "stderr": process.stderr},
            )
            if scenario == "evidence-prose":
                row.pop("observation")
                row["evidence"] = "OK"
            if scenario == "evidence-failed-exit":
                row["observation"]["exit_code"] = 1
            if scenario in ("evidence-repair", "intake-repair") and job["attempt"] == 3:
                row.update(status="fail", evidence="Fixture requests a rebuild.")
        elif kind == "source-inspection":
            path, content = next((path, content) for path, content in artifacts.items() if path.endswith(".md"))
            first, quote = next(
                (index, line) for index, line in enumerate(content.splitlines(), 1) if "false releases" in line
            )
            references = [{"source": "artifact", "path": path, "line_start": first, "quote": quote}]
            if scenario.startswith("evidence") or "intake" in check.get("required_sources", []):
                line = request["intake"]["text"].splitlines().index(BRIEF_LIMITATION) + 1
                references.append({
                    "source": "intake", "line_start": line, "line_end": line, "quote": BRIEF_LIMITATION,
                })
            if scenario == "evidence-missing-reference":
                references[0]["path"] = "../brief.md"
            if scenario == "evidence-wrong-quote":
                references[0]["quote"] = "The simulation included false releases."
            if scenario == "evidence-intake-only":
                references = references[1:]
            row.update(evidence="The observed brief preserves the source limitation.", references=references)
        else:
            row["evidence"] = "The proposed decision is the first line of the brief."
        rows.append(row)
    if scenario == "evidence-stale":
        hashes["availability.sql"] = "0" * 64
    verification_id = "previous-verification" if scenario == "evidence-replayed" else job["verification_id"]
    return {
        "status": "ok", "verification_version": 2, "verification_id": verification_id,
        "artifact_sha256": hashes, "checks": rows,
    }


if phase == "route":
    result = {"status": "ok", **route}
    if scenario == "unlisted-initial":
        result["deliverable"] = "Video presentation"
    if scenario == "different-initial-class":
        result["kind"] = "code"
    if scenario == "conflicting-initial-workflow":
        result["workflows"] = ["bmad-build-auto"]
elif phase == "build":
    if scenario == "stakeholder" and not job["answers"]:
        result = {"status": "blocked", "question": "Who owns the trial decision?"}
    elif scenario.startswith("replacement") and job["route"]["deliverable"] == name:
        result = {"status": "replace", **route, "deliverable": "One-page decision memo"}
        if scenario == "replacement-video":
            result["deliverable"] = "Video presentation"
        if scenario == "replacement-class":
            result["kind"] = "code"
        if scenario == "replacement-same-class":
            result["kind"] = request["kind"]
        if scenario == "replacement-workflow":
            result["workflows"] = ["custom-workflow", "bmad-build-auto"]
    elif scenario == "invalid-path":
        result = {"status": "ok", "artifacts": [{"path": "../escape", "content": "invalid"}]}
    elif workflow and (scenario.startswith("intake-") or request["intake"].get("kind") == "literature" and scenario.startswith("Source ")):
        path, content = (
            ("availability.sql", AVAILABILITY_SQL)
            if workflow == "bmad-build-auto" else ("brief.md", "Decision: trial manual recovery.\n" + BRIEF_LIMITATION + "\n")
        )
        if scenario == "intake-repair" and job["verification"]:
            content += "-- Rebuilt from the previous result.\n"
        result = {"status": "ok", "artifacts": [{"path": path, "content": content}]}
    elif scenario.startswith("evidence"):
        sql = AVAILABILITY_SQL
        if scenario == "evidence-repair" and job["verification"]:
            sql += "-- Rebuilt from the previous result.\n"
        result = {"status": "ok", "artifacts": [
            {"path": "availability.sql", "content": sql},
            {"path": "brief.md", "content": "Decision: trial manual recovery.\n" + BRIEF_LIMITATION + "\n"},
        ]}
    elif code:
        result = {"status": "ok", "artifacts": [{
            "path": "booking.py",
            "content": "def conflict(first, second):\n    return first[0] < second[1] and second[0] < first[1]\n",
        }]}
    else:
        repaired = bool(job["verification"])
        limitation = "The simulation omitted false releases."
        content = "Decision: trial manual recovery. Proposed owner: facilities director.\n"
        if scenario != "repair" or repaired:
            content += limitation + "\n"
        result = {"status": "ok", "artifacts": [{"path": "decision/brief.md", "content": content}]}
elif phase == "verify" and job.get("verification_version") == 2:
    result = typed_result()
elif phase == "verify":
    check_id, = request["checks"]
    artifact = job["artifacts"][-1]
    content = artifact["content"]
    if code:
        snapshot = Path("booking.py")
        snapshot.write_text(content)
        process = subprocess.run(
            [sys.executable, "-B", "-c",
             "from booking import conflict; "
             "assert conflict((9, 11), (10, 12)); "
             "assert not conflict((9, 11), (11, 12)); print('overlap and adjacency verified')"],
            capture_output=True, text=True,
        )
        observed = process.stdout.strip() or process.stderr.strip()
        verdict = "pass" if process.returncode == 0 else "fail"
    else:
        observed = next((line for line in content.splitlines() if "omitted false releases" in line), "")
        verdict = "pass" if observed else "inapplicable"
        observed = observed or "The fixture found no discussion of false releases."
    if scenario == "checker-repair" and not (job_file.parents[3] / "checker-repaired").is_file():
        verdict, observed = "fail", "The checker needs a configuration repair."
    result = {"status": "ok", "checks": [{"id": check_id, "status": verdict, "evidence": observed}]}
    if scenario == "declared-checker-fault" and not (job_file.parents[3] / "checker-repaired").is_file():
        result = {"status": "checker-fault", "error": "The checker configuration is missing."}
    if scenario == "repair-then-checker-fault":
        if job["attempt"] == 3:
            result["checks"][0].update(status="fail", evidence="The first build needs a repair.")
        elif job["attempt"] == 5:
            result = {"status": "checker-fault", "error": "The repaired build could not be checked."}
else:
    raise AssertionError(phase)

if phase == "build" and workflow and (
    scenario == "legacy-baseline" or scenario.startswith(("intake-", "Source "))
):
    # These synthetic workers test the receipt protocol with matching evidence files.
    artifact, = result["artifacts"]
    evidence = Path("artifact-evidence")
    evidence.write_bytes(artifact["content"].encode())
    result["native"] = {
        "workflow": workflow,
        "status": "built" if workflow == "bmad-build-auto" else "complete",
        "evidence": {evidence.name: digest(evidence.read_bytes())},
    }
    if job.get("verification_version") == 2:
        result["native"]["artifact_sources"] = {artifact["path"]: evidence.name}

hold_phase = os.environ.get("BMAD_TEST_HOLD")
if hold_phase == f"{phase}:before":
    hold()
    sys.exit(75)
write_json(receipt_file, result)
if hold_phase == f"{phase}:after":
    hold()
"""


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    worker = tmp_path / "fixture-worker"
    worker.write_text(
        f"#!{sys.executable}\n"
        f"AVAILABILITY_SQL = {AVAILABILITY_SQL!r}\n"
        f"BRIEF_LIMITATION = {BRIEF_LIMITATION!r}\n"
        f"SQLITE_CHECK = {SQLITE_CHECK!r}\n" + FIXTURE.lstrip()
    )
    worker.chmod(0o700)
    monkeypatch.setenv("PYTHONPATH", str(SCRIPTS))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.delenv("BMAD_TEST_HOLD", raising=False)
    return tmp_path


def prepare(
    workspace,
    *,
    kind="non-code",
    mode="C",
    scenario="baseline",
    budget=3,
    authority=None,
    checks=None,
    timeout=15,
    languages=None,
):
    request = workspace / "request.json"
    if checks is None:
        checks = (
            {"booking": "Reject overlap and allow adjacent intervals"}
            if kind == "code"
            else {"caveat": "State that the simulation omitted false releases"}
        )
    request.write_text(
        json.dumps(
            {
                "kind": kind,
                "intake": {"kind": "idea" if kind == "code" else "literature", "text": scenario},
                "authority": {
                    "mode": mode,
                    "outcome": "Resolve a booking trial question",
                    "deliverable": "Booking prototype" if kind == "code" else "Director decision brief",
                    "limits": ["Keep artifacts local", "Retain the specified booking behavior or study caveat"],
                    **(authority or {}),
                },
                "checks": checks,
                "budget": budget,
                "timeout_seconds": timeout,
                **(languages or {}),
            }
        )
    )
    return ["start", str(workspace / "run"), "--request", str(request), "--worker", str(workspace / "fixture-worker")]


def launch(*args, runner=RUNNER):
    return subprocess.Popen(
        [sys.executable, "-B", str(runner), *args], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )


def command(*args, expect=0, runner=RUNNER):
    with launch(*args, runner=runner) as process:
        stdout, stderr = process.communicate(timeout=20)
        assert process.returncode == expect, (stdout, stderr)
        return json.loads(stdout) if stdout else stderr


def state(run):
    return json.loads((run / "state.json").read_text())


def wait_for(path):
    deadline = time.monotonic() + 10
    while not path.exists():
        assert time.monotonic() < deadline, path
        time.sleep(0.02)


def archived_runner(workspace):
    archive_path = REPO / LEGACY_BASELINE["archive"]
    assert hashlib.sha256(archive_path.read_bytes()).hexdigest() == LEGACY_BASELINE["archive_sha256"]
    with ZipFile(archive_path) as package:
        for name in ("deliver.py", "run_metrics.py", "run_telemetry.py"):
            package.extract(f"skills/bmad-deliver/scripts/{name}", workspace)
    return workspace / "skills" / "bmad-deliver" / "scripts" / "deliver.py"


@pytest.mark.parametrize("case", LEGACY_BASELINE["cases"], ids=["code", "product-brief", "mixed"])
def test_resume_saved_v030_run(workspace, monkeypatch, case):
    legacy_runner = archived_runner(workspace)
    monkeypatch.setenv("PYTHONPATH", str(legacy_runner.parent))

    checks = {"caveat": {"kind": "source-inspection", "behavior": "Preserve the source limitation."}}
    args = prepare(
        workspace,
        kind=case["kind"],
        mode=case["mode"],
        budget=case["initial_budget"],
        scenario="legacy-baseline",
        checks=checks if case["verification_version"] == 2 else None,
    )
    run = workspace / "run"
    result = command(*args, "--native-worker", str(workspace / "fixture-worker"), expect=2, runner=legacy_runner)
    assert {key: result[key] for key in case["pending"]} == case["pending"]
    before = (run / "state.json").read_bytes()
    saved_request = state(run)["request"]
    inspected = command("status", str(run))
    assert {key: inspected[key] for key in case["pending"]} == case["pending"]
    assert (run / "state.json").read_bytes() == before
    for field in ("route", "proposal", "verification_version"):
        assert inspected.get(field) == result.get(field)

    completed = command("resume", str(run), *case["resume"])
    assert completed["status"] == "complete"
    assert completed["dispatched"] == len(case["workflows"]) + 2
    assert completed["verification_version"] == case["verification_version"]
    assert state(run)["request"] == saved_request
    assert state(run)["attempt_version"] == 1
    assert [item["workflow"] for item in completed["native_runs"]] == case["workflows"]
    assert {item["id"]: item["status"] for item in completed["verification"]} == dict.fromkeys(
        saved_request["checks"], "pass"
    )
    assert completed["artifact_sha256"] == case["artifact_sha256"]
    if case["verification_version"] == 2:
        assert completed["verification_artifact_sha256"] == case["artifact_sha256"]
    for name, digest in case["artifact_sha256"].items():
        assert hashlib.sha256((run / "artifacts" / name).read_bytes()).hexdigest() == digest


CODE_INTAKE = {
    "text": "intake-code\nPrivate booking requirements.",
    "kind": "code",
    "authority": {"mode": "C", "outcome": "Check booking availability", "deliverable": "Availability query"},
    "checks": {"booking": TYPED_CHECKS["booking"]},
    "budget": 3,
}


def intake_args(workspace, intake, *, worker=True, verifier=True, native=True):
    path = workspace / "raw-intake"
    path.write_text(intake if isinstance(intake, str) else json.dumps(intake))
    executable = str(workspace / "fixture-worker")
    args = ["start", str(workspace / "run"), "--intake", str(path)]
    for flag, enabled in (("--worker", worker), ("--native-worker", native), ("--verify-worker", verifier)):
        if enabled:
            args.extend((flag, executable))
    return args


def start_intake(workspace, intake=CODE_INTAKE, *, expect=0, worker=True, verifier=True, native=True):
    args = intake_args(workspace, intake, worker=worker, verifier=verifier, native=native)
    return command(*args, expect=expect)


def update_intake(workspace, updates, *, expect=0):
    path = workspace / "intake-update.json"
    path.write_text(json.dumps(updates))
    return command("resume", str(workspace / "run"), "--intake-update", str(path), expect=expect)


def test_raw_intake_delivers_typed_artifact_after_one_classification(workspace):
    run = workspace / "run"
    result = start_intake(workspace)
    assert result["status"] == "complete"
    assert result["dispatched"] == 3
    assert not result["canonical_request_pending"]
    assert result["classification"] == {
        "route_id": "small",
        "subtype": "code",
        "source": "classifier",
        "intake_revision": 1,
    }
    saved = state(run)
    assert saved["attempt_version"] == 2
    assert saved["request"]["checks"] == CODE_INTAKE["checks"]
    assert saved["request"]["authority"] == CODE_INTAKE["authority"]
    assert saved["execution_plan"]["workflows"] == ["bmad-build-auto"]
    assert (run / "artifacts" / "availability.sql").read_text() == AVAILABILITY_SQL
    assert result["verification"][0]["observation"]["stdout"].startswith("SQLite confirmed")
    assert result["verification_artifact_sha256"] == result["artifact_sha256"]
    telemetry = (run / "telemetry.json").read_text()
    assert "Private booking requirements" not in telemetry and "Availability query" not in telemetry


@pytest.mark.parametrize("receipt_timing", ["before", "after"])
def test_raw_typed_verification_recovers_from_controller_death(workspace, monkeypatch, receipt_timing):
    run = workspace / "run"
    attempt = run / "attempts" / "3"
    verify_receipt = attempt / "receipt.json"
    build_receipt = run / "attempts" / "2" / "receipt.json"
    intake = {**CODE_INTAKE, "budget": 4}
    committed = receipt_timing == "after"
    monkeypatch.setenv("BMAD_TEST_HOLD", f"verify:{receipt_timing}")
    with launch(*intake_args(workspace, intake)) as controller:
        try:
            wait_for(attempt / "worker-held")
            build = build_receipt.read_bytes()
            job = json.loads((attempt / "job.json").read_text())
            assert verify_receipt.exists() == committed
            receipt = verify_receipt.read_bytes() if committed else None
        finally:
            controller.kill()
            controller.wait(timeout=5)
            (attempt / "release").touch()
    monkeypatch.delenv("BMAD_TEST_HOLD")
    with (run / ".lock").open("a") as lock:
        deadline = time.monotonic() + 5
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                assert time.monotonic() < deadline, "Verification worker still holds the run lock"
                time.sleep(0.02)

    expected_hashes = {"availability.sql": hashlib.sha256(AVAILABILITY_SQL.encode()).hexdigest()}
    assert job["artifact_sha256"] == expected_hashes == state(run)["attempts"][1]["artifact_sha256"]
    assert not (run / "artifacts").exists()
    if receipt is None:
        paused = command("resume", str(run), expect=2)
        assert (paused["status"], paused["phase"], paused["dispatched"]) == ("interrupted", "verify", 3)
        assert paused["pending_attempt"]["status"] == "no-receipt"
        assert not (run / "attempts" / "4").exists()
        result = command("resume", str(run), "--retry")
        assert result["dispatched"] == 4
        attempts = state(run)["attempts"]
        assert attempts[2]["status"] == "superseded"
        assert attempts[3]["verification_id"] != job["verification_id"]
        assert attempts[3]["retry"] == "interrupted"
    else:
        result = command("resume", str(run))
        assert result["dispatched"] == 3
        assert verify_receipt.read_bytes() == receipt
        assert command("telemetry", str(run))["usage"]["attempts"][2]["receipt_source"] == "resumed-controller"
        assert not (run / "attempts" / "4").exists()
    assert result["status"] == "complete"
    assert result["verification_artifact_sha256"] == result["artifact_sha256"] == expected_hashes
    assert [row["status"] for row in result["verification"]] == ["pass"]
    assert build_receipt.read_bytes() == build
    published = (run / "artifacts" / "availability.sql").read_bytes()
    assert hashlib.sha256(published).hexdigest() == expected_hashes["availability.sql"]


def test_new_raw_run_is_refused_by_archived_v030_reader(workspace):
    result = start_intake(workspace, "[private raw text] with Markdown punctuation", expect=2, worker=False)
    assert result["dispatched"] == 0 and result["canonical_request_pending"]
    assert result["intake_gate"]["code"] == "missing-budget"
    run = workspace / "run"
    runtime_version = subprocess.check_output([sys.executable, "-B", str(RUNNER), "--version"], text=True).strip()
    assert command("telemetry", str(run))["exporter_version"] == runtime_version
    saved = {path: path.read_bytes() for path in run.rglob("*") if path.is_file()}
    runner = archived_runner(workspace)
    for action in ("status", "resume"):
        error = command(action, str(run), runner=runner, expect=1)
        assert "unsupported attempt version" in error
        assert {path: path.read_bytes() for path in run.rglob("*") if path.is_file()} == saved


def test_archived_v041_rollback_resumes_its_saved_run(workspace, monkeypatch):
    archive = REPO / ".ai-context/delivery-beta/bmad-deliver-beta-0.4.1.zip"
    checksums = archive.with_name("autonomous-delivery-beta-0.4.1.zip.sha256").read_text().splitlines()
    published = next(line.split()[0] for line in checksums if line.split()[-1] == archive.name)
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == published
    installation = workspace / "archived"
    with ZipFile(archive) as package:
        package.extractall(installation)
    scripts = installation / "bmad-deliver/scripts"
    checked = subprocess.run(
        [sys.executable, "-B", str(scripts / "check_install.py")], capture_output=True, text=True, check=True
    )
    assert "Verified 50 installed files" in checked.stdout
    old_runner = scripts / "deliver.py"
    monkeypatch.setenv("PYTHONPATH", str(scripts))
    run = workspace / "run"
    paused = command(*prepare(workspace, kind="code", budget=2), runner=old_runner, expect=2)
    assert (paused["status"], paused["phase"], paused["dispatched"]) == ("budget-exhausted", "verify", 2)
    assert state(run)["worker"] == [str(workspace / "fixture-worker")]
    assert Path(state(run)["worker"][0]).is_file()
    saved = (run / "state.json").read_bytes()
    assert command("status", str(run))["status"] == "budget-exhausted"
    assert (run / "state.json").read_bytes() == saved
    restored = command("resume", str(run), "--budget", "3", runner=old_runner)
    assert (restored["status"], restored["dispatched"]) == ("complete", 3)
    assert (run / "artifacts/booking.py").is_file()


@pytest.mark.parametrize("protocol", [3, 4, 5])
def test_archived_v041_refuses_new_attempt_protocol_without_writing(workspace, protocol):
    archive = REPO / ".ai-context/delivery-beta/bmad-deliver-beta-0.4.1.zip"
    checksums = archive.with_name("autonomous-delivery-beta-0.4.1.zip.sha256").read_text().splitlines()
    published = next(line.split()[0] for line in checksums if line.split()[-1] == archive.name)
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == published
    installation = workspace / "archived"
    with ZipFile(archive) as package:
        package.extractall(installation)
    runner = installation / "bmad-deliver/scripts/deliver.py"
    start_intake(workspace, "Synthetic source", expect=2, worker=False)
    run = workspace / "run"
    synthetic = state(run)
    synthetic["attempt_version"] = protocol
    synthetic["execution_plan"] = {"route_id": "sources", "subtype": "ingest-note"}
    (run / "state.json").write_text(json.dumps(synthetic))
    saved = {path: path.read_bytes() for path in run.rglob("*") if path.is_file()}
    for action in ("status", "resume"):
        assert "unsupported attempt version" in command(action, str(run), runner=runner, expect=1)
        assert {path: path.read_bytes() for path in run.rglob("*") if path.is_file()} == saved


@pytest.mark.parametrize(
    "kind,route,subtype",
    [
        ("code", "small", "code"),
        ("non-code", "thinking", "product-brief"),
        ("mixed", "small", "code-and-product-brief"),
    ],
)
@pytest.mark.parametrize("budget_change", [False, True])
def test_archived_v040_raw_classifier_receipt_survives_resume(
    workspace, monkeypatch, kind, route, subtype, budget_change
):
    archive = REPO / ".ai-context/delivery-beta/bmad-deliver-beta-0.4.0.zip"
    checksums = archive.with_name("autonomous-delivery-beta-0.4.0.zip.sha256").read_text().splitlines()
    published = next(line.split()[0] for line in checksums if line.split()[-1] == archive.name)
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == published
    installation = workspace / "archived-v040"
    with ZipFile(archive) as package:
        package.extractall(installation)
    scripts = installation / "bmad-deliver/scripts"
    old_runner = scripts / "deliver.py"
    monkeypatch.setenv("PYTHONPATH", str(scripts))
    checks = {"booking": TYPED_CHECKS["booking"]} if kind == "code" else {"caveat": TYPED_CHECKS["caveat"]}
    if kind == "mixed":
        checks = TYPED_CHECKS
    names = {"code": "Availability query", "non-code": "Product Brief", "mixed": "Availability query and Product Brief"}
    intake = {
        **CODE_INTAKE,
        "text": f"intake-no-receipt\n{BRIEF_LIMITATION}",
        "kind": kind,
        "checks": checks,
        "authority": {"mode": "C", "outcome": "Check the trial", "deliverable": names[kind]},
        "budget": 1 if budget_change else (4 if kind == "mixed" else 3),
    }
    paused = command(*intake_args(workspace, intake), runner=old_runner, expect=2)
    assert paused["status"] == "interrupted" and paused["intake_revision"] == 1
    run = workspace / "run"
    job = run / "attempts/1/job.json"
    receipt = job.with_name("receipt.json")
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import json,sys; from intake_router import classification_receipt; from deliver import write_json; "
            "from pathlib import Path; job=json.loads(Path(sys.argv[1]).read_text()); "
            "write_json(Path(sys.argv[2]), classification_receipt(job,sys.argv[3],sys.argv[4]))",
            str(job),
            str(receipt),
            route,
            subtype,
        ],
        check=True,
    )
    saved = receipt.read_bytes()
    resume = ("--budget", "4" if kind == "mixed" else "3") if budget_change else ()
    completed = command("resume", run, *resume)
    assert completed["status"] == "complete"
    assert completed["classification"]["intake_revision"] == 1
    assert state(run)["request"]["checks"] == checks
    assert receipt.read_bytes() == saved
    expected = (
        ["bmad-build-auto", "bmad-product-brief"]
        if kind == "mixed"
        else ["bmad-build-auto" if kind == "code" else "bmad-product-brief"]
    )
    assert [item["workflow"] for item in completed["native_runs"]] == expected


@pytest.mark.parametrize("raw", ["null", "[1, 2]"])
def test_raw_text_that_looks_like_a_json_value_is_preserved(workspace, raw):
    paused = start_intake(workspace, raw, expect=2, worker=False)
    assert paused["intake_gate"]["code"] == "missing-budget"
    assert state(workspace / "run")["intake"] == {"text": raw}
    assert "intake must be an object" in update_intake(workspace, json.loads(raw), expect=1)


@pytest.mark.parametrize("mode", ["A", "C"])
def test_raw_approval_is_bound_to_the_current_intake_revision(workspace, mode):
    run = workspace / "run"
    owner = {**CODE_INTAKE["authority"], "mode": mode}
    first = start_intake(workspace, {**CODE_INTAKE, "authority": owner, "deliverable": "Alternative query"}, expect=2)
    assert first["status"] == "approval-required" and first["dispatched"] == 1
    assert state(run)["request"] is None
    second = update_intake(workspace, {"deliverable": "Revised query"}, expect=2)
    assert second["status"] == "approval-required" and second["dispatched"] == 1
    assert second["intake_revision"] == 2
    assert second["proposal"]["execution_plan"]["intake_revision"] == 2
    diagnostic = command("telemetry", str(run))
    error = command("resume", str(run), "--approve", first["proposal"]["id"], expect=1)
    assert "approval must name proposal" in error
    assert command("telemetry", str(run)) == diagnostic
    final = command("resume", str(run), "--approve", second["proposal"]["id"])
    assert final["dispatched"] == 3 and final["route"]["deliverable"] == "Revised query"
    assert not final["canonical_request_pending"]
    assert state(run)["approvals"] == [second["proposal"]["id"]]
    assert "intake updates require" in update_intake(workspace, {"text": "changed after freeze"}, expect=1)


def test_raw_mode_b_respects_exact_delegation_and_preserves_the_run(workspace):
    owner = {
        "mode": "B",
        "outcome": "Check availability",
        "deliverable": "Availability query",
        "boundaries": {"allowed_deliverables": ["Availability query"], "allowed_output_classes": ["code"]},
    }
    intake = {**CODE_INTAKE, "authority": owner, "deliverable": "Other query"}
    del intake["kind"]  # The only allowed output class is sufficient owner authority.
    blocked = start_intake(workspace, intake, expect=2)
    assert blocked["status"] == "answer-required" and blocked["dispatched"] == 1
    assert "outside the allowed deliverables" in blocked["question"]
    accepted = update_intake(workspace, {"deliverable": "Availability query"})
    assert accepted["status"] == "complete" and accepted["dispatched"] == 3
    assert not state(workspace / "run")["approvals"]


@pytest.mark.parametrize(
    "scenario, problem",
    [
        ("intake-stale", "stale intake revision"),
        ("intake-unknown-route", "unknown intake route ID"),
        ("intake-wrong-subtype", "unknown intake subtype"),
        ("intake-injected-field", "only the classification and its binding fields"),
    ],
)
def test_raw_classifier_receipts_cannot_change_authority_or_escape_catalog(workspace, scenario, problem):
    run = workspace / "run"
    result = start_intake(workspace, {**CODE_INTAKE, "text": scenario}, expect=2)
    assert result["status"] == "interrupted" and result["dispatched"] == 1
    assert problem in result["error"] and "classification" not in result
    assert state(run)["request"] is None
    final = update_intake(workspace, {"route_id": "small", "subtype": "code"})
    assert final["status"] == "complete" and final["dispatched"] == 3
    assert final["classification"]["source"] == "owner"


def test_raw_defer_can_resume_with_an_owner_answer_and_keep_it_private(workspace):
    run = workspace / "run"
    paused = start_intake(workspace, {**CODE_INTAKE, "text": "intake-defer", "budget": 4}, expect=2)
    assert paused["classification"]["route_id"] is None
    assert paused["status"] == "answer-required" and paused["dispatched"] == 1
    final = command("resume", str(run), "--answer", "Private owner decision")
    assert final["status"] == "complete" and final["dispatched"] == 4
    assert final["classification"]["intake_revision"] == 2
    assert "Private owner decision" not in json.dumps(command("telemetry", str(run)))


def test_raw_subtype_update_reuses_the_classified_route(workspace):
    intake = {**CODE_INTAKE, "text": "intake-route-only"}
    del intake["kind"]
    paused = start_intake(workspace, intake, expect=2)
    assert paused["intake_gate"]["code"] == "missing-subtype" and paused["dispatched"] == 1
    completed = update_intake(workspace, {"subtype": "code"})
    assert completed["status"] == "complete" and completed["dispatched"] == 3
    assert completed["classification"]["route_id"] == "small"
    assert completed["classification"]["source"] == "owner"


def test_raw_intake_pauses_for_unreadable_sources_and_unsupported_workflows(workspace):
    run = workspace / "run"
    intake = {
        "sources": [{"id": "interview-1", "readable": False}],
        "authority": {"mode": "C", "outcome": "Document the trial", "deliverable": "Product Brief"},
        "checks": {"caveat": {**TYPED_CHECKS["caveat"], "required_sources": ["artifact", "intake"]}},
        "budget": 2,
        "route_id": "thinking",
        "subtype": "prd",
    }
    unreadable = start_intake(workspace, intake, expect=2, worker=False)
    assert unreadable["status"] == "answer-required" and unreadable["dispatched"] == 0
    unsupported = update_intake(workspace, {"sources": [{"id": "interview-1", "excerpt": BRIEF_LIMITATION}]}, expect=2)
    assert unsupported["status"] == "capability-unavailable" and unsupported["dispatched"] == 0
    assert unsupported["classification"]["subtype"] == "prd"
    approved = update_intake(workspace, {"subtype": "product-brief"})
    assert approved["status"] == "complete" and approved["dispatched"] == 2
    assert state(run)["request"]["intake"]["text"] == f"Source interview-1\n{BRIEF_LIMITATION}"
    assert approved["verification"][0]["references"][1]["quote"] == BRIEF_LIMITATION


def test_raw_classifier_cannot_silently_select_a_product_brief_for_another_document(workspace):
    owner = {"mode": "C", "outcome": "Document the trial", "deliverable": "Product Requirements Document"}
    intake = {
        **CODE_INTAKE,
        "text": "intake-document",
        "kind": "non-code",
        "authority": owner,
        "checks": {"caveat": TYPED_CHECKS["caveat"]},
    }
    blocked = start_intake(workspace, intake, expect=2)
    assert blocked["status"] == "answer-required" and blocked["dispatched"] == 1
    assert blocked["intake_gate"]["code"] == "document-workflow"
    assert state(workspace / "run")["request"] is None


def test_raw_classifier_cannot_authorize_code_for_an_owner_named_prd(workspace):
    owner = {"mode": "C", "outcome": "Document the trial", "deliverable": "Product Requirements Document"}
    intake = {**CODE_INTAKE, "authority": owner}
    del intake["kind"]
    paused = start_intake(workspace, intake, expect=2)
    assert paused["status"] == "answer-required" and paused["dispatched"] == 1
    assert paused["intake_gate"]["code"] == "output-class"
    assert state(workspace / "run")["request"] is None


def test_raw_exact_product_brief_label_identifies_the_output_class(workspace):
    intake = {
        **CODE_INTAKE,
        "text": "intake-document",
        "authority": {"mode": "C", "outcome": "Document the trial", "deliverable": "Product Brief"},
        "checks": {"caveat": TYPED_CHECKS["caveat"]},
    }
    del intake["kind"]
    completed = start_intake(workspace, intake)
    assert completed["dispatched"] == 3
    assert completed["execution_plan"]["kind"] == "non-code"


def test_raw_mode_c_can_approve_an_alternative_product_brief(workspace):
    intake = {
        **CODE_INTAKE,
        "text": "intake-document",
        "authority": {"mode": "C", "outcome": "Document the trial", "deliverable": "Product Requirements Document"},
        "deliverable": "Booking trial brief",
        "checks": {"caveat": TYPED_CHECKS["caveat"]},
    }
    del intake["kind"]
    proposed = start_intake(workspace, intake, expect=2)
    assert proposed["status"] == "approval-required" and proposed["dispatched"] == 1
    assert proposed["proposal"]["route"]["workflows"] == ["bmad-product-brief"]
    completed = command("resume", str(workspace / "run"), "--approve", proposed["proposal"]["id"])
    assert completed["status"] == "complete" and completed["dispatched"] == 3


@pytest.mark.parametrize(
    "deliverable", ["Availability query and Product Brief", "Availability query and its Product Brief"]
)
def test_raw_mixed_delivery_pins_and_runs_the_catalog_workflows_in_order(workspace, deliverable):
    intake = {
        **CODE_INTAKE,
        "text": "intake-mixed",
        "kind": "mixed",
        "checks": TYPED_CHECKS,
        "budget": 4,
        "authority": {**CODE_INTAKE["authority"], "deliverable": deliverable},
    }
    if deliverable.endswith(" and Product Brief"):
        completed = start_intake(workspace, intake)
        assert completed["classification"]["source"] == "classifier"
    else:
        blocked = start_intake(workspace, intake, expect=2)
        assert blocked["intake_gate"]["code"] == "document-workflow" and blocked["dispatched"] == 1
        completed = update_intake(workspace, {"route_id": "small", "subtype": "code-and-product-brief"})
    assert completed["dispatched"] == 4
    assert completed["execution_plan"]["workflows"] == ["bmad-build-auto", "bmad-product-brief"]
    assert [item["workflow"] for item in completed["native_runs"]] == completed["execution_plan"]["workflows"]
    assert set(completed["artifact_sha256"]) == {"availability.sql", "brief.md"}


def test_raw_mode_a_proposes_a_catalog_label_and_class_for_approval(workspace):
    intake = {**CODE_INTAKE, "authority": {"mode": "A", "outcome": "Check booking availability"}}
    del intake["kind"]
    proposed = start_intake(workspace, intake, expect=2)
    assert proposed["status"] == "approval-required" and proposed["dispatched"] == 1
    assert proposed["proposal"]["route"]["deliverable"] == "Run-local code artifact"
    assert proposed["proposal"]["execution_plan"]["kind"] == "code"
    run = workspace / "run"
    completed = command("resume", str(run), "--approve", proposed["proposal"]["id"])
    assert completed["status"] == "complete" and completed["dispatched"] == 3


def test_raw_typed_checks_are_required_before_build(workspace):
    intake = {**CODE_INTAKE, "checks": {"booking": "Reject overlap"}}
    paused = start_intake(workspace, intake, expect=2, verifier=False)
    assert paused["status"] == "answer-required" and paused["dispatched"] == 1
    assert "typed checks" in paused["question"]
    no_checker = update_intake(workspace, {"checks": CODE_INTAKE["checks"]}, expect=2)
    assert no_checker["status"] == "capability-unavailable" and no_checker["dispatched"] == 1
    assert no_checker["intake_gate"]["code"] == "checker-unavailable"


@pytest.mark.parametrize(
    "flag, gate", [("--native-worker", "native-unavailable"), ("--verify-worker", "checker-unavailable")]
)
def test_raw_intake_can_attach_missing_trusted_workers_and_publish_in_the_same_run(workspace, flag, gate):
    run = workspace / "run"
    paused = start_intake(workspace, expect=2, native=flag != "--native-worker", verifier=flag != "--verify-worker")
    assert paused["intake_gate"]["code"] == gate and paused["dispatched"] == 1
    assert flag in paused["next_action"]
    run_id = state(run)["run_id"]
    executable = str(workspace / "fixture-worker")
    completed = command("resume", str(run), flag, executable)
    assert completed["status"] == "complete" and completed["dispatched"] == 3
    assert state(run)["run_id"] == run_id
    assert (run / "artifacts" / "availability.sql").is_file()
    assert "pending intake capability gate" in command("resume", str(run), flag, executable, expect=1)


@pytest.mark.parametrize("allowance", ["unknown", "exhausted"])
def test_raw_allowance_and_budget_gate_classification_and_delivery(workspace, allowance):
    run = workspace / "run"
    blocked = start_intake(workspace, {**CODE_INTAKE, "allowance": allowance, "budget": 1}, expect=2)
    assert blocked["status"] == "subscription-paused" and blocked["dispatched"] == 0
    capped = update_intake(workspace, {"allowance": "available"}, expect=2)
    assert capped["status"] == "budget-exhausted" and capped["dispatched"] == 1
    assert not capped["canonical_request_pending"]
    done = command("resume", str(run), "--budget", "3")
    assert done["status"] == "complete" and done["dispatched"] == 3
    assert state(run)["request"]["budget"] == 1


def test_local_allowance_pause_preserves_the_exact_pending_approval(workspace):
    run = workspace / "run"
    intake = {
        **CODE_INTAKE,
        "authority": {**CODE_INTAKE["authority"], "mode": "A"},
        "route_id": "small",
        "subtype": "code",
    }
    proposed = start_intake(workspace, intake, expect=2)
    proposal = proposed["proposal"]["id"]
    paused = update_intake(workspace, {"allowance": "exhausted"}, expect=2)
    assert paused["status"] == "subscription-paused" and paused["dispatched"] == 0
    assert "no proposal is waiting" in command("resume", str(run), "--approve", proposal, expect=1)
    restored = update_intake(workspace, {"allowance": "available"}, expect=2)
    assert restored["status"] == "approval-required" and restored["proposal"]["id"] == proposal
    assert restored["intake_revision"] == proposed["intake_revision"]
    final = command("resume", str(run), "--approve", proposal)
    assert final["status"] == "complete" and final["dispatched"] == 2


@pytest.mark.parametrize(
    "updates",
    [None, {"budget": 3}, {"budget": 3, "allowance": "available"}, {"budget": 3, "allowance": "exhausted"}],
    ids=["budget-flag", "budget-update", "available-allowance-update", "exhausted-allowance-update"],
)
def test_raw_budget_changes_keep_a_pending_classifier_receipt_eligible(workspace, updates):
    run = workspace / "run"
    job_path = run / "attempts" / "1" / "job.json"
    paused = start_intake(workspace, {**CODE_INTAKE, "text": "intake-no-receipt", "budget": 1}, expect=2)
    assert paused["status"] == "interrupted"
    assert paused["pending_attempt"]["number"] == 1
    job = job_path.read_bytes()
    if updates is None:
        extended = command("resume", str(run), "--budget", "3", expect=2)
    else:
        capped = command("resume", str(run), "--retry", expect=2)
        assert capped["status"] == "budget-exhausted" and capped["pending_attempt"] == paused["pending_attempt"]
        extended = update_intake(workspace, updates, expect=2)
    assert extended["status"] == "interrupted"
    assert (extended["dispatched"], extended["budget"]) == (1, 3)
    assert extended["pending_attempt"] == paused["pending_attempt"]
    assert extended["intake_revision"] == paused["intake_revision"]
    assert job_path.read_bytes() == job

    exhausted = updates is not None and updates.get("allowance") == "exhausted"
    if exhausted:
        retry = command("resume", str(run), "--retry", expect=2)
        assert (retry["status"], retry["dispatched"]) == ("subscription-paused", 1)
        assert retry["pending_attempt"] == paused["pending_attempt"]
        assert "--intake-update" in retry["next_action"]

    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import sys\n"
            "from pathlib import Path\n"
            "from deliver import commit_receipt, read_json\n"
            "from intake_router import classification_receipt\n"
            "job = Path(sys.argv[1])\n"
            "commit_receipt(job, classification_receipt(read_json(job), 'small', 'code'))",
            str(job_path),
        ],
        check=True,
        timeout=5,
    )
    if exhausted:
        paused_after_receipt = command("resume", str(run), expect=2)
        assert (paused_after_receipt["status"], paused_after_receipt["dispatched"]) == ("subscription-paused", 1)
        assert paused_after_receipt["classification"]["route_id"] == "small"
        completed = update_intake(workspace, {"allowance": "available"})
    else:
        completed = command("resume", str(run))
    assert (completed["status"], completed["dispatched"]) == ("complete", 3)
    assert completed["classification"]["intake_revision"] == paused["intake_revision"]
    assert completed["retries"]["recorded"] == 0
    assert state(run)["budget_extensions"] == [{"after_dispatch": 1, "total": 3}]
    attempt = command("telemetry", str(run))["usage"]["attempts"][0]
    assert attempt["receipt_source"] == "late-receipt"


def test_code_recovers_receipt_without_redispatch_and_enforces_budget(workspace, monkeypatch):
    run = workspace / "run"
    args = prepare(workspace, kind="code", mode="C", budget=2)
    attempt = run / "attempts" / "2"
    monkeypatch.setenv("BMAD_TEST_HOLD", "build:after")
    with launch(*args) as controller:
        try:
            wait_for(attempt / "worker-held")
            active = command("status", str(run))
            assert active["status"] == "dispatched"
            assert active["pending_attempt"]["job"] == str(attempt / "job.json")
            assert "Wait for the worker" in active["next_action"]
            active_telemetry = command("telemetry", str(run))
            assert active_telemetry == json.loads((run / "telemetry.json").read_text())
            assert active_telemetry["usage"]["attempts"][1]["status"] == "dispatched"
            assert (run / "telemetry.json").stat().st_mode & 0o777 == 0o600
            assert "in progress" in command("resume", str(run), expect=1)
            controller.kill()
            controller.wait(timeout=5)
            assert "in progress" in command("resume", str(run), expect=1)
        finally:
            (attempt / "release").touch()
    monkeypatch.delenv("BMAD_TEST_HOLD")
    for _ in range(100):
        with launch("resume", str(run)) as resumed:
            stdout, stderr = resumed.communicate(timeout=5)
        if resumed.returncode != 1:
            break
        assert "in progress" in stderr
        time.sleep(0.02)
    assert resumed.returncode == 2
    paused = json.loads(stdout)
    assert (paused["status"], paused["phase"], paused["dispatched"]) == ("budget-exhausted", "verify", 2)
    assert command("telemetry", str(run))["usage"]["attempts"][1]["gate"] == "budget-exhausted"
    assert not (run / "artifacts").exists()

    result = command("resume", str(run), "--budget", "3")
    assert result["status"] == "complete"
    assert result["verification_version"] == 1
    assert result["verification_evidence"] == "legacy-prose"
    assert result["dispatched"] == 3
    assert state(run)["budget_extensions"] == [{"after_dispatch": 2, "total": 3}]
    assert result["verification"][0]["evidence"] == "overlap and adjacency verified"
    assert [row["phase"] for row in state(run)["attempts"]] == ["route", "build", "verify"]
    assert (run / "artifacts" / "booking.py").read_text().startswith("def conflict")
    assert command("resume", str(run))["dispatched"] == 3
    telemetry = command("telemetry", str(run))
    assert telemetry == json.loads((run / "telemetry.json").read_text())
    assert telemetry["usage"]["attempts"][1]["receipt_source"] == "resumed-controller"
    assert telemetry["usage"]["attempts"][1]["gate"] == "budget-exhausted"
    assert telemetry["usage"]["attempts"][2]["process_exit_code"] == 0
    assert telemetry["budget_extensions"] == [{"after_dispatch": 2, "total": 3}]
    assert telemetry["published_artifacts"] == 1


def test_document_requires_real_approval_and_explicit_retry_without_a_receipt(workspace, monkeypatch):
    run = workspace / "run"
    pending = command(*prepare(workspace, mode="A", budget=2), expect=2)
    assert (pending["status"], pending["dispatched"]) == ("approval-required", 1)
    assert command("telemetry", str(run))["usage"]["attempts"][0]["gate"] == "approval-required"
    assert command("resume", str(run), expect=2)["dispatched"] == 1
    assert "approval must name proposal" in command("resume", str(run), "--approve", "wrong", expect=1)
    attempt = run / "attempts" / "2"
    monkeypatch.setenv("BMAD_TEST_HOLD", "build:before")
    with launch("resume", str(run), "--approve", pending["proposal"]["id"]) as controller:
        try:
            wait_for(attempt / "worker-held")
            controller.kill()
            controller.wait(timeout=5)
        finally:
            (attempt / "release").touch()
    monkeypatch.delenv("BMAD_TEST_HOLD")
    for _ in range(100):
        with launch("resume", str(run)) as resumed:
            stdout, stderr = resumed.communicate(timeout=5)
        if resumed.returncode != 1:
            break
        assert "in progress" in stderr
        time.sleep(0.02)
    assert resumed.returncode == 2
    document = json.loads(stdout)
    assert document["dispatched"] == 2
    assert document["status"] == "interrupted"
    assert not (run / "artifacts").exists()
    paused = command("resume", str(run), "--retry", expect=2)
    assert paused["status"] == "budget-exhausted"
    result = command("resume", str(run), "--budget", "4")
    assert result["status"] == "complete"
    assert result["dispatched"] == 4
    assert result["verification"][0]["evidence"] == "The simulation omitted false releases."
    assert "Proposed owner: facilities director." in (run / "artifacts" / "decision" / "brief.md").read_text()
    assert state(run)["approvals"] == [pending["proposal"]["id"]]


@pytest.mark.parametrize("mode", ["A", "B", "C"])
def test_replacement_preserves_acceptance_and_respects_authority(workspace, mode):
    run = workspace / "run"
    authority = {}
    if mode == "B":
        authority["boundaries"] = {
            "allowed_output_classes": ["non-code"],
            "allowed_deliverables": ["Director decision brief", "One-page decision memo"],
        }
    args = prepare(workspace, mode=mode, scenario="replacement", budget=4, authority=authority)
    result = command(*args, expect=0 if mode == "B" else 2)
    if mode == "A":
        result = command("resume", str(run), "--approve", result["proposal"]["id"], expect=2)
    if mode != "B":
        assert result["status"] == "approval-required"
        assert result["proposal"]["route"]["deliverable"] == "One-page decision memo"
        assert not (run / "artifacts").exists()
        result = command("resume", str(run), "--approve", result["proposal"]["id"])
    assert result["status"] == "complete"
    assert result["route"]["deliverable"] == "One-page decision memo"
    assert result["verification"][0]["id"] == "caveat"
    assert len(state(run)["replacements"]) == (1 if mode == "B" else 0)


@pytest.mark.parametrize(
    ("scenario", "dispatched", "error"),
    [
        ("unlisted-initial", 1, "outside the allowed deliverables"),
        ("replacement-video", 2, "outside the allowed deliverables"),
        ("different-initial-class", 1, "outside the allowed output classes"),
        ("replacement-class", 2, "outside the allowed output classes"),
        ("conflicting-initial-workflow", 1, "workflows conflict with the request output class"),
        ("replacement-workflow", 2, "workflows conflict with the request output class"),
    ],
)
def test_mode_b_rejects_conflicting_routes_without_dispatching_them(workspace, scenario, dispatched, error):
    run = workspace / "run"
    authority = {
        "boundaries": {
            "allowed_output_classes": ["non-code"],
            "allowed_deliverables": ["Director decision brief", "One-page decision memo"],
        }
    }
    args = prepare(workspace, mode="B", scenario=scenario, budget=5, authority=authority)
    result = command(*args, expect=2)
    assert (result["status"], result["dispatched"]) == ("interrupted", dispatched)
    assert error in result["error"]
    assert state(run)["proposals"] == state(run)["replacements"] == []
    assert "no proposal" in command("resume", str(run), "--approve", str(dispatched), expect=1)
    assert command("resume", str(run), expect=2)["dispatched"] == dispatched
    assert not (run / "attempts" / str(dispatched + 1)).exists()
    assert not (run / "artifacts").exists()


@pytest.mark.parametrize(
    ("scenario", "authority", "dispatched", "name"),
    [
        ("baseline", {"deliverable": None}, 1, "Director decision brief"),
        (
            "replacement-video",
            {"boundaries": {"allowed_output_classes": ["non-code"]}, "limits": ["Only a local text brief"]},
            2,
            "Video presentation",
        ),
    ],
)
def test_mode_b_saves_one_proposal_for_ambiguous_routes(workspace, scenario, authority, dispatched, name):
    run = workspace / "run"
    args = prepare(workspace, mode="B", scenario=scenario, budget=4, authority=authority)
    pending = command(*args, expect=2)
    assert (pending["status"], pending["dispatched"]) == ("approval-required", dispatched)
    proposal = pending["proposal"]
    assert proposal["route"]["deliverable"] == name
    assert "Mode B delegation limits" in proposal["reason"]
    assert command("status", str(run))["proposal"] == proposal
    assert command("resume", str(run), expect=2) == pending
    assert state(run)["proposals"] == [proposal]
    assert not (run / "attempts" / str(dispatched + 1)).exists()

    result = command("resume", str(run), "--approve", proposal["id"])
    assert (result["status"], result["dispatched"]) == ("complete", dispatched + 2)
    assert result["route"]["deliverable"] == name
    assert result["verification"][0]["id"] == "caveat"
    record = state(run)
    assert record["approvals"] == [proposal["id"]]
    if scenario == "baseline":
        assert record["replacements"] == []
    else:
        assert record["replacements"] == [
            {"attempt": dispatched, "route": proposal["route"], "approval": proposal["id"]}
        ]
        assert command("resume", str(run)) == result
        assert state(run)["replacements"] == record["replacements"]


@pytest.mark.parametrize(
    "boundaries",
    [
        {"allowed_output_classes": ["non-code"]},
        {"allowed_deliverables": ["Director decision brief", "One-page decision memo"]},
    ],
)
def test_mode_b_can_delegate_with_one_allowlist_and_without_prose(workspace, boundaries):
    authority = {"limits": [], "boundaries": boundaries}
    args = prepare(workspace, mode="B", scenario="replacement-same-class", budget=4, authority=authority)
    result = command(*args)
    assert result["route"]["deliverable"] == "One-page decision memo"
    assert result["route"]["kind"] == "non-code"
    assert state(workspace / "run")["proposals"] == []


def test_mode_b_cannot_switch_the_run_class_even_when_both_classes_are_allowed(workspace):
    authority = {"boundaries": {"allowed_output_classes": ["non-code", "code"]}}
    args = prepare(workspace, mode="B", scenario="replacement-class", budget=4, authority=authority)
    result = command(*args, expect=2)
    assert (result["status"], result["dispatched"]) == ("interrupted", 2)
    assert "route must preserve the request output class" in result["error"]


@pytest.mark.parametrize(
    ("boundaries", "error"),
    [
        ({}, "must specify allowed_output_classes or allowed_deliverables"),
        ({"allowed_deliverables": [], "allowed_output_classes": ["non-code"]}, "must be a nonempty list"),
        ({"allowed_deliverables": "Director decision brief"}, "must be a nonempty list"),
        ({"allowed_output_classes": ["slides"]}, "invalid allowed output class"),
        ({"allowed_output_classes": ["code"]}, "request kind is outside the allowed output classes"),
        (
            {"allowed_output_classes": ["non-code"], "allowed_deliverable": ["Director decision brief"]},
            "must specify allowed_output_classes or allowed_deliverables",
        ),
    ],
)
def test_mode_b_validates_bounds_before_creating_a_run(workspace, boundaries, error):
    args = prepare(workspace, mode="B", authority={"boundaries": boundaries})
    assert error in command(*args, expect=1)
    assert not (workspace / "run").exists()


@pytest.mark.parametrize("name", [" ", 42, ["Director decision brief"]])
def test_mode_b_rejects_invalid_owner_labels_before_creating_a_run(workspace, name):
    args = prepare(workspace, mode="B", authority={"deliverable": name})
    assert "authority.deliverable must name a deliverable" in command(*args, expect=1)
    assert not (workspace / "run").exists()


def test_mode_b_resumes_legacy_selected_route_without_reapproval(workspace):
    run = workspace / "run"
    selected = command(*prepare(workspace, mode="B", budget=1), expect=2)
    assert (selected["status"], selected["phase"]) == ("budget-exhausted", "build")
    record = state(run)
    # A version-1 controller could select a prose-only route without an owner label.
    del record["request"]["authority"]["deliverable"]
    (run / "state.json").write_text(json.dumps(record))
    assert command("status", str(run))["route"] == record["route"]
    result = command("resume", str(run), "--budget", "3")
    assert (result["status"], result["dispatched"]) == ("complete", 3)
    assert state(run)["proposals"] == []


def test_status_reads_legacy_snapshot_without_changing_the_run(workspace):
    run = workspace / "run"
    command(*prepare(workspace))
    record = state(run)
    del record["attempt_version"]
    snapshot = run / "state.json"
    snapshot.write_text(json.dumps(record))
    saved = snapshot.read_bytes()
    (run / ".lock").unlink()
    summary = command("status", str(run))
    assert (summary["status"], summary["verification_evidence"]) == ("complete", "legacy-prose")
    assert snapshot.read_bytes() == saved
    assert not (run / ".lock").exists()


def test_new_dispatch_accounts_for_a_retry_staged_by_an_older_controller(workspace):
    run = workspace / "run"
    paused = command(*prepare(workspace, budget=2), expect=2)
    assert (paused["status"], paused["phase"]) == ("budget-exhausted", "verify")
    # Restore the state an earlier controller could save after selecting an interrupted build retry.
    old = state(run)
    old.pop("started_at")
    old.pop("build_attempt")
    old.update(status="ready", phase="build", budget=4)
    old["attempts"] = [{key: attempt[key] for key in ("number", "phase", "status")} for attempt in old["attempts"]]
    old["attempts"][1]["status"] = "invalid-receipt"
    (run / "state.json").write_text(json.dumps(old))
    result = command("resume", str(run))
    assert result["status"] == "complete"
    assert result["elapsed_seconds"] is None
    assert result["retries"] == {"recorded": 1, "attempts_without_metadata": 2}
    assert result["usage"]["attempts"][2]["retry"] == "interrupted"


def start_typed(workspace, scenario="evidence", *, budget=3, checks=TYPED_CHECKS):
    return prepare(workspace, kind="mixed", scenario=f"{scenario}\n{BRIEF_LIMITATION}", budget=budget, checks=checks)


def test_typed_acceptance_records_sqlite_citations_and_judgment(workspace):
    run = workspace / "run"
    result = command(*start_typed(workspace), "--verify-worker", str(workspace / "fixture-worker"))
    assert result == command("status", str(run))
    assert result["verification_version"] == 2
    assert result["verification_artifact_sha256"] == result["artifact_sha256"]
    assert result["artifact_sha256"] == {
        str(path.relative_to(run / "artifacts")): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (run / "artifacts").iterdir()
    }
    rows = {row["kind"]: row for row in result["verification"]}
    assert set(rows) == {"executable", "source-inspection", "judgment"}
    assert all(row["status"] == "pass" for row in rows.values())
    observation = rows["executable"]["observation"]
    assert observation["exit_code"] == 0
    assert "SQLite confirmed overlap" in observation["stdout"]
    references = rows["source-inspection"]["references"]
    assert {reference["source"] for reference in references} == {"artifact", "intake"}
    assert all(reference["quote"] == BRIEF_LIMITATION for reference in references)


@pytest.mark.parametrize(
    ("scenario", "error"),
    [
        ("evidence-prose", "needs an observed checker result"),
        ("evidence-failed-exit", "needs a successful checker exit"),
        ("evidence-stale", "different artifact digest"),
        ("evidence-replayed", "receipt belongs to a different verification job"),
        ("evidence-missing-reference", "reference does not resolve"),
        ("evidence-wrong-quote", "quote differs from referenced text"),
        ("evidence-intake-only", "pass is missing a required evidence source"),
    ],
)
def test_typed_acceptance_rejects_unsupported_passes(workspace, scenario, error):
    run = workspace / "run"
    result = command(*start_typed(workspace, scenario), "--verify-worker", str(workspace / "fixture-worker"), expect=2)
    assert (result["status"], result["dispatched"]) == ("interrupted", 3)
    assert error in result["error"]
    assert not (run / "artifacts").exists()
    assert "verification_artifact_sha256" not in result


def test_executable_acceptance_requires_explicit_trusted_checker(workspace):
    assert "executable checks require a trusted --verify-worker" in command(*start_typed(workspace), expect=1)
    assert not (workspace / "run").exists()


def test_source_only_check_can_explicitly_require_intake(workspace):
    check = {"kind": "source-inspection", "behavior": "Find the intake caveat", "required_sources": ["intake"]}
    result = command(*start_typed(workspace, "evidence-intake-only", checks={"caveat": check}))
    assert result["status"] == "complete"
    assert result["verification"][0]["references"][0]["source"] == "intake"


@pytest.mark.parametrize("raw_intake", [False, True], ids=["structured", "raw-intake"])
def test_repair_keeps_earlier_verdicts_bound_to_the_first_snapshot(workspace, raw_intake):
    run = workspace / "run"
    if raw_intake:
        paused = start_intake(workspace, {**CODE_INTAKE, "text": "intake-repair"}, expect=2)
    else:
        paused = command(
            *start_typed(workspace, "evidence-repair"),
            "--verify-worker",
            str(workspace / "fixture-worker"),
            expect=2,
        )
    assert (paused["status"], paused["phase"], paused["dispatched"]) == ("budget-exhausted", "build", 3)
    assert not (run / "attempts" / "4").exists()

    first = json.loads((run / "attempts" / "3" / "job.json").read_text())
    failed = json.loads((run / "attempts" / "3" / "receipt.json").read_text())
    assert failed["checks"][0]["status"] == "fail"
    assert paused["verification"] == failed["checks"]
    assert paused["verification_artifact_sha256"] == failed["artifact_sha256"] == first["artifact_sha256"]

    result = command("resume", str(run), "--budget", "5")
    repair = json.loads((run / "attempts" / "4" / "job.json").read_text())
    last = json.loads((run / "attempts" / "5" / "job.json").read_text())
    assert repair["verification"] == failed["checks"]
    assert repair["verification_artifact_sha256"] == failed["artifact_sha256"]
    assert first["verification_id"] != last["verification_id"]
    assert first["artifact_sha256"] != last["artifact_sha256"]
    assert result["verification_artifact_sha256"] == last["artifact_sha256"] == result["artifact_sha256"]
    assert result["retries"]["recorded"] == 1
    assert result["usage"]["attempts"][3]["retry"] == "artifact-repair"


@pytest.mark.parametrize(
    ("checks", "error"),
    [
        ({"typed": TYPED_CHECKS["caveat"], "legacy": "A prose check"}, "either legacy strings or objects"),
        ({"bad": {"kind": "objective", "behavior": "Check the result"}}, "invalid acceptance check kind"),
        ({"bad": {"kind": "judgment", "behavior": " "}}, "check behavior must be a nonempty string"),
    ],
)
def test_new_requests_validate_the_check_contract(workspace, checks, error):
    assert error in command(*start_typed(workspace, checks=checks), expect=1)
    assert not (workspace / "run").exists()


def test_verification_refuses_changed_build_from_a_saved_run(workspace):
    run = workspace / "run"
    result = command(*start_typed(workspace, budget=2), "--verify-worker", str(workspace / "fixture-worker"), expect=2)
    assert (result["status"], result["phase"]) == ("budget-exhausted", "verify")
    receipt = run / "attempts" / "2" / "receipt.json"
    build = json.loads(receipt.read_text())
    build["artifacts"][0]["content"] = "SELECT 0;\n"
    receipt.write_text(json.dumps(build))
    error = command("resume", str(run), "--budget", "3", expect=1)
    assert "build artifacts changed before verification" in error
    assert not (run / "attempts" / "3").exists()


def test_publication_recovery_refuses_a_changed_verified_snapshot(workspace):
    run = workspace / "run"
    result = command(*start_typed(workspace), "--verify-worker", str(workspace / "fixture-worker"))
    (run / "artifacts").rename(workspace / "previous-publication")
    record = state(run)
    record.update(status="ready", phase="publish")
    record.pop("artifact_sha256")
    (run / "state.json").write_text(json.dumps(record))
    receipt = run / "attempts" / "2" / "receipt.json"
    original = receipt.read_bytes()
    build = json.loads(original)
    build["artifacts"][0]["content"] = "SELECT 0;\n"
    receipt.write_text(json.dumps(build))
    error = command("resume", str(run), expect=1)
    assert "publication artifacts differ from the verified snapshot" in error
    assert not (run / "artifacts").exists()
    receipt.write_bytes(original)
    resumed = command("resume", str(run))
    assert resumed["elapsed_seconds"] >= result["elapsed_seconds"]
    assert resumed == {**result, "elapsed_seconds": resumed["elapsed_seconds"]}


def test_inapplicable_check_stays_open_until_repaired(workspace):
    run = workspace / "run"
    blocked = command(*prepare(workspace, scenario="repair", budget=3), expect=2)
    assert blocked["status"] == "budget-exhausted"
    assert blocked["verification"][0]["status"] == "inapplicable"
    assert not (run / "artifacts").exists()
    repaired = command("resume", str(run), "--budget", "5")
    assert repaired["status"] == "complete"
    assert repaired["verification"][0]["status"] == "pass"


def test_stakeholder_questions_pause_for_the_owner(workspace):
    run = workspace / "run"
    blocked = command(*prepare(workspace, scenario="stakeholder", budget=4), expect=2)
    assert blocked["status"] == "answer-required"
    assert "Who owns" in blocked["question"]
    assert command("resume", str(run), expect=2)["dispatched"] == 2
    complete = command("resume", str(run), "--answer", "Facilities director")
    assert complete["status"] == "complete"
    assert state(run)["answers"] == [{"answer": "Facilities director", "question": blocked["question"]}]


def test_artifact_paths_cannot_escape_the_run(workspace):
    result = command(*prepare(workspace, scenario="invalid-path"), expect=2)
    assert result["status"] == "interrupted"
    assert "invalid or duplicate artifact path" in result["error"]
    assert Path(result["worker_log"]).is_file()
    assert not (workspace / "run" / "artifacts").exists()
    assert not (workspace / "run" / "attempts" / "escape").exists()


@pytest.mark.parametrize(("independent_verifier", "typed"), [(False, False), (True, False), (False, True)])
def test_codex_adapter_dispatches_and_verifies_snapshot_without_provider_access(
    workspace, monkeypatch, independent_verifier, typed
):
    start = prepare(workspace, checks={"caveat": TYPED_CHECKS["caveat"]} if typed else None)
    shim = workspace / "codex"
    shim.write_text(
        f"#!{sys.executable}\n"
        + r"""
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
assert args[:5] == ["--ask-for-approval", "never", "exec", "--sandbox", "read-only"]
assert args[args.index("--model") + 1] == "fixture-model"
assert args[args.index("-c") + 1] == 'model_reasoning_effort="medium"'
assert args[-1] == "-"
packet = json.loads(sys.stdin.read().rsplit("\n\n", 1)[1])
typed = packet.get("verification_version") == 2
if typed:
    assert packet["request"]["checks"]["caveat"]["kind"] == "source-inspection"
else:
    assert packet["request"]["checks"] == {"caveat": "State that the simulation omitted false releases"}
assert packet["verification_worker"] == ("independent" if os.environ.get("BMAD_TEST_EXTERNAL_VERIFY") else "default")
phase = packet["phase"]
if phase == "route":
    result = {"status": "ok", "deliverable": "Director decision brief", "workflows": ["bmad-product-brief"],
              "rationale": "The owner specified a brief.", "assumptions": []}
elif phase == "build":
    assert packet["route"]["deliverable"] == "Director decision brief"
    result = {"status": "ok", "artifacts": [{"path": "BRIEF.md", "content": "The simulation omitted false releases.\n"}]}
elif phase == "verify":
    assert not os.environ.get("BMAD_TEST_EXTERNAL_VERIFY")
    snapshot = Path("snapshot/BRIEF.md").read_text()
    assert packet["artifacts"] == [{"path": "BRIEF.md", "content": snapshot}]
    observed = snapshot.strip()
    assert observed == "The simulation omitted false releases."
    row = {"id": "caveat", "status": "pass", "evidence": observed}
    result = {"status": "ok", "checks": [row]}
    if typed:
        row.update(kind="source-inspection", references=[
            {"source": "artifact", "path": "BRIEF.md", "line_start": 1, "quote": observed}
        ])
        result.update(
            verification_version=2, verification_id=packet["verification_id"], artifact_sha256=packet["artifact_sha256"]
        )
else:
    raise AssertionError(phase)
Path(args[args.index("--output-last-message") + 1]).write_text(json.dumps(result))
print(json.dumps({"type": "turn.completed", "usage": {
    "input_tokens": {"route": 10, "build": 20, "verify": 30}[phase],
    "cached_input_tokens": 2, "output_tokens": 1,
}}))
print(json.dumps({"type": "turn.completed", "usage": {
    "input_tokens": 96665, "cached_input_tokens": 0, "output_tokens": 0,
}}), file=sys.stderr)
"""
    )
    shim.chmod(0o700)
    monkeypatch.setenv("PATH", f"{workspace}{os.pathsep}{os.environ['PATH']}")
    args = [*start[:-2], "--codex", "--model", "fixture-model", "--effort", "medium"]
    if independent_verifier:
        monkeypatch.setenv("BMAD_TEST_EXTERNAL_VERIFY", "1")
        args += ["--verify-worker", str(workspace / "fixture-worker")]
    result = command(*args)
    attempts = state(workspace / "run")["attempts"]
    assert all("verifier" not in attempt for attempt in attempts[:2])
    assert ("verifier" in attempts[2]) == independent_verifier
    assert result["status"] == "complete"
    assert result["dispatched"] == 3
    assert result["verification"][0]["evidence"] == "The simulation omitted false releases."
    usage = result["usage"]
    observed_events = 2 if independent_verifier else 3
    assert usage["observed_events"] == observed_events
    assert usage["observed_tokens"]["input_tokens"] == (30 if independent_verifier else 60)
    assert usage["observed_tokens"]["cached_input_tokens"] == observed_events * 2
    assert [row["source"] for row in usage["attempts"][:observed_events]] == ["provider-stdout"] * observed_events
    assert command("support", str(workspace / "run"))["usage"] == usage
    emitted = json.loads((workspace / "run" / "telemetry.json").read_text())
    assert emitted["usage"]["observed_tokens"] == usage["observed_tokens"]
    attempt = workspace / "run" / "attempts" / "1"
    assert "96665" in (attempt / "worker.log").read_text()
    assert "96665" not in (attempt / "provider.jsonl").read_text()
    if typed:
        assert result["verification_artifact_sha256"] == result["artifact_sha256"]


def test_reverify_reuses_build_after_checker_repair(workspace):
    run = workspace / "run"
    args = prepare(workspace, scenario="checker-repair")
    failed = command(*args, "--verify-worker", str(workspace / "fixture-worker"), expect=2)
    assert failed["status"] == "budget-exhausted"
    assert failed["verification"][0]["status"] == "fail"
    assert "resume --reverify --budget NEW_TOTAL" in failed["next_action"]
    (workspace / "checker-repaired").touch()
    result = command("resume", str(run), "--reverify", "--budget", "4")
    assert result["status"] == "complete"
    assert result["verification"][0]["status"] == "pass"
    record = state(run)
    assert record["build_attempt"] == 2
    assert [attempt["phase"] for attempt in record["attempts"]] == ["route", "build", "verify", "verify"]
    assert json.loads((run / "attempts" / "3" / "receipt.json").read_text())["checks"][0]["status"] == "fail"
    telemetry = command("telemetry", str(run))
    failed, passed = telemetry["usage"]["attempts"][2:]
    assert (failed["status"], failed["verification"]["fail"], failed["diagnostic_code"]) == ("ok", 1, None)
    assert (passed["retry"], passed["verification"]["pass"]) == ("reverify", 1)


@pytest.mark.parametrize(("typed", "budget"), [(False, 4), (True, 4), (True, 3)])
def test_checker_fault_pauses_and_reverifies_the_same_build(workspace, typed, budget):
    run = workspace / "run"
    args = (
        start_typed(workspace, "evidence-checker-fault", budget=budget)
        if typed
        else prepare(workspace, scenario="declared-checker-fault", budget=budget)
    )
    fault = command(*args, "--verify-worker", str(workspace / "fixture-worker"), expect=2)
    assert (fault["status"], fault["phase"], fault["dispatched"]) == ("checker-fault", "verify", 3)
    assert "configuration is missing" in fault["error"]
    assert "resume --reverify" in fault["next_action"]
    report = (run / "telemetry.json").read_text()
    assert "configuration is missing" not in report
    summary = json.loads(report)
    checker = summary["usage"]["attempts"][2]
    assert (checker["status"], checker["gate"], checker["verification"]) == ("checker-fault", "checker-fault", None)
    assert checker["diagnostic_code"] == ("configuration" if typed else None)
    assert command("status", str(run)) == fault
    assert command("resume", str(run), expect=2) == fault
    assert "no interrupted attempt" in command("resume", str(run), "--retry", expect=1)
    assert not (run / "attempts" / "4").exists()

    (workspace / "checker-repaired").touch()
    retry = ["resume", str(run), "--reverify"]
    if budget == 3:
        assert "needs available budget" in command(*retry, expect=1)
        retry += ["--budget", "4"]
    result = command(*retry)
    assert (result["status"], result["dispatched"]) == ("complete", 4)
    assert "error" not in result
    assert result["elapsed_seconds"] >= 0
    assert result["retries"] == {"recorded": 1, "attempts_without_metadata": 0}
    assert result["usage"]["attempts"][3]["retry"] == "reverify"
    attempts = state(run)["attempts"]
    assert [(attempt["phase"], attempt["status"]) for attempt in attempts] == [
        ("route", "ok"),
        ("build", "ok"),
        ("verify", "checker-fault"),
        ("verify", "ok"),
    ]
    if typed:
        assert attempts[2]["verification_id"] != attempts[3]["verification_id"]
        assert attempts[2]["artifact_sha256"] == result["artifact_sha256"]


def test_default_worker_cannot_declare_a_checker_fault(workspace):
    result = command(*prepare(workspace, scenario="declared-checker-fault", budget=4), expect=2)
    assert (result["status"], result["phase"], result["dispatched"]) == ("interrupted", "verify", 3)
    assert "reserved for an independent verifier" in result["error"]


def test_checker_fault_reports_current_failure_after_a_rebuild(workspace):
    run = workspace / "run"
    args = prepare(workspace, scenario="repair-then-checker-fault", budget=6)
    fault = command(*args, "--verify-worker", str(workspace / "fixture-worker"), expect=2)
    assert (fault["status"], fault["dispatched"]) == ("checker-fault", 5)
    assert "verification" not in fault
    assert state(run)["verification"][0]["evidence"] == "The first build needs a repair."
    result = command("resume", str(run), "--reverify")
    assert result["status"] == "complete"
    assert [attempt["phase"] for attempt in state(run)["attempts"]] == [
        "route",
        "build",
        "verify",
        "build",
        "verify",
        "verify",
    ]


def launch_native(action, job, *args):
    return subprocess.Popen(
        [sys.executable, "-B", str(NATIVE_HOST), action, str(job), *args],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def native_host(action, job, *args, expected=0):
    with launch_native(action, job, *args) as process:
        _, stderr = process.communicate(timeout=10)
        assert process.returncode == expected, stderr
        return stderr


def stage_booking_job(job):
    native_host("prepare", job, "--bmad-root", str(REPO))
    workspace = job.parent / "workspace"
    (workspace / "plan.md").write_text("---\nstatus: built\n---\n## Auto Run Result\n")
    (workspace / "booking.py").write_text(
        "def conflict(first, second):\n    return first[0] < second[1] and second[0] < first[1]\n"
    )
    return ("submit", job, "--terminal", "plan.md", "--artifact", "booking.py=booking.py")


def test_status_guides_controller_managed_native_workers(workspace, monkeypatch):
    run = workspace / "run"
    args = prepare(workspace, kind="code")
    monkeypatch.setenv("BMAD_TEST_HOLD", "build:before")
    attempt = run / "attempts" / "2"
    with launch(*args, "--native-worker", str(workspace / "fixture-worker")) as controller:
        try:
            wait_for(attempt / "worker-held")
            active = command("status", str(run))
            assert active["pending_attempt"]["workflow"] == "bmad-build-auto"
            assert active["next_action"].startswith("Wait for the worker.")
        finally:
            (attempt / "release").touch()
        stdout, stderr = controller.communicate(timeout=10)
        assert controller.returncode == 2, (stdout, stderr)
    paused = json.loads(stdout)
    assert paused["pending_attempt"]["workflow"] == "bmad-build-auto"
    assert paused["next_action"].startswith("Run resume to adopt a saved receipt.")


@pytest.mark.parametrize(("timed_out", "resume_flags"), [(False, []), (True, []), (True, ["--retry"])])
def test_native_receipt_before_and_after_timeout_is_adopted_once(workspace, timed_out, resume_flags):
    run = workspace / "run"
    job = run / "attempts" / "2" / "job.json"
    args = prepare(workspace, kind="code", timeout=2 if timed_out else 15)
    with launch(*args, "--native-host") as controller:
        wait_for(job)
        if timed_out:
            stdout, stderr = controller.communicate(timeout=10)
            assert controller.returncode == 2, (stdout, stderr)
            paused = json.loads(stdout)
            assert (paused["status"], paused["pending_attempt"]["status"]) == ("interrupted", "no-receipt")
            assert paused["pending_attempt"]["workflow"] == "bmad-build-auto"
            assert command("status", str(run)) == paused
            if not resume_flags:
                legacy = state(run)
                del legacy["attempt_version"]
                (run / "state.json").write_text(json.dumps(legacy))
        submission = stage_booking_job(job)
        if not timed_out:
            assert controller.poll() is None
            active = command("status", str(run))
            assert (active["status"], active["pending_attempt"]["workflow"]) == ("dispatched", "bmad-build-auto")
            assert active["pending_attempt"]["job"] == str(job)
            assert "Serve the pending workflow" in active["next_action"]
        native_host(*submission)
        if not timed_out:
            stdout, stderr = controller.communicate(timeout=10)
            assert controller.returncode == 0, (stdout, stderr)
            result = json.loads(stdout)
    if timed_out:
        result = command("resume", str(run), *resume_flags)
    assert (result["status"], result["dispatched"]) == ("complete", 3)
    assert "error" not in result
    assert state(run)["attempt_version"] == 1
    assert [attempt["phase"] for attempt in state(run)["attempts"]] == ["route", "build", "verify"]
    assert [item["attempt"] for item in result["native_runs"]] == [2]
    attempt = command("telemetry", str(run))["usage"]["attempts"][1]
    assert attempt["receipt_source"] == ("late-receipt" if timed_out else "current-controller")
    if timed_out:
        assert attempt["dispatched_after_seconds"] < attempt["receipt_missing_after_seconds"]
        assert attempt["receipt_missing_after_seconds"] <= attempt["resolved_after_seconds"]
    else:
        assert attempt["receipt_missing_after_seconds"] is None
    assert "closed for receipts" in native_host(*submission, expected=1)


@pytest.mark.parametrize("concurrent", [False, True])
def test_native_retry_and_late_submissions_accept_only_one_build(workspace, concurrent):
    run = workspace / "run"
    old_job = run / "attempts" / "2" / "job.json"
    start = command(*prepare(workspace, kind="code", budget=4, timeout=2), "--native-host", expect=2)
    assert (start["status"], start["pending_attempt"]["number"]) == ("interrupted", 2)
    submission = stage_booking_job(old_job)

    if concurrent:
        lock = (old_job.parent / ".receipt.lock").open("a")
        with lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            retry = launch("resume", str(run), "--retry")
            host = launch_native(*submission)
            assert command("status", str(run)) == start
        with retry, host:
            retry_stdout, retry_stderr = retry.communicate(timeout=10)
            _, host_stderr = host.communicate(timeout=10)
            if host.returncode == 0:
                assert retry.returncode == 0, (retry_stdout, retry_stderr)
                result = json.loads(retry_stdout)
            else:
                assert host.returncode == 1 and "closed for receipts" in host_stderr
                assert retry.returncode == 2, (retry_stdout, retry_stderr)
                result = json.loads(retry_stdout)
    else:
        result = command("resume", str(run), "--retry", expect=2)
        assert "closed for receipts" in native_host(*submission, expected=1)
        assert "closed for preparation" in native_host("prepare", old_job, "--bmad-root", str(REPO), expected=1)

    if result["status"] == "complete":
        assert (result["dispatched"], [item["attempt"] for item in result["native_runs"]]) == (3, [2])
    else:
        assert (result["status"], result["pending_attempt"]["number"]) == ("interrupted", 3)
        assert state(run)["attempts"][1]["status"] == "superseded"
        assert not old_job.with_name("receipt.json").exists()
        new_job = run / "attempts" / "3" / "job.json"
        native_host(*stage_booking_job(new_job))
        result = command("resume", str(run))
        assert (result["status"], result["dispatched"]) == ("complete", 4)
        assert [item["attempt"] for item in result["native_runs"]] == [3]
        assert result["usage"]["attempts"][2]["retry"] == "interrupted"
        assert result["retries"]["recorded"] == 1
    accepted = [
        attempt for attempt in state(run)["attempts"] if attempt["phase"] == "build" and attempt["status"] == "ok"
    ]
    assert len(accepted) == 1


def test_retry_without_budget_leaves_the_late_receipt_eligible(workspace):
    run = workspace / "run"
    job = run / "attempts" / "2" / "job.json"
    command(*prepare(workspace, kind="code", budget=2, timeout=2), "--native-host", expect=2)
    capped = command("resume", str(run), "--retry", expect=2)
    assert (capped["status"], capped["pending_attempt"]["status"]) == ("budget-exhausted", "no-receipt")
    assert "resume --budget NEW_TOTAL" in capped["next_action"]
    assert not (run / "attempts" / "3").exists()

    native_host(*stage_booking_job(job))
    result = command("resume", str(run), "--budget", "3")
    assert (result["status"], result["dispatched"]) == ("complete", 3)
    assert [attempt["phase"] for attempt in state(run)["attempts"]] == ["route", "build", "verify"]


def test_retry_rechecks_a_receipt_committed_after_its_initial_lookup(workspace):
    run = workspace / "run"
    job = run / "attempts" / "2" / "job.json"
    command(*prepare(workspace, kind="code", budget=4, timeout=2), "--native-host", expect=2)
    submission = stage_booking_job(job)
    barrier = """
import sys
import time
from deliver import Delivery, main

retry = Delivery.retry

def pause_after_initial_recovery(self):
    ready = self.run.parent / "retry-ready"
    ready.touch()
    deadline = time.monotonic() + 10
    while not ready.with_name("retry-release").exists():
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return retry(self)

Delivery.retry = pause_after_initial_recovery
sys.exit(main())
"""
    with subprocess.Popen(
        [sys.executable, "-B", "-c", barrier, "resume", str(run), "--retry"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as controller:
        try:
            wait_for(workspace / "retry-ready")
            native_host(*submission)
        finally:
            (workspace / "retry-release").touch()
        stdout, stderr = controller.communicate(timeout=10)
        assert controller.returncode == 0, (stdout, stderr)
    result = json.loads(stdout)
    assert (result["dispatched"], [item["attempt"] for item in result["native_runs"]]) == (3, [2])
    assert result["retries"]["recorded"] == 0


def test_explicit_retry_can_replace_an_invalid_late_receipt(workspace):
    run = workspace / "run"
    old_job = run / "attempts" / "2" / "job.json"
    command(*prepare(workspace, kind="code", budget=4, timeout=2), "--native-host", expect=2)
    old_job.with_name("receipt.json").write_text("{truncated")
    retried = command("resume", str(run), "--retry", expect=2)
    assert (retried["status"], retried["pending_attempt"]["number"]) == ("interrupted", 3)
    assert state(run)["attempts"][1]["status"] == "invalid-receipt"
    native_host(*stage_booking_job(run / "attempts" / "3" / "job.json"))
    result = command("resume", str(run))
    assert (result["status"], [item["attempt"] for item in result["native_runs"]]) == ("complete", [3])


@pytest.mark.parametrize("language", [" ", "English\nFrench", "English\x7f", ["French"]])
def test_start_rejects_invalid_native_language_settings(workspace, language):
    args = prepare(workspace, languages={"communication_language": language})
    assert "communication_language must be a nonempty single-line language setting" in command(*args, expect=1)
    assert not (workspace / "run").exists()


def test_prepare_preserves_english_defaults_for_a_legacy_job(workspace):
    directory = workspace / "old-run/attempts/1"
    directory.mkdir(parents=True)
    job = directory / "job.json"
    job.write_text(
        json.dumps(
            {
                "attempt": 1,
                "phase": "build",
                "native_workflow": "bmad-build-auto",
                "request": {"communication_language": None, "document_output_language": "Old\ninput"},
            }
        )
    )
    native_host("prepare", job, "--bmad-root", str(REPO))
    config = tomllib.loads((directory / "workspace/_bmad/config.toml").read_text())
    assert config["core"]["communication_language"] == config["core"]["document_output_language"] == "English"


def test_native_submission_enforces_the_complete_encoded_receipt_limit(workspace):
    run = workspace / "run"
    job = run / "attempts" / "2" / "job.json"
    args = prepare(workspace, kind="code", budget=2, checks={"fixture": TYPED_CHECKS["decision"]})
    limit = 4 * 1024 * 1024
    with launch(*args, "--native-host") as controller:
        try:
            wait_for(job)
            native_host("prepare", job, "--bmad-root", str(REPO))
            prepared = job.parent / "workspace"
            (prepared / "plan.md").write_text("---\nstatus: built\n---\n## Auto Run Result\n")
            (prepared / "build.log").write_bytes(b"x" * (limit + 1))
            notes = '"\\é\n' * 200_000
            (prepared / "notes.txt").write_bytes(notes.encode("utf-8"))
            baseline = {
                "status": "ok",
                "artifacts": [{"path": "notes.txt", "content": notes}, {"path": "code.py", "content": ""}],
                "native": {
                    "workflow": "bmad-build-auto",
                    "status": "built",
                    "evidence": dict.fromkeys(
                        ("workspace/plan.md", "workspace/notes.txt", "workspace/code.py", "workspace/build.log"),
                        "0" * 64,
                    ),
                    "artifact_sources": {"notes.txt": "workspace/notes.txt", "code.py": "workspace/code.py"},
                },
            }
            overhead = len((json.dumps(baseline, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            artifact = prepared / "code.py"
            artifact.write_text("x" * (limit - overhead + 1))
            submission = (
                "submit",
                job,
                "--terminal",
                "plan.md",
                "--artifact",
                "notes.txt=notes.txt",
                "--artifact",
                "code.py=code.py",
                "--evidence",
                "build.log",
            )
            error = native_host(*submission, expected=1)
            assert f"{limit + 1} bytes" in error and "Reduce the artifact text" in error
            receipt = job.with_name("receipt.json")
            assert not receipt.exists()
            artifact.write_text("x" * (limit - overhead))
            native_host(*submission)
            assert receipt.stat().st_size == limit
            stdout, stderr = controller.communicate(timeout=10)
            assert controller.returncode == 2, (stdout, stderr)
            result = json.loads(stdout)
            assert (result["status"], result["phase"], result["dispatched"]) == ("budget-exhausted", "verify", 2)
        finally:
            if controller.poll() is None:
                controller.kill()


@pytest.mark.parametrize("typed", [False, True])
def test_native_mixed_replays_code_receipt_without_duplicate_work(workspace, typed):
    run = workspace / "run"
    languages = (
        {"communication_language": 'Français "Canada"', "document_output_language": "Português (Brasil)"}
        if typed
        else {}
    )
    if typed:
        prepared = prepare(
            workspace,
            kind="mixed",
            mode="A",
            budget=4,
            scenario=f"evidence\n{BRIEF_LIMITATION}",
            checks=TYPED_CHECKS,
            languages=languages,
        )
        prepared += ["--verify-worker", str(workspace / "fixture-worker")]
    else:
        prepared = prepare(workspace, kind="mixed", mode="A", budget=4)
    route = command(*prepared, "--native-host", expect=2)
    assert route["status"] == "approval-required"
    assert route["native_runs"] == []
    assert not (run / "attempts" / "2").exists()

    code_job = run / "attempts" / "2" / "job.json"
    with launch("resume", str(run), "--approve", route["proposal"]["id"]) as controller:
        wait_for(code_job)
        deadline = time.monotonic() + 5
        while state(run)["status"] != "dispatched":
            assert time.monotonic() < deadline
            time.sleep(0.02)
        controller.kill()
        controller.wait(timeout=5)
    native_host("prepare", code_job, "--bmad-root", str(REPO))
    code_workspace = code_job.parent / "workspace"
    config = tomllib.loads((code_workspace / "_bmad/config.toml").read_text(encoding="utf-8"))
    for name in ("communication_language", "document_output_language"):
        assert config["core"][name] == languages.get(name, "English")
    (code_workspace / "plan.md").write_text("---\nstatus: blocked\n---\n## Auto Run Result\n")
    sql_path = "availability.sql" if typed else "query.sql"
    sql_content = AVAILABILITY_SQL.replace("\n", "\r\n") if typed else "select 1;"
    (code_workspace / "query.sql").write_bytes(sql_content.encode())
    args = ("submit", code_job, "--terminal", "plan.md", "--artifact", f"{sql_path}=query.sql")
    native_host(*args, expected=1)
    assert not code_job.with_name("receipt.json").exists()
    (code_workspace / "plan.md").write_text("---\nstatus: built\n---\n## Auto Run Result\n")
    native_host(*args)
    native_host(*args, expected=1)

    brief_job = run / "attempts" / "3" / "job.json"
    deadline = time.monotonic() + 5
    while True:
        resumed = launch("resume", str(run))
        try:
            resumed.wait(timeout=0.4)
        except subprocess.TimeoutExpired:
            break
        stdout, stderr = resumed.communicate(timeout=5)
        assert resumed.returncode == 1 and "in progress" in stderr, (stdout, stderr)
        assert time.monotonic() < deadline
        time.sleep(0.03)
    with resumed:
        try:
            wait_for(brief_job)
            packet = json.loads(brief_job.read_text())
            assert packet["native_workflow"] == "bmad-product-brief"
            assert packet["request"]["checks"] == state(run)["request"]["checks"]
            assert packet["artifacts"] == [{"path": sql_path, "content": sql_content}]
            native_host("prepare", brief_job, "--bmad-root", str(REPO))
            document = brief_job.parent / "workspace"
            document_config = tomllib.loads((document / "_bmad/config.toml").read_text(encoding="utf-8"))
            assert document_config["core"] == config["core"]
            brief_content = (
                f"Decision: trial manual recovery.\n{BRIEF_LIMITATION}\n"
                if typed
                else "The simulation omitted false releases."
            )
            (document / "brief.md").write_text(brief_content)
            (document / ".memlog.md").write_text("# Memory")
            (document / "native.json").write_text(
                json.dumps(
                    {
                        "status": "complete",
                        "intent": "create",
                        "brief": "brief.md",
                        "memlog": ".memlog.md",
                    }
                )
            )
            native_host("submit", brief_job, "--terminal", "native.json", "--artifact", "brief.md=brief.md")
            stdout, stderr = resumed.communicate(timeout=10)
            assert resumed.returncode == 0, (stdout, stderr)
        finally:
            if resumed.poll() is None:
                resumed.kill()
    final = json.loads(stdout)
    assert final["status"] == "complete"
    assert final["dispatched"] == 4
    assert [item["workflow"] for item in final["native_runs"]] == ["bmad-build-auto", "bmad-product-brief"]
    assert {item.name for item in (run / "artifacts").iterdir()} == {"brief.md", sql_path}
    if typed:
        assert final["verification_artifact_sha256"] == final["artifact_sha256"]
        assert final["native_runs"][0]["artifact_sources"] == {sql_path: "workspace/query.sql"}
        assert final["native_runs"][0]["evidence"]["workspace/query.sql"] == final["artifact_sha256"][sql_path]
        assert (run / "artifacts" / sql_path).read_bytes() == sql_content.encode()


def test_telemetry_write_failure_still_publishes(workspace):
    run = workspace / "run"
    proposal = command(*prepare(workspace, mode="A"), expect=2)["proposal"]["id"]
    sidecar = run / "telemetry.json"
    sidecar.unlink()
    sidecar.mkdir()
    with launch("resume", str(run), "--approve", proposal) as process:
        stdout, stderr = process.communicate(timeout=20)
        assert process.returncode == 0, (stdout, stderr)
    assert json.loads(stdout)["status"] == "complete"
    assert stderr.count("unable to write telemetry snapshot") == 1
    fresh = command("telemetry", str(run))
    assert fresh["status"] == "complete"
    assert fresh["owner_inputs"] == {"answers": 0, "approvals": 1, "proposals": 1}
    assert sidecar.is_dir()


def test_telemetry_records_an_unopenable_worker_log(workspace):
    run = workspace / "run"
    proposal = command(*prepare(workspace, mode="A"), expect=2)["proposal"]["id"]
    (run / "attempts" / "2" / "worker.log").mkdir(parents=True)
    assert command("resume", str(run), "--approve", proposal, expect=2)["status"] == "interrupted"
    attempt = command("telemetry", str(run))["usage"]["attempts"][1]
    assert attempt["process_outcome"] == "log-open-error"
    assert attempt["status"] == "no-receipt"


SUBSCRIPTION_CODEX = r"""
import json
import os
import sys
from pathlib import Path

root = Path(__file__).parent
scenario = (root / "provider-scenario").read_text()
trace = root / "provider-trace"
args = sys.argv[1:]
assert "OPENAI_API_KEY" not in os.environ and "OPENAI_BASE_URL" not in os.environ
assert "ANTHROPIC_API_KEY" not in os.environ and "PYTHONPATH" not in os.environ
assert 'model_provider="openai"' in args
assert not any(setting.startswith("forced_login_method=") for setting in args)
assert 'chatgpt_base_url="https://chatgpt.com/backend-api/"' in args
assert 'openai_base_url="https://chatgpt.com/backend-api/codex"' in args
if "app-server" in args:
    assert args[-2:] == ["--listen", "stdio://"]
    for line in sys.stdin:
        request = json.loads(line)
        method = request["method"]
        with trace.open("a") as output:
            output.write(method + "\n")
        if method == "initialize":
            result = {"userAgent": "fake"}
        elif method == "initialized":
            continue
        elif method == "account/read":
            assert request["params"] == {"refreshToken": False}
            account = {"type": "chatgpt", "planType": "plus", "email": "PRIVATE_ACCOUNT_DETAIL"}
            if scenario == "signed-out":
                account = None
            if scenario == "api-key-only":
                account = {"type": "apiKey"}
            result = {"account": account, "requiresOpenaiAuth": True}
        elif method == "account/rateLimits/read":
            base = {
                "limitId": "codex",
                "primary": {"usedPercent": 30},
                "secondary": {"usedPercent": 55},
                "credits": {"hasCredits": False, "unlimited": False},
            }
            limits = {"codex": base, "extra_model": {"primary": {"usedPercent": 20}}}
            account_id = "PRIVATE_OTHER_ACCOUNT" if scenario == "different-account" else "PRIVATE_ACCOUNT_ID"
            result = {
                "ordinaryUsageAllowed": True, "rateLimits": base, "rateLimitsByLimitId": limits, "accountId": account_id,
            }
            if scenario == "unknown":
                result["ordinaryUsageAllowed"] = None
            if scenario == "credits-unknown":
                del base["credits"]
            if scenario in ("paid", "unlimited"):
                base["credits"]["hasCredits" if scenario == "paid" else "unlimited"] = True
            if scenario == "exhausted":
                limits["extra_model"]["primary"]["usedPercent"] = 100
            if scenario == "pause-before-verify" and "exec:route" in trace.read_text():
                result["ordinaryUsageAllowed"] = False
        else:
            raise AssertionError(method)
        print(json.dumps({"id": request["id"], "result": result}), flush=True)
    sys.exit()

assert args[:5] == ["--ask-for-approval", "never", "exec", "--sandbox", "read-only"]
assert "--ephemeral" in args and "--ignore-user-config" in args and "--ignore-rules" not in args
assert args[-1] == "-"
packet = json.loads(sys.stdin.read().rsplit("\n\n", 1)[1])
phase = packet.get("phase", "route")
with trace.open("a") as output:
    output.write("exec:" + phase + "\n")
if scenario == "limit-on-exec":
    print(json.dumps({"type": "turn.failed", "error": {
        "message": "You've hit your usage limit. PRIVATE_PROVIDER_DETAIL"
    }}))
    sys.exit(1)
if phase == "route":
    assert set(packet) == {"intake", "answers", "routes"}
    schema = json.loads(Path(args[args.index("--output-schema") + 1]).read_text())
    assert not schema["additionalProperties"]
    assert "small" in schema["properties"]["route_id"]["enum"]
    assert schema["properties"]["subtype"]["type"] == ["string", "null"]
    result = {"route_id": "small", "subtype": "code"}
    if scenario == "malformed":
        result["run_id"] = "forged"
    elif scenario == "wrong-subtype":
        result["subtype"] = "prd"
    elif scenario == "defer":
        result = {"route_id": None, "subtype": None}
elif phase == "verify":
    assert packet["verification_version"] == 2
    assert packet["artifact_sha256"].keys() == {"availability.sql"}
    assert Path("snapshot/availability.sql").is_file()
    result = {
        "status": "ok",
        "verification_version": 2,
        "verification_id": packet["verification_id"],
        "artifact_sha256": packet["artifact_sha256"],
        "checks": [{"id": "booking", "kind": "judgment", "status": "pass", "evidence": "Reviewed fixture"}],
    }
else:
    raise AssertionError(phase)
Path(args[args.index("--output-last-message") + 1]).write_text(json.dumps(result))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 1}}))
"""

SUBSCRIPTION_CLAUDE = r"""
import json
import sys
from pathlib import Path

assert sys.argv[1:] == ["auth", "status", "--json"]
scenario = Path(__file__).with_name("provider-scenario").read_text()
result = {
    "loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "subscriptionType": "max",
    "orgId": "PRIVATE_CLAUDE_ORG", "email": "PRIVATE_CLAUDE_EMAIL",
}
if scenario == "signed-out":
    result.update(loggedIn=False, authMethod="none")
elif scenario == "unknown-plan":
    result.update(subscriptionType=None)
elif scenario == "alternate":
    result.update(apiKeySource="PRIVATE_ACCOUNT_DETAIL")
print(json.dumps(result))
"""


def subscription_provider(workspace, monkeypatch, name, scenario):
    shim = workspace / name
    stub = SUBSCRIPTION_CODEX if name == "codex" else SUBSCRIPTION_CLAUDE
    shim.write_text(f"#!{sys.executable}\n" + stub)
    shim.chmod(0o700)
    monkeypatch.setenv("PATH", f"{workspace}{os.pathsep}{os.environ['PATH']}")
    if name == "codex":
        monkeypatch.setenv("CODEX_HOME", str(workspace / "codex-home"))
        monkeypatch.setenv("OPENAI_API_KEY", "PRIVATE_ALTERNATE_CREDENTIAL")
        monkeypatch.setenv("OPENAI_BASE_URL", "https://alternate.invalid")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "PRIVATE_OTHER_PROVIDER_CREDENTIAL")
    else:
        for name in tuple(os.environ):
            if name.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_", "CLAUDE_CODE_OAUTH_TOKEN")):
                monkeypatch.delenv(name)
    control = workspace / "provider-scenario"
    control.write_text(scenario)
    return control


def managed_intake_args(workspace, intake, *worker_flags):
    path = workspace / "subscription-intake.json"
    path.write_text(json.dumps(intake))
    return ["start", str(workspace / "run"), "--intake", str(path), *worker_flags]


@pytest.mark.parametrize(
    ("scenario", "reason"),
    [
        ("signed-out", "auth-unavailable"),
        ("api-key-only", "alternate-credentials"),
        ("unknown", "allowance-unknown"),
        ("credits-unknown", "allowance-unknown"),
        ("paid", "paid-continuation-possible"),
        ("unlimited", "paid-continuation-possible"),
        ("exhausted", "allowance-exhausted"),
    ],
)
def test_codex_subscription_preflight_blocks_without_an_attempt(workspace, monkeypatch, scenario, reason):
    subscription_provider(workspace, monkeypatch, "codex", scenario)
    executable = str(workspace / "fixture-worker")
    args = managed_intake_args(
        workspace, CODE_INTAKE, "--codex", "--native-worker", executable, "--verify-worker", executable
    )
    result = command(*args, "--confirm-plan-only", expect=2)
    assert result["status"] == "subscription-paused"
    assert result["subscription_pause"] == {"host": "codex", "reason": reason}
    assert result["dispatched"] == 0 and result["budget"] == 3
    assert "exec:" not in (workspace / "provider-trace").read_text()
    assert "PRIVATE_ACCOUNT_DETAIL" not in json.dumps(result)
    assert not list((workspace / "run" / "attempts").iterdir())


def test_codex_subscription_routes_once_after_confirmation(workspace, monkeypatch):
    subscription_provider(workspace, monkeypatch, "codex", "ready")
    run = workspace / "run"
    executable = str(workspace / "fixture-worker")
    args = managed_intake_args(
        workspace, CODE_INTAKE, "--codex", "--native-worker", executable, "--verify-worker", executable
    )
    result = command(*args, expect=2)
    assert result["subscription_pause"]["reason"] == "plan-only-unconfirmed"
    assert result["dispatched"] == 0
    assert not (workspace / "provider-trace").exists()
    run_id = state(run)["run_id"]

    result = command("resume", str(run), "--confirm-plan-only")
    assert result["status"] == "complete" and result["dispatched"] == 3
    assert result["usage"]["observed_events"] == 1
    assert state(run)["run_id"] == run_id
    assert state(run)["request"]["checks"] == CODE_INTAKE["checks"]
    trace = (workspace / "provider-trace").read_text().splitlines()
    assert trace == ["initialize", "initialized", "account/read", "account/rateLimits/read", "exec:route"]
    attempt_path = run / "attempts" / "1"
    raw = json.loads((attempt_path / "receipt.json").read_text())
    assert raw == {
        "status": "ok",
        "route_id": "small",
        "subtype": "code",
        "run_id": run_id,
        "attempt": 1,
        "intake_revision": 1,
    }

    state_path = run / "state.json"
    telemetry_path = run / "telemetry.json"
    saved = state_path.read_bytes()
    sidecar = telemetry_path.read_bytes()
    assert state(run)["subscription_account"]
    assert command("resume", str(run), "--confirm-plan-only") == result
    assert state_path.read_bytes() == saved
    assert telemetry_path.read_bytes() == sidecar

    # Repeat against a completed run whose diagnostic predates intake checkpoints.
    older_state = json.loads(saved)
    del older_state["intake_history"]
    del older_state["intake_catalog_version"]
    older_telemetry = json.loads(sidecar)
    del older_telemetry["intake"]
    saved = json.dumps(older_state).encode()
    sidecar = json.dumps(older_telemetry).encode()
    state_path.write_bytes(saved)
    telemetry_path.write_bytes(sidecar)
    assert command("resume", str(run), "--confirm-plan-only") == result
    assert state_path.read_bytes() == saved
    assert telemetry_path.read_bytes() == sidecar
    assert (workspace / "provider-trace").read_text().splitlines() == trace
    assert command("resume", str(run)) == result
    assert json.loads((run / "telemetry.json").read_text())["intake"]["route_id"] == "small"
    assert (workspace / "provider-trace").read_text().splitlines() == trace


@pytest.mark.parametrize("scenario", ["malformed", "wrong-subtype", "defer", "limit-on-exec"])
def test_codex_subscription_validates_model_decisions_and_does_not_dispatch_again(workspace, monkeypatch, scenario):
    control = subscription_provider(workspace, monkeypatch, "codex", scenario)
    executable = str(workspace / "fixture-worker")
    run = workspace / "run"
    args = managed_intake_args(
        workspace,
        CODE_INTAKE,
        "--codex",
        "--native-worker",
        executable,
        "--verify-worker",
        executable,
        "--confirm-plan-only",
    )
    result = command(*args, expect=2)
    assert result["dispatched"] == 1
    assert "PRIVATE_PROVIDER_DETAIL" not in json.dumps(result)
    assert "PRIVATE_PROVIDER_DETAIL" not in (run / "attempts" / "1" / "worker.log").read_text()
    if scenario == "limit-on-exec":
        assert result["subscription_pause"] == {"host": "codex", "reason": "allowance-exhausted"}
        control.write_text("ready")
        still_paused = command("resume", str(run), expect=2)
        assert still_paused["subscription_pause"] == result["subscription_pause"]
        assert still_paused["dispatched"] == 1
        assert (workspace / "provider-trace").read_text().splitlines().count("exec:route") == 1
    elif scenario == "defer":
        assert result["intake_gate"]["code"] == "classification-deferred"
    else:
        assert result["status"] == "interrupted"
        assert not (run / "attempts" / "1" / "receipt.json").exists()


def test_codex_subscription_resume_keeps_the_accepted_request_and_build(workspace, monkeypatch):
    control = subscription_provider(workspace, monkeypatch, "codex", "pause-before-verify")
    run = workspace / "run"
    intake = {**CODE_INTAKE, "checks": {"booking": TYPED_CHECKS["decision"]}}
    result = command(
        *managed_intake_args(
            workspace, intake, "--codex", "--native-worker", str(workspace / "fixture-worker"), "--confirm-plan-only"
        ),
        expect=2,
    )
    assert result["subscription_pause"]["reason"] == "allowance-exhausted"
    assert result["phase"] == "verify" and result["dispatched"] == 2 and result["budget"] == 3
    saved = state(run)
    built = (run / "attempts" / "2" / "receipt.json").read_bytes()
    assert not (run / "attempts" / "3").exists()

    control.write_text("ready")
    result = command("resume", str(run))
    recovered = state(run)
    assert result["status"] == "complete" and result["dispatched"] == 3
    assert recovered["run_id"] == saved["run_id"] and recovered["request"] == saved["request"]
    assert (run / "attempts" / "2" / "receipt.json").read_bytes() == built
    assert recovered["artifact_sha256"] == saved["attempts"][1]["artifact_sha256"]
    assert (workspace / "provider-trace").read_text().splitlines().count("exec:route") == 1


def test_codex_subscription_account_switch_requires_fresh_confirmation(workspace, monkeypatch):
    control = subscription_provider(workspace, monkeypatch, "codex", "pause-before-verify")
    run = workspace / "run"
    intake = {**CODE_INTAKE, "checks": {"booking": TYPED_CHECKS["decision"]}}
    paused = command(
        *managed_intake_args(
            workspace, intake, "--codex", "--native-worker", str(workspace / "fixture-worker"), "--confirm-plan-only"
        ),
        expect=2,
    )
    assert paused["phase"] == "verify" and paused["dispatched"] == 2
    accepted = state(run)["request"]
    control.write_text("different-account")
    changed = command("resume", str(run), expect=2)
    assert changed["subscription_pause"] == {"host": "codex", "reason": "account-changed"}
    assert changed["dispatched"] == 2
    assert "PRIVATE_OTHER_ACCOUNT" not in json.dumps(changed)
    assert "PRIVATE_OTHER_ACCOUNT" not in (run / "telemetry.json").read_text()
    result = command("resume", str(run), "--confirm-plan-only")
    assert result["status"] == "complete" and result["dispatched"] == 3
    assert state(run)["request"] == accepted


def test_plan_only_confirmation_refreshes_allowance_after_manual_freeze(workspace, monkeypatch):
    subscription_provider(workspace, monkeypatch, "codex", "ready")
    run = workspace / "run"
    intake = {
        **CODE_INTAKE,
        "route_id": "small",
        "subtype": "code",
        "allowance": "exhausted",
        "budget": 2,
        "checks": {"booking": TYPED_CHECKS["decision"]},
    }
    paused = command(
        *managed_intake_args(
            workspace, intake, "--codex", "--native-worker", str(workspace / "fixture-worker"), "--confirm-plan-only"
        ),
        expect=2,
    )
    assert paused["status"] == "subscription-paused" and paused["phase"] == "verify"
    assert paused["subscription_pause"]["reason"] == "allowance-exhausted"
    assert paused["dispatched"] == 1 and not paused["canonical_request_pending"]
    assert not (workspace / "provider-trace").exists()
    saved = state(run)

    resumed = command("resume", str(run), "--confirm-plan-only")
    assert resumed["status"] == "complete" and resumed["dispatched"] == 2
    assert state(run)["intake"] == saved["intake"]
    assert state(run)["request"] == saved["request"]
    assert resumed["artifact_sha256"] == saved["attempts"][0]["artifact_sha256"]
    assert (workspace / "provider-trace").read_text().splitlines()[-1] == "exec:verify"


@pytest.mark.parametrize(
    ("scenario", "reason"),
    [("signed-out", "auth-unavailable"), ("unknown-plan", "auth-unavailable"), ("alternate", "alternate-credentials")],
)
def test_claude_subscription_preflight_requires_first_party_subscription(workspace, monkeypatch, scenario, reason):
    subscription_provider(workspace, monkeypatch, "claude", scenario)
    result = command(
        *managed_intake_args(
            workspace,
            CODE_INTAKE,
            "--intake-host",
            "claude",
            "--verify-worker",
            str(workspace / "fixture-worker"),
            "--confirm-plan-only",
        ),
        expect=2,
    )
    assert result["subscription_pause"] == {"host": "claude", "reason": reason}
    assert result["dispatched"] == 0 and result["budget"] == 3


def test_claude_subscription_workspace_receipts_and_local_checker(workspace, monkeypatch):
    subscription_provider(workspace, monkeypatch, "claude", "ready")
    run = workspace / "run"
    job = run / "attempts" / "1" / "job.json"
    executable = str(workspace / "fixture-worker")
    args = managed_intake_args(
        workspace,
        CODE_INTAKE,
        "--intake-host",
        "claude",
        "--verify-worker",
        executable,
        "--native-worker",
        executable,
        "--confirm-plan-only",
    )
    with launch(*args) as controller:
        wait_for(job)
        active = command("status", str(run))
        assert active["pending_attempt"]["subscription_host"] == "claude"
        assert "Classify the pending intake" in active["next_action"]
        assert "unknown intake subtype" in native_host(
            "classify", job, "--route", "small", "--subtype", "prd", expected=1
        )
        assert not job.with_name("receipt.json").exists()
        native_host("classify", job, "--route", "small", "--subtype", "code")
        assert native_host("classify", job, "--defer", expected=1)
        stdout, stderr = controller.communicate(timeout=10)
        assert controller.returncode == 0, (stdout, stderr)
    result = json.loads(stdout)
    assert result["status"] == "complete" and result["dispatched"] == 3
    assert result["usage"]["attempts"][0]["worker"] == "native-host"
    assert result["usage"]["attempts"][2]["worker"] == "independent-checker"
    assert state(run)["request"]["checks"] == CODE_INTAKE["checks"]


def test_claude_subscription_pause_can_fall_back_to_local_workers(workspace, monkeypatch):
    subscription_provider(workspace, monkeypatch, "claude", "ready")
    run = workspace / "run"
    job = run / "attempts" / "1" / "job.json"
    executable = str(workspace / "fixture-worker")
    args = managed_intake_args(
        workspace,
        CODE_INTAKE,
        "--intake-host",
        "claude",
        "--verify-worker",
        executable,
        "--native-host",
        "--confirm-plan-only",
    )
    with launch(*args) as controller:
        wait_for(job)
        native_host("subscription-pause", job, "--reason", "allowance-unknown")
        stdout, stderr = controller.communicate(timeout=10)
        assert controller.returncode == 2, (stdout, stderr)
    paused = json.loads(stdout)
    assert paused["subscription_pause"] == {"host": "claude", "reason": "allowance-unknown"}
    assert paused["dispatched"] == 1 and paused["budget"] == 3
    run_id = state(run)["run_id"]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "PRIVATE_ALTERNATE_CREDENTIAL")
    updates = workspace / "owner-route.json"
    updates.write_text('{"route_id":"small","subtype":"code"}')
    result = command("resume", str(run), "--intake-update", str(updates), "--native-worker", executable)
    assert result["status"] == "complete" and result["dispatched"] == 3
    assert result["classification"]["source"] == "owner"
    assert state(run)["run_id"] == run_id


def test_claude_subscription_paused_retry_still_adopts_a_late_receipt(workspace, monkeypatch):
    control = subscription_provider(workspace, monkeypatch, "claude", "ready")
    run = workspace / "run"
    job = run / "attempts" / "1" / "job.json"
    executable = str(workspace / "fixture-worker")
    args = managed_intake_args(
        workspace,
        {**CODE_INTAKE, "timeout_seconds": 5},
        "--intake-host",
        "claude",
        "--verify-worker",
        executable,
        "--native-worker",
        executable,
        "--confirm-plan-only",
    )
    interrupted = command(*args, expect=2)
    assert interrupted["status"] == "interrupted" and interrupted["pending_attempt"]["number"] == 1
    revision = state(run)["intake_revision"]
    updated = update_intake(workspace, {"allowance": "exhausted"}, expect=2)
    assert updated["pending_attempt"]["number"] == 1
    assert state(run)["intake_revision"] == revision
    extended = update_intake(workspace, {"allowance": "available", "budget": 4}, expect=2)
    assert extended["pending_attempt"]["number"] == 1
    assert extended["dispatched"] == 1 and extended["budget"] == 4
    assert state(run)["intake_revision"] == revision
    assert state(run)["budget_extensions"] == [{"after_dispatch": 1, "total": 4}]
    control.write_text("signed-out")
    paused = command("resume", str(run), "--retry", expect=2)
    assert paused["subscription_pause"]["reason"] == "auth-unavailable"
    assert paused["dispatched"] == 1 and paused["pending_attempt"]["number"] == 1

    control.write_text("ready")
    updated = update_intake(workspace, {"budget": 4, "allowance": "available"}, expect=2)
    assert updated["dispatched"] == 1 and updated["pending_attempt"] == paused["pending_attempt"]
    extended = command("resume", str(run), "--budget", "5", expect=2)
    assert extended["dispatched"] == 1 and extended["pending_attempt"] == paused["pending_attempt"]
    native_host("classify", job, "--route", "small", "--subtype", "code")
    result = command("resume", str(run))
    assert result["status"] == "complete" and result["dispatched"] == 3
    telemetry = command("telemetry", str(run))
    assert telemetry["usage"]["attempts"][0]["receipt_source"] == "late-receipt"


def test_claude_subscription_pause_after_route_preserves_the_accepted_plan(workspace, monkeypatch):
    subscription_provider(workspace, monkeypatch, "claude", "ready")
    run = workspace / "run"
    route_job = run / "attempts" / "1" / "job.json"
    build_job = run / "attempts" / "2" / "job.json"
    executable = str(workspace / "fixture-worker")
    args = managed_intake_args(
        workspace,
        {**CODE_INTAKE, "budget": 4},
        "--intake-host",
        "claude",
        "--verify-worker",
        executable,
        "--native-host",
        "--confirm-plan-only",
    )
    with launch(*args) as controller:
        wait_for(route_job)
        native_host("classify", route_job, "--route", "small", "--subtype", "code")
        wait_for(build_job)
        packet = json.loads(build_job.read_text())
        assert packet["subscription_host"] == "claude" and packet["native_workflow"] == "bmad-build-auto"
        native_host("subscription-pause", build_job, "--reason", "allowance-exhausted")
        stdout, stderr = controller.communicate(timeout=10)
        assert controller.returncode == 2, (stdout, stderr)

    paused = json.loads(stdout)
    saved = state(run)
    assert paused["phase"] == "build" and paused["dispatched"] == 2
    assert paused["subscription_pause"]["reason"] == "allowance-exhausted"
    assert not paused["canonical_request_pending"] and saved["plan_only_confirmed"] is False
    assert command("resume", str(run), expect=2)["dispatched"] == 2

    result = command("resume", str(run), "--native-worker", executable)
    completed = state(run)
    assert result["status"] == "complete" and result["dispatched"] == 4
    for field in ("run_id", "request", "execution_plan"):
        assert completed[field] == saved[field]
