#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# ///
"""Collect results from a native BMad workflow in a delivery attempt workspace."""

import argparse
import hashlib
import json
import re
import shutil
import sys
import time
from pathlib import Path

import ingest_binding
import intake_router
import subscription
import v7_brief_contract
import v7_build_contract
from bundle_layout import RUNTIME_FILES
from deliver import (
    BUILD_AUTO,
    INGEST,
    INGEST_ATTEMPT_VERSION,
    MAX_JSON_BYTES,
    PRODUCT_BRIEF,
    V7_BRIEF_ATTEMPT_VERSION,
    V7_CODE_ATTEMPT_VERSION,
    VERIFICATION_VERSION,
    commit_receipt,
    native_languages,
    pending_attempt,
    positive_int,
    read_json,
    read_state,
    require,
    validate_artifacts,
    validate_experimental_job,
)
from run_telemetry import DIAGNOSTIC_CODES

BUNDLED_NATIVE = Path(__file__).resolve().parents[1] / "assets/native"


def read_job(path, *, allow_intake=False):
    job = read_json(path, limit=MAX_JSON_BYTES * 4)
    require(isinstance(job, dict), "job must be a JSON object")
    if allow_intake and job.get("phase") == "route":
        require(
            job.get("subscription_host") == "claude" and job.get("intake_version") == intake_router.INTAKE_VERSION,
            "not a Claude workspace intake job",
        )
    else:
        require(
            job.get("phase") == "build"
            and (
                job.get("native_workflow") in (BUILD_AUTO, PRODUCT_BRIEF)
                or (job.get("native_workflow") == INGEST and job.get("attempt_version") == INGEST_ATTEMPT_VERSION)
            ),
            "not a native build job",
        )
    number = job.get("attempt")
    require(
        path.name == "job.json" and positive_int(number) and path.parent.name == str(number),
        "invalid native attempt path",
    )
    run = path.parent.parent.parent
    if (run / "state.json").is_file():
        validate_experimental_job(path, read_state(run))
    if job.get("native_workflow") == INGEST:
        state = read_state(path.parent.parent.parent)
        require(state.get("attempt_version") == INGEST_ATTEMPT_VERSION, "Ingest requires its saved attempt version")
        ingest_binding.validate_binding(job.get("source_binding"), state, number)
    if "native_profile" in job:
        state = read_state(path.parent.parent.parent)
        if job.get("attempt_version") == V7_BRIEF_ATTEMPT_VERSION:
            require(
                job.get("native_workflow") == PRODUCT_BRIEF
                and state.get("attempt_version") == V7_BRIEF_ATTEMPT_VERSION
                and job["native_profile"] == v7_brief_contract.validate_profile(state),
                "invalid v7 Brief job profile",
            )
            v7_brief_contract.validate_binding(job.get("source_binding"), state, number)
        else:
            require(
                job.get("native_workflow") == BUILD_AUTO
                and job.get("attempt_version") == V7_CODE_ATTEMPT_VERSION
                and state.get("attempt_version") == V7_CODE_ATTEMPT_VERSION
                and job["native_profile"] == v7_build_contract.validate_profile(state),
                "invalid v7 Build Auto job profile",
            )
    return job


def workspace_file(workspace, name, *, include_text=False):
    path = workspace / name
    require(
        path.is_relative_to(workspace) and path.resolve() == path and path.is_file(),
        f"expected a regular file in the native workspace: {name}",
    )
    if include_text:
        require(
            path.stat().st_size <= MAX_JSON_BYTES,
            f"Native text file {name} exceeds {MAX_JSON_BYTES} bytes. Reduce the text and resubmit.",
        )
    return path


