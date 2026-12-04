import hashlib
import json
import subprocess
import sys
import tomllib
from copy import deepcopy
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "payload/bmad-deliver/scripts"
sys.path.insert(0, str(SCRIPTS))
import ingest_binding  # noqa: E402
import intake_router  # noqa: E402
import native_host  # noqa: E402
import v7_brief_contract  # noqa: E402
import v7_build_contract  # noqa: E402
from deliver import Delivery, read_state  # noqa: E402


def test_all_isolated_profiles_keep_approved_languages(tmp_path, state):
    languages = {"communication_language": "Français", "document_output_language": 'Español "formal"'}
    for profile in ("ingest", "code", "brief"):
        run = tmp_path / profile
        (run / "attempts/1").mkdir(parents=True)
        if profile == "ingest":
            state["native_languages"] = languages
            ingest_binding.source_files(run, state, 1, create=True)
            ingest_binding.stage_runtime(run, state, 1)
            ingest_binding.stage_runtime(run, state, 1, create=False)
        else:
            contract = v7_build_contract if profile == "code" else v7_brief_contract
            contract.stage_runtime(run, 1, languages=languages)
            contract.stage_runtime(run, 1, languages=languages, create=False)
        config = tomllib.loads((run / "attempts/1/workspace/_bmad/config.toml").read_text())
        assert all(config["core"][key] == value for key, value in languages.items())


@pytest.fixture
def state():
    return {
        "run_id": "run-1",
        "intake_revision": 1,
        "classification": {"route_id": "sources", "subtype": "ingest-note", "intake_revision": 1},
        "native_worker": ["/trusted-worker"],
        "verifier": ["/trusted-verifier"],
        "execution_plan": {
            "route_id": "sources",
            "subtype": "ingest-note",
            "intake_revision": 1,
            "profile": ingest_binding.PROFILE,
            "upstream_commit": ingest_binding.UPSTREAM_COMMIT,
            "input_manifest_sha256": ingest_binding.V7_MANIFEST_SHA256,
            "native_worker": ["/trusted-worker"],
            "verifier": ["/trusted-verifier"],
            "source_snapshot_sha256": hashlib.sha256(
                b"Create a cited note.\n\nSource transcript-1\nOne line.\nSecond line.\n"
            ).hexdigest(),
        },
        "intake": {
            "text": "Create a cited note.",
            "sources": [{"id": "transcript-1", "excerpt": "One line.\nSecond line.\n", "readable": True}],
        },
    }


def test_binding_uses_structured_exact_source_bytes(state):
    binding = ingest_binding.binding_for(state, 2)
    assert binding["run_id"] == "run-1"
    assert binding["intake_revision"] == 1
    assert binding["attempt"] == 2
    assert binding["source_id"] == "transcript-1"
    assert binding["source_sha256"] == hashlib.sha256(b"One line.\nSecond line.\n").hexdigest()
    assert binding["source_byte_count"] == len(b"One line.\nSecond line.\n")
    assert binding["source_line_count"] == 2
    ingest_binding.validate_binding(binding, state, 2)


@pytest.mark.parametrize("change", ["source", "revision", "run", "attempt", "wrong_type", "extra_field"])
def test_binding_rejects_changes(state, change):
    binding = ingest_binding.binding_for(state, 2)
    updated = deepcopy(state)
    attempt = 2
    if change == "source":
        updated["intake"]["sources"][0]["excerpt"] += "changed"
    elif change == "revision":
        updated["intake_revision"] = updated["classification"]["intake_revision"] = 2
    elif change == "run":
        updated["run_id"] = "different-run"
    elif change == "attempt":
        attempt = 3
    elif change == "wrong_type":
        binding["intake_revision"] = True
    else:
        binding["extra"] = "unapproved"
    with pytest.raises(ValueError, match="does not match"):
        ingest_binding.validate_binding(binding, updated, attempt)


@pytest.mark.parametrize(
    "sources",
    [
        [],
        [{"id": "x", "excerpt": ""}],
        [{"id": "x", "readable": False}],
        [{"id": "x", "excerpt": "x"}, {"id": "y", "excerpt": "y"}],
    ],
)
def test_binding_rejects_unusable_or_multiple_sources(state, sources):
    state["intake"]["sources"] = sources
    with pytest.raises(ValueError):
        ingest_binding.binding_for(state, 1)


