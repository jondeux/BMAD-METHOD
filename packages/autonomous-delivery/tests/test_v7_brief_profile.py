import hashlib
import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "payload/bmad-deliver/scripts"))
import v7_brief_contract  # noqa: E402


@pytest.fixture
def brief_state():
    native, verifier = ["/trusted-native"], ["/trusted-verifier"]
    return {
        "version": 2,
        "run_id": "run-brief",
        "native_worker": native,
        "verifier": verifier,
        "v7_brief_profile": v7_brief_contract.profile_for(native, verifier, blocking_reviewers=True),
        "request": {
            "kind": "non-code",
            "intake": {"kind": "idea", "text": "A synthetic approved source."},
            "authority": {"mode": "C", "outcome": "Decide", "deliverable": "Product Brief"},
            "checks": {"source": {"kind": "source-inspection", "behavior": "Preserve the source."}},
            "budget": 3,
        },
    }


def test_v7_brief_helpers_merge_the_pinned_template_offline(tmp_path):
    run = tmp_path / "run"
    (run / "attempts/1").mkdir(parents=True)
    staged = v7_brief_contract.stage_runtime(run, 1)
    assert v7_brief_contract.stage_runtime(run, 1, create=False) == staged
    workspace = run / "attempts/1/workspace"
    merged = workspace / "merged-template.md"
    env = {
        "PATH": os.environ["PATH"],
        "UV_OFFLINE": "1",
        "UV_NO_INDEX": "1",
        "UV_FIND_LINKS": str(workspace / "_bmad/v7-brief/wheelhouse"),
        "UV_PYTHON": sys.executable,
        "TMPDIR": str(tmp_path),
    }
    result = subprocess.run(
        [
            "uv",
            "run",
            "--no-cache",
            str(workspace / "_bmad/scripts/list_templates.py"),
            "--libraries-of",
            str(workspace / staged["skill"]),
            str(workspace / staged["template"]),
            "--project-root",
            str(workspace),
            "--template",
            "brief",
            "--merge",
            str(merged),
        ],
        cwd=workspace,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    report = json.loads(result.stdout)
    assert report["merged"] == str(merged)
    assert report["unreachable"] == [] and report["tool_sources"] == []
    (brief,) = report["templates"]
    assert brief["id"] == "brief" and brief["view"] == "never" and brief["order_problems"] == []
    assert Path(brief["guidance"]) == workspace / "_bmad/v7-brief/templates/guidance-method.md"
    assert Path(brief["rubric"]) == workspace / "_bmad/v7-brief/templates/rubric-planning.md"
    assert merged.is_file()
    document = workspace / "progress-fixture.md"
    document.write_bytes(merged.read_bytes())
    progress = subprocess.run(
        [
            "uv",
            "run",
            "--no-cache",
            str(workspace / staged["skill"] / "scripts/progress.py"),
            "--project-root",
            str(workspace),
            str(document),
            str(merged),
        ],
        cwd=workspace,
        capture_output=True,
        text=True,
        env=env,
    )
    assert progress.returncode == 0, (progress.stdout, progress.stderr)
    assert json.loads(progress.stdout)["next_phase"] == "finalize"


def test_v7_brief_rejects_unapproved_customization(tmp_path):
    run = tmp_path / "run"
    (run / "attempts/1/workspace/_bmad/custom").mkdir(parents=True)
    custom = run / "attempts/1/workspace/_bmad/custom/rules.toml"
    custom.write_text("unapproved")
    with pytest.raises(ValueError, match="unapproved customization"):
        v7_brief_contract.stage_runtime(run, 1)
    assert custom.read_text() == "unapproved"


def test_v7_brief_binds_both_source_copies_and_the_approved_request(tmp_path, brief_state):
    run = tmp_path / "run"
    (run / "attempts/1").mkdir(parents=True)
    binding = v7_brief_contract.source_files(run, brief_state, 1, create=True)
    assert v7_brief_contract.source_files(run, brief_state, 1) == binding
    assert (run / "raw/brief-source.txt").read_text() == "A synthetic approved source."
    assert (run / "attempts/1/workspace/raw/brief-source.txt").read_text() == "A synthetic approved source."
    changed = deepcopy(brief_state)
    changed["request"]["intake"]["text"] += " changed"
    with pytest.raises(ValueError, match="conflicts"):
        v7_brief_contract.source_files(run, changed, 1)


def test_v7_brief_does_not_reinterpret_another_named_document(brief_state):
    brief_state["request"]["authority"]["deliverable"] = "Business Case"
    with pytest.raises(ValueError, match="explicitly requested Product Brief"):
        v7_brief_contract.binding_for(brief_state, 1)


@pytest.fixture
def brief_receipt(tmp_path, brief_state):
    run = tmp_path / "run"
    attempt = run / "attempts/1"
    attempt.mkdir(parents=True)
    (attempt / "tmp").mkdir()
    staged = v7_brief_contract.stage_runtime(run, 1)
    binding = v7_brief_contract.source_files(run, brief_state, 1, create=True)
    workspace = attempt / "workspace"
    merged = workspace / "merged-template.md"
    env = {
        "PATH": os.environ["PATH"],
        "UV_OFFLINE": "1",
        "UV_NO_INDEX": "1",
        "UV_FIND_LINKS": str(workspace / "_bmad/v7-brief/wheelhouse"),
        "UV_PYTHON": sys.executable,
        "TMPDIR": str(tmp_path),
    }
    result = subprocess.run(
        [
            "uv",
            "run",
            "--no-cache",
            str(workspace / "_bmad/scripts/list_templates.py"),
            "--libraries-of",
            str(workspace / staged["skill"]),
            str(workspace / staged["template"]),
            "--project-root",
            str(workspace),
            "--template",
            "brief",
            "--merge",
            str(merged),
        ],
        cwd=workspace,
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    (workspace / "brief-template-report.json").write_text(result.stdout)
    document = (
        "---\ntitle: Synthetic Product Brief\nstatus: final\ntemplate: brief\n"
        "sources: [../raw/brief-source.txt]\n---\n# Brief\n"
        "\n## Executive summary\n\nSummary.\n\n## Problem\n\nProblem.\n\n## Solution\n\nSolution.\n"
        "\n## What makes it different\n\nDifference.\n\n## Who it serves\n\nUsers.\n"
        "\n## Success criteria\n\nMeasure.\n\n## Scope\n\nScope.\n"
    )
    doc = workspace / "documents/brief.md"
    doc.parent.mkdir()
    doc.write_text(document)
    (workspace / "brief-result.json").write_text(
        json.dumps(
            {
                "status": "complete",
                "intent": "create",
                "template": "brief",
                "document": "documents/brief.md",
                "companions": [],
                "assumptions": [],
                "open_questions": [],
                "external_handoffs": [],
            }
        )
    )
    template = workspace / staged["template"]
    (workspace / "brief-review.json").write_text(
        json.dumps(
            {
                "status": "pass",
                "writer": "fixture-writer",
                "reviewer": "fixture-reviewer",
                "findings": [],
                "source_sha256": binding["source_sha256"],
                "request_sha256": binding["request_sha256"],
                "document_sha256": hashlib.sha256(doc.read_bytes()).hexdigest(),
                "template_sha256": hashlib.sha256(template.read_bytes()).hexdigest(),
                "merged_template_sha256": hashlib.sha256(merged.read_bytes()).hexdigest(),
            }
        )
    )
    names = [
        "workspace/documents/brief.md",
        "workspace/raw/brief-source.txt",
        "workspace/brief-source-manifest.json",
        "workspace/brief-result.json",
        "workspace/brief-review.json",
        "workspace/brief-template-report.json",
        "workspace/merged-template.md",
        f"workspace/{staged['template']}",
    ]
    receipt = {
        "status": "ok",
        "artifacts": [{"path": "brief.md", "content": document}],
        "native": {
            "workflow": "bmad-product-brief",
            "status": "complete",
            "profile": brief_state["v7_brief_profile"],
            "source_binding": binding,
            "artifact_sources": {"brief.md": "workspace/documents/brief.md"},
            "evidence": {name: hashlib.sha256((attempt / name).read_bytes()).hexdigest() for name in names},
        },
    }
    return run, brief_state, receipt


def test_v7_brief_receipt_accepts_exact_reviewed_evidence(brief_receipt):
    run, state, receipt = brief_receipt
    assert v7_brief_contract.validate_receipt(run, state, 1, receipt) == receipt["native"]["source_binding"]


def test_v7_brief_rejects_quoted_duplicate_template(brief_receipt):
    run, _, _ = brief_receipt
    doc = (run / "attempts/1/workspace/documents/brief.md").read_text()
    with pytest.raises(ValueError, match="frontmatter"):
        v7_brief_contract.validate_document(doc.replace("template: brief", 'template: brief\n"template": prd'))


@pytest.mark.parametrize("damage", ["partial", "wrong-template", "source", "review", "source-link", "merged"])
def test_v7_brief_receipt_rejects_invalid_evidence(brief_receipt, damage):
    run, state, receipt = brief_receipt
    attempt = run / "attempts/1"
    evidence = receipt["native"]["evidence"]
    if damage in ("partial", "wrong-template"):
        name = "workspace/brief-result.json"
        path = attempt / name
        result = json.loads(path.read_text())
        result["status" if damage == "partial" else "template"] = "partial" if damage == "partial" else "prd"
        path.write_text(json.dumps(result))
    elif damage == "source":
        name = "workspace/raw/brief-source.txt"
        path = attempt / name
        path.write_text("changed source")
    elif damage == "review":
        name = "workspace/brief-review.json"
        path = attempt / name
        review = json.loads(path.read_text())
        review["reviewer"] = review["writer"]
        path.write_text(json.dumps(review))
    elif damage == "source-link":
        name = "workspace/documents/brief.md"
        path = attempt / name
        path.write_text(path.read_text().replace("../raw/brief-source.txt", "../../elsewhere"))
    else:
        name = "workspace/merged-template.md"
        path = attempt / name
        path.write_text(path.read_text() + "\nTransformed template.\n")
        review_path = attempt / "workspace/brief-review.json"
        review = json.loads(review_path.read_text())
        review["merged_template_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        review_path.write_text(json.dumps(review))
        evidence["workspace/brief-review.json"] = hashlib.sha256(review_path.read_bytes()).hexdigest()
    evidence[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises((ValueError, OSError)):
        v7_brief_contract.validate_receipt(run, state, 1, receipt)