def setup(job_path, bmad_root):
    job = read_job(job_path)
    languages = native_languages(job.get("native_languages", {}))
    run = job_path.parent.parent.parent
    if (run / "state.json").is_file():
        state = read_state(run)
        if job["attempt"] <= len(state["attempts"]):
            pending = pending_attempt(state)
            require(pending is not None and pending["number"] == job["attempt"], "attempt is closed for preparation")
    require(not job_path.with_name("receipt.json").exists(), "native job already has a receipt")
    if job.get("native_workflow") == INGEST:
        require(bmad_root is None, "Ingest requires its pinned bundled runtime")
        ingest_binding.stage_runtime(run, state, job["attempt"])
        return job_path.parent / "workspace"
    if job.get("native_profile"):
        require(bmad_root is None, "v7 profiles require their pinned bundled runtime")
        if job["attempt_version"] == V7_BRIEF_ATTEMPT_VERSION:
            v7_brief_contract.stage_runtime(run, job["attempt"], languages=state.get("native_languages", {}))
            v7_brief_contract.source_files(run, state, job["attempt"])
        else:
            v7_build_contract.stage_runtime(run, job["attempt"], languages=state.get("native_languages", {}))
        return job_path.parent / "workspace"
    core = bmad_root / "skills/core-tools/bmad/scripts" if bmad_root else BUNDLED_NATIVE / "runtime"
    require(
        all((core / name).is_file() for name in RUNTIME_FILES),
        "missing native setup scripts. Use the beta bundle or supply --bmad-root with a matching checkout.",
    )
    if bmad_root:
        for name in RUNTIME_FILES:
            source = core / name
            pinned = BUNDLED_NATIVE / "runtime" / name
            require(
                source.resolve() == source
                and pinned.is_file()
                and pinned.resolve() == pinned
                and hashlib.sha256(source.read_bytes()).digest() == hashlib.sha256(pinned.read_bytes()).digest(),
                f"native setup script does not match the pinned runtime: {name}",
            )
    workspace = job_path.parent / "workspace"
    scripts = workspace / "_bmad/scripts"
    scripts.mkdir(parents=True)
    for name in RUNTIME_FILES:
        shutil.copyfile(core / name, scripts / name)
    language_config = "".join(
        f"{name} = {json.dumps(value, ensure_ascii=False)}\n" for name, value in languages.items()
    )
    (workspace / "_bmad/config.toml").write_text(
        '[core]\nproject_name = "Delivery"\noutput_folder = "{project-root}/_bmad-output"\n'
        + language_config
        + '[modules.bmm]\nplanning_artifacts = "{project-root}/_bmad-output/planning"\n'
        'implementation_artifacts = "{project-root}/_bmad-output"\n',
        encoding="utf-8",
    )
    return workspace


def terminal_evidence(workflow, workspace, terminal):
    if workflow == BUILD_AUTO:
        plan = terminal.read_text(encoding="utf-8")
        parts = plan.split("---", 2)
        require(len(parts) == 3 and not parts[0].strip(), "Build Auto plan needs frontmatter")
        match = re.search(r"(?m)^status:\s*['\"]?(built|done)['\"]?\s*$", parts[1])
        require(match and "## Auto Run Result" in parts[2], "Build Auto needs a completed plan and Auto Run Result")
        return match[1], [terminal]
    require(workflow == PRODUCT_BRIEF, "unsupported native workflow")
    result = read_json(terminal)
    require(isinstance(result, dict), "Product Brief result must be a JSON object")
    require(
        result.get("status") == "complete" and result.get("intent") == "create",
        "Product Brief needs its native headless completion result",
    )
    brief = workspace_file(workspace, result["brief"])
    memlog = workspace_file(workspace, result["memlog"])
    require(
        memlog.name == ".memlog.md" and brief.name == "brief.md" and brief.parent == memlog.parent,
        "Product Brief and its memlog must belong to the same workspace",
    )
    return result["status"], [terminal, brief, memlog]