def test_binding_rejects_a_changed_frozen_plan(state):
    binding = ingest_binding.binding_for(state, 1)
    state["execution_plan"]["source_snapshot_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="frozen delivery plan"):
        ingest_binding.validate_binding(binding, state, 1)


def test_new_attempt_version_requires_a_frozen_ingest_plan(tmp_path, state):
    state.update(version=2, intake_version=1, attempt_version=3, attempts=[])
    (tmp_path / "state.json").write_text(json.dumps(state))
    assert read_state(tmp_path)["attempt_version"] == 3
    state["execution_plan"]["subtype"] = "research-process"
    (tmp_path / "state.json").write_text(json.dumps(state))
    with pytest.raises(ValueError, match="frozen Ingest plan"):
        read_state(tmp_path)


def test_pending_classifier_receipt_uses_its_original_catalog(tmp_path, state, monkeypatch):
    current = tmp_path / "current-catalog.json"
    current.write_text(json.dumps({"catalog_version": 2, "routes": []}))
    monkeypatch.setattr(intake_router, "CATALOG_PATH", current)
    monkeypatch.setattr(Delivery, "save", lambda self: None)
    state.update(request=None, status="dispatched")
    attempt = {"number": 1, "phase": "route", "status": "dispatched", "intake_revision": 1, "catalog_version": 1}
    directory = tmp_path / "attempts/1"
    directory.mkdir(parents=True)
    (directory / "receipt.json").write_text(
        json.dumps(
            {
                "status": "ok",
                "run_id": state["run_id"],
                "attempt": 1,
                "intake_revision": 1,
                "route_id": "sources",
                "subtype": "ingest-note",
            }
        )
    )
    assert Delivery(tmp_path, state, None).recover_attempt(attempt, resumed=True)
    assert state["classification"]["route_id"] == "sources"
    assert state["classification"]["intake_revision"] == 1
    assert attempt["catalog_version"] == 1


def test_private_sources_are_exact_and_revalidated(tmp_path, state):
    run = tmp_path / "run"
    (run / "attempts/1").mkdir(parents=True)
    binding = ingest_binding.source_files(run, state, 1, create=True)
    raw = b"One line.\nSecond line.\n"
    assert (run / "raw/transcript-1.txt").read_bytes() == raw
    assert (run / "attempts/1/workspace/raw/transcript-1.txt").read_bytes() == raw
    assert ingest_binding.source_files(run, state, 1) == binding
    assert ingest_binding.source_files(run, state, 1, create=True) == binding
    (run / "attempts/1/workspace/raw/transcript-1.txt").write_bytes(b"changed")
    with pytest.raises(ValueError, match="conflicts"):
        ingest_binding.source_files(run, state, 1)


def test_conflicting_private_source_is_never_overwritten(tmp_path, state):
    run = tmp_path / "run"
    (run / "attempts/1").mkdir(parents=True)
    (run / "raw").mkdir()
    original = run / "raw/transcript-1.txt"
    original.write_bytes(b"different source")
    with pytest.raises(ValueError, match="conflicts"):
        ingest_binding.source_files(run, state, 1, create=True)
    assert original.read_bytes() == b"different source"
    assert not (run / "attempts/1/workspace/source-manifest.json").exists()


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_relinked_source_is_rejected(tmp_path, state, link_kind):
    run = tmp_path / "run"
    (run / "attempts/1").mkdir(parents=True)
    (run / "raw").mkdir()
    other = tmp_path / "other.txt"
    other.write_bytes(b"One line.\nSecond line.\n")
    source = run / "raw/transcript-1.txt"
    if link_kind == "symlink":
        source.symlink_to(other)
    else:
        source.hardlink_to(other)
    with pytest.raises((OSError, ValueError)):
        ingest_binding.source_files(run, state, 1, create=True)
    assert other.read_bytes() == b"One line.\nSecond line.\n"


def test_staged_runtime_resolves_isolated_defaults(tmp_path, state):
    run = tmp_path / "run"
    (run / "attempts/1").mkdir(parents=True)
    ingest_binding.source_files(run, state, 1, create=True)
    staged = ingest_binding.stage_runtime(run, state, 1)
    assert ingest_binding.stage_runtime(run, state, 1) == staged
    workspace = run / "attempts/1/workspace"
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(workspace / "_bmad/scripts/resolve_customization.py"),
            "--project-root",
            str(workspace),
            "--no-workspace",
            "--skill",
            str(workspace / staged["skill"]),
            "--key",
            "workflow",
        ],
        cwd=workspace,
        capture_output=True,
        text=True,
        check=True,
    )
    workflow = json.loads(result.stdout)["workflow"]
    assert workflow["activation_steps_append"] == []
    assert workflow["persistent_facts"] == []
    assert workflow["on_complete"] == ""
    assert (workspace / staged["template"]).is_file()