def submit(job_path, terminal_name, artifact_specs, evidence_names):
    job = read_job(job_path)
    workspace = job_path.parent / "workspace"
    require(workspace.resolve() == workspace and workspace.is_dir(), "native workspace not initialized")
    if job.get("native_workflow") == INGEST:
        return submit_ingest(job_path, job, terminal_name, artifact_specs, evidence_names)
    if job.get("attempt_version") == V7_BRIEF_ATTEMPT_VERSION:
        return submit_v7_brief(job_path, job, terminal_name, artifact_specs, evidence_names)
    terminal = workspace_file(workspace, terminal_name, include_text=True)
    workflow = job["native_workflow"]
    if job.get("native_profile"):
        require(
            terminal_name == "plan.md" and len(evidence_names) == 1,
            "v7 Build Auto needs its assigned plan and renderer manifest",
        )
        v7_build_contract.validate_render(workspace, evidence_names[0])
        status = v7_build_contract.validate_terminal(
            terminal.read_text(encoding="utf-8"), reviewers_available=job["native_profile"]["blocking_reviewers"]
        )
        evidence = [terminal]
    else:
        status, evidence = terminal_evidence(workflow, workspace, terminal)
    artifacts = []
    adopted_paths = []
    versioned = job.get("verification_version") == VERIFICATION_VERSION
    for spec in artifact_specs:
        published, separator, source = spec.partition("=")
        require(separator and published and source, "--artifact requires PUBLISHED_PATH=WORKSPACE_PATH")
        path = workspace_file(workspace, source, include_text=True)
        if versioned:
            content = path.read_bytes().decode("utf-8")
        else:
            content = path.read_text(encoding="utf-8")
        artifacts.append({"path": published, "content": content})
        evidence.append(path)
        adopted_paths.append(path)
    if workflow != BUILD_AUTO:
        require(evidence[1] in adopted_paths, "published artifacts must include the native Product Brief")
    validate_artifacts(artifacts)
    evidence.extend(workspace_file(workspace, name) for name in evidence_names)
    files = {}
    for path in dict.fromkeys(evidence):
        with path.open("rb") as handle:
            files[path.relative_to(job_path.parent).as_posix()] = hashlib.file_digest(handle, "sha256").hexdigest()
    receipt = {
        "status": "ok",
        "artifacts": artifacts,
        "native": {"workflow": workflow, "status": status, "evidence": files},
    }
    if versioned:
        receipt["native"]["artifact_sources"] = {
            artifact["path"]: path.relative_to(job_path.parent).as_posix()
            for artifact, path in zip(artifacts, adopted_paths, strict=True)
        }
    if job.get("native_profile"):
        receipt["native"].update(profile=job["native_profile"], renderer_manifest=evidence_names[0])
        run = job_path.parent.parent.parent
        v7_build_contract.validate_receipt(run, read_state(run), job["attempt"], receipt)
    commit_receipt(job_path, receipt)