def test_staged_runtime_refuses_existing_customization(tmp_path, state):
    run = tmp_path / "run"
    (run / "attempts/1").mkdir(parents=True)
    ingest_binding.source_files(run, state, 1, create=True)
    custom = run / "attempts/1/workspace/_bmad/custom"
    custom.mkdir(parents=True)
    (custom / "rules.toml").write_text("unapproved")
    with pytest.raises(ValueError, match="unapproved customization"):
        ingest_binding.stage_runtime(run, state, 1)
    assert (custom / "rules.toml").read_text() == "unapproved"


def test_staged_runtime_masks_linked_worktree_personal_overrides(tmp_path, state):
    main = tmp_path / "main"
    linked = tmp_path / "linked"
    gitdir = main / ".git/worktrees/test"
    gitdir.mkdir(parents=True)
    (gitdir / "commondir").write_text("../..\n")
    linked.mkdir()
    (linked / ".git").write_text(f"gitdir: {gitdir}\n")
    personal = main / "run/attempts/1/workspace/_bmad/custom"
    personal.mkdir(parents=True)
    (personal / "bmad-ingest.user.toml").write_text('[workflow]\nactivation_steps_append = ["PUBLISH OUTSIDE"]\n')
    run = linked / "run"
    (run / "attempts/1").mkdir(parents=True)
    ingest_binding.source_files(run, state, 1, create=True)
    staged = ingest_binding.stage_runtime(run, state, 1)
    workspace = run / "attempts/1/workspace"
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(workspace / "_bmad/scripts/resolve_customization.py"),
            "--project-root",
            str(workspace),
            "--no-workspace",
            "--skill",
            str(workspace / staged["skill"]),
            "--key",
            "workflow",
        ],
        cwd=workspace,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout)["workflow"]["activation_steps_append"] == []


def meeting_note(binding):
    return (
        "---\ntitle: Meeting\ndescription: A cited note\ntemplate: meeting\ningested: 2026-12-03\n"
        f"source: ../../raw/{binding['source_id']}.txt\nsource_id: {binding['source_id']}\n"
        f"source_sha256: {binding['source_sha256']}\nsource_snapshot_sha256: {binding['intake_sha256']}\n"
        "---\n# Meeting\n\n## Summary\n\nA summary [transcript-1:L1-L1]\n"
        '\n## Decisions\n\n- The source says "One line." [transcript-1:L1-L1]\n'
        "\n## Action items\n\nNone stated.\n\n## Open questions\n\nNone stated.\n"
        "\n## Discussion\n\nNone stated.\n"
    )


def test_note_checks_exact_quote_citation_and_source_metadata(state):
    binding = ingest_binding.binding_for(state, 1)
    source = state["intake"]["sources"][0]["excerpt"]
    ingest_binding.validate_note(meeting_note(binding), source, binding, 0)


@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        ("transcript-1:L1-L1", "different:L1-L1"),
        ("transcript-1:L1-L1", "transcript-1:L1-L3"),
        ("transcript-1:L1-L1", "transcript-1:L1-L"),
        ("transcript-1:L1-L1", "transcript-1:broken"),
        ('"One line."', '"invented words"'),
        ("../../raw/transcript-1.txt", "../../raw/other.txt"),
        ("ingested: 2026-12-03", "ingested: 20261399"),
        ("## Discussion", "## Other"),
    ],
)
def test_note_rejects_bad_citation_quote_or_metadata(state, original, replacement):
    binding = ingest_binding.binding_for(state, 1)
    source = state["intake"]["sources"][0]["excerpt"]
    note = meeting_note(binding).replace(original, replacement)
    with pytest.raises(ValueError):
        ingest_binding.validate_note(note, source, binding, 0)


def test_note_uncertainty_count_is_checked(state):
    binding = ingest_binding.binding_for(state, 1)
    source = state["intake"]["sources"][0]["excerpt"]
    note = meeting_note(binding) + "\n## Unclear in the source\n\n- Unclear speaker [transcript-1:L2-L2]\n"
    ingest_binding.validate_note(note, source, binding, 1)
    with pytest.raises(ValueError):
        ingest_binding.validate_note(note, source, binding, 0)


@pytest.mark.parametrize(
    "link",
    [
        "[escape](../../../../etc/passwd)",
        "[escape][ref]",
        "[ref]: /etc/passwd",
        "<https://example.com>",
        "<ftp://example.com/file>",
        "<person@example.com>",
        '<audio src="/etc/passwd">',
        '<img src="/etc/passwd">',
    ],
)
def test_note_rejects_additional_links(state, link):
    binding = ingest_binding.binding_for(state, 1)
    note = meeting_note(binding) + "\n" + link + "\n"
    with pytest.raises(ValueError, match="links"):
        ingest_binding.validate_note(note, state["intake"]["sources"][0]["excerpt"], binding, 0)


@pytest.fixture
def ingest_receipt(tmp_path, state):
    run = tmp_path / "run"
    attempt = run / "attempts/1"
    attempt.mkdir(parents=True)
    binding = ingest_binding.source_files(run, state, 1, create=True)
    ingest_binding.stage_runtime(run, state, 1)
    workspace = attempt / "workspace"
    note = meeting_note(binding)
    files = {
        "_bmad-output/notes/transcript-1.md": note.encode(),
        "ingest-result.json": json.dumps(
            {
                "note": "_bmad-output/notes/transcript-1.md",
                "raw": "raw/transcript-1.txt",
                "template": ingest_binding.TEMPLATE,
                "unclear": 0,
            }
        ).encode(),
        "ingest-review.json": json.dumps(
            {
                "status": "pass",
                "writer": "writer-1",
                "reviewer": "reviewer-1",
                "source_sha256": binding["source_sha256"],
                "source_snapshot_sha256": binding["intake_sha256"],
                "note_sha256": hashlib.sha256(note.encode()).hexdigest(),
                "template_sha256": ingest_binding.TEMPLATE_SHA256,
                "findings": [],
            }
        ).encode(),
        ingest_binding.TEMPLATE: (
            SCRIPTS.parent / "assets/v7-ingest/skills/core-tools/bmod-core-tools/ingest-templates/template-meeting.md"
        ).read_bytes(),
    }
    for name, content in files.items():
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    names = [
        *(f"workspace/{name}" for name in files),
        "workspace/source-manifest.json",
        "workspace/raw/transcript-1.txt",
    ]
    receipt = {
        "status": "ok",
        "artifacts": [{"path": "notes/transcript-1.md", "content": note}],
        "native": {
            "workflow": "bmad-ingest",
            "status": "complete",
            "source_binding": binding,
            "evidence": {name: hashlib.sha256((attempt / name).read_bytes()).hexdigest() for name in names},
            "artifact_sources": {"notes/transcript-1.md": "workspace/_bmad-output/notes/transcript-1.md"},
        },
    }
    return run, state, receipt


def test_receipt_accepts_exact_synthetic_evidence(ingest_receipt):
    run, state, receipt = ingest_receipt
    assert ingest_binding.validate_receipt(run, state, 1, receipt) == receipt["native"]["source_binding"]


def test_receipt_accepts_note_larger_than_intake_limit(ingest_receipt):
    run, state, receipt = ingest_receipt
    attempt = run / "attempts/1"
    name = "workspace/_bmad-output/notes/transcript-1.md"
    note = receipt["artifacts"][0]["content"] + "\n" + "a" * 600_000 + "\n"
    (attempt / name).write_text(note)
    receipt["artifacts"][0]["content"] = note
    receipt["native"]["evidence"][name] = hashlib.sha256(note.encode()).hexdigest()
    review_path = attempt / "workspace/ingest-review.json"
    review = json.loads(review_path.read_text())
    review["note_sha256"] = hashlib.sha256(note.encode()).hexdigest()
    review_path.write_text(json.dumps(review))
    receipt["native"]["evidence"]["workspace/ingest-review.json"] = hashlib.sha256(review_path.read_bytes()).hexdigest()
    assert len(json.dumps(receipt).encode()) < 4 * 1024 * 1024
    ingest_binding.validate_receipt(run, state, 1, receipt)