def submit_ingest(job_path, job, terminal_name, artifact_specs, evidence_names):
    binding = job["source_binding"]
    source_id = binding["source_id"]
    published = f"notes/{source_id}.md"
    note = f"_bmad-output/notes/{source_id}.md"
    require(terminal_name == "ingest-result.json", "Ingest requires its assigned terminal path")
    require(artifact_specs == [f"{published}={note}"] and not evidence_names, "invalid Ingest artifact selection")
    workspace = job_path.parent / "workspace"
    sources = [
        note,
        f"raw/{source_id}.txt",
        "source-manifest.json",
        "ingest-result.json",
        "ingest-review.json",
        ingest_binding.TEMPLATE,
    ]
    files = {}
    for name in sources:
        path = workspace_file(workspace, name, include_text=True)
        files[path.relative_to(job_path.parent).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    content = workspace_file(workspace, note, include_text=True).read_bytes().decode("utf-8")
    receipt = {
        "status": "ok",
        "artifacts": [{"path": published, "content": content}],
        "native": {
            "workflow": INGEST,
            "status": "complete",
            "evidence": files,
            "artifact_sources": {published: f"workspace/{note}"},
            "source_binding": binding,
        },
    }
    run = job_path.parent.parent.parent
    ingest_binding.validate_receipt(run, read_state(run), job["attempt"], receipt)
    commit_receipt(job_path, receipt)


def submit_v7_brief(job_path, job, terminal_name, artifact_specs, evidence_names):
    require(terminal_name == "brief-result.json", "v7 Brief requires its assigned terminal path")
    require(
        artifact_specs == ["brief.md=documents/brief.md"] and not evidence_names, "invalid v7 Brief artifact selection"
    )
    workspace = job_path.parent / "workspace"
    names = (
        "documents/brief.md",
        "raw/brief-source.txt",
        "brief-source-manifest.json",
        "brief-result.json",
        "brief-review.json",
        "brief-template-report.json",
        "merged-template.md",
        "_bmad/v7-brief/templates/template-brief.md",
    )
    evidence = {}
    for name in names:
        path = workspace_file(workspace, name, include_text=True)
        evidence[path.relative_to(job_path.parent).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    document = workspace_file(workspace, "documents/brief.md", include_text=True).read_bytes().decode("utf-8")
    receipt = {
        "status": "ok",
        "artifacts": [{"path": "brief.md", "content": document}],
        "native": {
            "workflow": PRODUCT_BRIEF,
            "status": "complete",
            "profile": job["native_profile"],
            "source_binding": job["source_binding"],
            "evidence": evidence,
            "artifact_sources": {"brief.md": "workspace/documents/brief.md"},
        },
    }
    run = job_path.parent.parent.parent
    v7_brief_contract.validate_receipt(run, read_state(run), job["attempt"], receipt)
    commit_receipt(job_path, receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    wait = commands.add_parser("wait")
    wait.add_argument("job", type=Path)
    wait.add_argument("receipt", type=Path)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("job", type=Path)
    prepare.add_argument("--bmad-root", type=Path, help="matching source checkout instead of the bundled runtime")
    complete = commands.add_parser("submit")
    complete.add_argument("job", type=Path)
    complete.add_argument("--terminal", required=True)
    complete.add_argument("--artifact", action="append", required=True)
    complete.add_argument("--evidence", action="append", default=[])
    classify = commands.add_parser("classify")
    classify.add_argument("job", type=Path)
    choice = classify.add_mutually_exclusive_group(required=True)
    choice.add_argument("--route")
    choice.add_argument("--defer", action="store_true")
    classify.add_argument("--subtype")
    pause = commands.add_parser("subscription-pause")
    pause.add_argument("job", type=Path)
    pause.add_argument("--reason", choices=subscription.PAUSE_REASONS, required=True)
    failed = commands.add_parser("fail")
    failed.add_argument("job", type=Path)
    failed.add_argument("--reason", required=True)
    failed.add_argument("--diagnostic-code", choices=DIAGNOSTIC_CODES)
    args = parser.parse_args()
    try:
        job_path = args.job.resolve(strict=True)
        if args.command == "wait":
            job = read_job(job_path, allow_intake=True)
            require(args.receipt == job_path.with_name("receipt.json"), "invalid receipt path")
            until = time.monotonic() + job["timeout_seconds"]
            while time.monotonic() < until:
                if args.receipt.exists():
                    return 0
                time.sleep(0.15)
            raise ValueError("native host did not submit a result before the timeout")
        if args.command == "prepare":
            print(setup(job_path, args.bmad_root.resolve() if args.bmad_root else None))
        elif args.command == "submit":
            submit(job_path, args.terminal, args.artifact, args.evidence)
        elif args.command == "classify":
            job = read_job(job_path, allow_intake=True)
            require(job["phase"] == "route", "not a Claude workspace intake job")
            commit_receipt(job_path, intake_router.classification_receipt(job, args.route, args.subtype))
        elif args.command == "subscription-pause":
            job = read_job(job_path, allow_intake=True)
            commit_receipt(job_path, subscription.pause_receipt(job, args.reason))
        else:
            read_job(job_path)
            require(bool(args.reason.strip()), "native failure reason is required")
            result = {"status": "failed", "error": args.reason}
            if args.diagnostic_code:
                result["diagnostic_code"] = args.diagnostic_code
            commit_receipt(job_path, result)
    except (OSError, ValueError, KeyError) as exc:
        print(f"Native BMad host: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