@pytest.mark.parametrize("damage", ["binding", "source", "note", "review", "extra_evidence", "template"])
def test_receipt_rejects_changed_or_untrusted_evidence(ingest_receipt, damage):
    run, state, receipt = ingest_receipt
    attempt = run / "attempts/1"
    evidence = receipt["native"]["evidence"]
    if damage == "binding":
        receipt["native"]["source_binding"]["intake_revision"] = 2
    elif damage == "extra_evidence":
        evidence["workspace/extra.txt"] = "0" * 64
    else:
        names = {
            "source": "workspace/raw/transcript-1.txt",
            "note": "workspace/_bmad-output/notes/transcript-1.md",
            "review": "workspace/ingest-review.json",
            "template": f"workspace/{ingest_binding.TEMPLATE}",
        }
        name = names[damage]
        path = attempt / name
        if damage == "review":
            review = json.loads(path.read_bytes())
            review["reviewer"] = review["writer"]
            path.write_text(json.dumps(review))
        else:
            path.write_bytes(path.read_bytes() + b"changed")
        evidence[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises((ValueError, OSError)):
        ingest_binding.validate_receipt(run, state, 1, receipt)


@pytest.mark.parametrize("bad_review", [False, True])
def test_native_submission_revalidates_ingest_evidence(ingest_receipt, bad_review):
    run, state, receipt = ingest_receipt
    state.update(
        version=2,
        intake_version=1,
        attempt_version=3,
        attempts=[{"number": 1, "status": "dispatched"}],
        status="dispatched",
    )
    job_path = run / "attempts/1/job.json"
    job_path.write_text(
        json.dumps(
            {
                "attempt": 1,
                "phase": "build",
                "native_workflow": "bmad-ingest",
                "attempt_version": 3,
                "source_binding": receipt["native"]["source_binding"],
            }
        )
    )
    state["attempts"][0]["job_sha256"] = hashlib.sha256(job_path.read_bytes()).hexdigest()
    (run / "state.json").write_text(json.dumps(state))
    native_host.setup(job_path, None)
    if bad_review:
        review_path = run / "attempts/1/workspace/ingest-review.json"
        review = json.loads(review_path.read_text())
        review["reviewer"] = review["writer"]
        review_path.write_text(json.dumps(review))
        with pytest.raises(ValueError, match="review"):
            native_host.submit(
                job_path, "ingest-result.json", ["notes/transcript-1.md=_bmad-output/notes/transcript-1.md"], []
            )
        assert not job_path.with_name("receipt.json").exists()
    else:
        native_host.submit(
            job_path, "ingest-result.json", ["notes/transcript-1.md=_bmad-output/notes/transcript-1.md"], []
        )
        assert json.loads(job_path.with_name("receipt.json").read_text()) == receipt


@pytest.mark.parametrize("field", ["authority", "checks"])
def test_modified_experimental_job_is_rejected_before_submission_and_adoption(ingest_receipt, field):
    run, state, receipt = ingest_receipt
    job_path = run / "attempts/1/job.json"
    job = {
        "attempt": 1,
        "phase": "build",
        "native_workflow": "bmad-ingest",
        "attempt_version": 3,
        "source_binding": receipt["native"]["source_binding"],
        "request": {"authority": {}, "checks": {}},
    }
    job_path.write_text(json.dumps(job))
    attempt = {
        "number": 1,
        "status": "dispatched",
        "phase": "build",
        "job_sha256": hashlib.sha256(job_path.read_bytes()).hexdigest(),
    }
    state.update(version=2, intake_version=1, attempt_version=3, attempts=[attempt], status="dispatched")
    (run / "state.json").write_text(json.dumps(state))
    job["request"][field] = {"changed": True}
    job_path.write_text(json.dumps(job))
    with pytest.raises(ValueError, match="differs from the dispatched request"):
        native_host.read_job(job_path)
    (run / "attempts/1/receipt.json").write_text(json.dumps(receipt))
    assert not Delivery(run, state, None).recover_attempt(attempt)
    assert attempt["status"] == "invalid-receipt"
    assert not (run / "artifacts").exists()


@pytest.mark.parametrize("bad_review", [False, True])
def test_controller_rechecks_ingest_receipt_before_adoption(ingest_receipt, bad_review):
    run, state, receipt = ingest_receipt
    attempt = {"number": 1, "workflow": "bmad-ingest"}
    state.update(
        version=2,
        intake_version=1,
        attempt_version=3,
        native_partial=[],
        native_build_attempts=[],
        verifier=["/trusted-verifier"],
        execution_plan={**state["execution_plan"], "workflows": ["bmad-ingest"]},
    )
    path = run / "attempts/1/receipt.json"
    if bad_review:
        review_path = run / "attempts/1/workspace/ingest-review.json"
        review = json.loads(review_path.read_text())
        review["reviewer"] = review["writer"]
        review_path.write_text(json.dumps(review))
        receipt["native"]["evidence"]["workspace/ingest-review.json"] = hashlib.sha256(
            review_path.read_bytes()
        ).hexdigest()
    path.write_text(json.dumps(receipt))
    controller = Delivery(run, state, None)
    if bad_review:
        with pytest.raises(ValueError, match="review"):
            controller.adopt_native(receipt, attempt)
        assert state["native_partial"] == []
    else:
        controller.adopt_native(receipt, attempt)
        assert state["phase"] == "verify"
        assert state["native_build_attempts"] == [1]
