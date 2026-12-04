"""Pinned offline inputs for the experimental v7 Product Brief profile."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

import ingest_binding
import v7_build_contract

PROFILE = "v7.1.0-facilitate-product-brief"
UPSTREAM_COMMIT = "d3861524fe06d70d3acfe28e993b6671f50ee022"
MANIFEST_SHA256 = "3bb43ee78d0d5639d5356d42eaf59608dd7d15ddaec0027edfa61e6a8362efbd"
DEPENDENCY_MANIFEST_SHA256 = "36e5797b21457155c5c90d3ebb82b2df9645f0ec03edba3d25a2611c2097dd00"
OVERRIDE = b'[workflow]\nview = "never"\n'


def profile_for(native_worker, verifier, *, blocking_reviewers):
    v7_build_contract.profile_for(native_worker, verifier, blocking_reviewers=blocking_reviewers)
    return {
        "id": PROFILE,
        "upstream_commit": UPSTREAM_COMMIT,
        "input_manifest_sha256": MANIFEST_SHA256,
        "dependency_manifest_sha256": DEPENDENCY_MANIFEST_SHA256,
        "template": "brief",
        "view": "never",
        "blocking_reviewers": True,
        "native_worker": list(native_worker),
        "verifier": list(verifier),
    }


def validate_profile(state):
    profile = state.get("v7_brief_profile")
    if not isinstance(profile, dict):
        raise ValueError("v7 Brief profile is missing")
    expected = profile_for(
        state.get("native_worker"), state.get("verifier"), blocking_reviewers=profile.get("blocking_reviewers")
    )
    if profile.keys() != expected.keys() or any(
        type(profile[key]) is not type(value) or profile[key] != value for key, value in expected.items()
    ):
        raise ValueError("v7 Brief profile differs from the pinned worker contract")
    request = state.get("request")
    if state.get("version") != 2 or not isinstance(request, dict) or request.get("kind") not in ("non-code", "mixed"):
        raise ValueError("v7 Brief requires a typed Product Brief or mixed request")
    authority = request.get("authority", {})
    name = authority.get("deliverable") if isinstance(authority, dict) else None
    if name is not None and (not isinstance(name, str) or not re.search(r"\bproduct brief\b", name, re.IGNORECASE)):
        raise ValueError("v7 Brief requires an explicitly requested Product Brief")
    if not isinstance(state.get("run_id"), str) or not state["run_id"]:
        raise ValueError("v7 Brief requires a run ID")
    return profile


def binding_for(state, attempt):
    profile = validate_profile(state)
    if type(attempt) is not int or attempt < 1:
        raise ValueError("v7 Brief requires a positive attempt number")
    request = state["request"]
    intake = request.get("intake", {})
    text = intake.get("text") if isinstance(intake, dict) else None
    if not isinstance(text, str) or not text.strip() or "\x00" in text:
        raise ValueError("v7 Brief requires readable approved input")
    data = text.encode("utf-8")
    canonical = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "binding_version": 1,
        "profile": profile["id"],
        "run_id": state["run_id"],
        "attempt": attempt,
        "request_sha256": hashlib.sha256(canonical).hexdigest(),
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "source_byte_count": len(data),
    }


def validate_binding(binding, state, attempt):
    expected = binding_for(state, attempt)
    if (
        not isinstance(binding, dict)
        or binding.keys() != expected.keys()
        or any(type(binding[key]) is not type(value) or binding[key] != value for key, value in expected.items())
    ):
        raise ValueError("v7 Brief binding differs from the approved request")


def source_files(run, state, attempt, *, create=False):
    binding = binding_for(state, attempt)
    run = Path(run).absolute()
    if run.resolve() != run:
        raise ValueError("v7 Brief run path must not be redirected")
    source = state["request"]["intake"]["text"].encode("utf-8")
    manifest = (json.dumps(binding, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    with ExitStack() as stack:
        root = os.open(run, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, root)
        attempts = ingest_binding._open_dir(stack, root, "attempts")
        current = ingest_binding._open_dir(stack, attempts, str(attempt))
        private_raw = ingest_binding._open_dir(stack, root, "raw", create=create)
        workspace = ingest_binding._open_dir(stack, current, "workspace", create=create)
        workspace_raw = ingest_binding._open_dir(stack, workspace, "raw", create=create)
        files = (
            (private_raw, "brief-source.txt", source),
            (workspace_raw, "brief-source.txt", source),
            (workspace, "brief-source-manifest.json", manifest),
        )
        targets = []
        for directory, name, expected in files:
            actual = ingest_binding._read_file(directory, name)
            if actual is not None and actual != expected:
                raise ValueError(f"v7 Brief input conflicts with the approved source: {name}")
            if actual is None and not create:
                raise ValueError(f"v7 Brief input is missing: {name}")
            targets.append((directory, name, expected, actual is not None))
        for directory, name, content, present in targets:
            if not present:
                ingest_binding._write_new(directory, name, content)
    return binding


def validate_document(document):
    if not isinstance(document, str):
        raise ValueError("v7 Brief document must be UTF-8 text")
    parts = document.split("---\n", 2)
    if len(parts) != 3 or parts[0]:
        raise ValueError("v7 Brief requires frontmatter")
    frontmatter, body = parts[1:]
    v7_build_contract.validate_frontmatter(frontmatter)
    for name, expected in (("status", "final"), ("template", "brief")):
        if v7_build_contract._scalar(frontmatter, name) != expected:
            raise ValueError(f"v7 Brief requires {name}: {expected}")
    if not v7_build_contract._scalar(frontmatter, "title").strip():
        raise ValueError("v7 Brief requires a title")
    sources = re.findall(r"(?m)^sources\s*:\s*([^\n]+)$", frontmatter)
    if len(sources) != 1 or not re.fullmatch(
        r"\[\s*(?:\.\./raw/brief-source\.txt|'\.\./raw/brief-source\.txt'|\"\.\./raw/brief-source\.txt\")\s*\]",
        sources[0].strip(),
    ):
        raise ValueError("v7 Brief must retain its approved source link")
    for heading in (
        "Executive summary",
        "Problem",
        "Solution",
        "What makes it different",
        "Who it serves",
        "Success criteria",
        "Scope",
    ):
        matches = list(re.finditer(rf"(?mi)^## {re.escape(heading)}\s*$", body))
        if len(matches) != 1:
            raise ValueError(f"v7 Brief needs exactly one {heading} section")
        section = body[matches[0].end() :]
        next_heading = re.search(r"(?m)^##\s+", section)
        if next_heading:
            section = section[: next_heading.start()]
        if not re.sub(r"<!--.*?-->", "", section, flags=re.DOTALL).strip():
            raise ValueError(f"v7 Brief {heading} section must not be empty")
    if "<!-- open -->" in body or re.search(r"\b(?:TBD|TODO|FIXME|XXX)\b", body):
        raise ValueError("v7 Brief contains unfinished content")


def validate_receipt(run, state, attempt, result):
    profile = validate_profile(state)
    binding = source_files(run, state, attempt)
    stage_runtime(run, attempt, languages=state.get("native_languages", {}), create=False)
    native = result.get("native") if isinstance(result, dict) else None
    if (
        not isinstance(native, dict)
        or result.get("status") != "ok"
        or native.get("workflow") != "bmad-product-brief"
        or native.get("status") != "complete"
        or native.get("profile") != profile
        or not isinstance(native.get("source_binding"), dict)
        or set(native) != {"workflow", "status", "profile", "source_binding", "evidence", "artifact_sources"}
    ):
        raise ValueError("v7 Brief requires its pinned native receipt")
    validate_binding(native["source_binding"], state, attempt)
    expected = {
        "workspace/documents/brief.md",
        "workspace/raw/brief-source.txt",
        "workspace/brief-source-manifest.json",
        "workspace/brief-result.json",
        "workspace/brief-review.json",
        "workspace/brief-template-report.json",
        "workspace/merged-template.md",
        "workspace/_bmad/v7-brief/templates/template-brief.md",
    }
    evidence = native.get("evidence")
    if (
        not isinstance(evidence, dict)
        or set(evidence) != expected
        or native.get("artifact_sources") != {"brief.md": "workspace/documents/brief.md"}
    ):
        raise ValueError("v7 Brief evidence inventory differs from the supported profile")
    contents = {}
    run = Path(run).absolute()
    with ExitStack() as stack:
        root = os.open(run, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, root)
        attempts = ingest_binding._open_dir(stack, root, "attempts")
        directory = ingest_binding._open_dir(stack, attempts, str(attempt))
        for name, sha in evidence.items():
            parts = name.split("/")
            parent = directory
            for part in parts[:-1]:
                parent = ingest_binding._open_dir(stack, parent, part)
            data = ingest_binding._read_file(parent, parts[-1], limit=4 * 1024 * 1024)
            if data is None or hashlib.sha256(data).hexdigest() != sha:
                raise ValueError(f"v7 Brief evidence hash mismatch: {name}")
            contents[name] = data
    try:
        terminal = json.loads(contents["workspace/brief-result.json"])
        review = json.loads(contents["workspace/brief-review.json"])
        report = json.loads(contents["workspace/brief-template-report.json"])
        document = contents["workspace/documents/brief.md"].decode("utf-8")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("v7 Brief evidence must contain valid UTF-8 and JSON") from exc
    required_keys = {
        "status",
        "intent",
        "template",
        "document",
        "companions",
        "assumptions",
        "open_questions",
        "external_handoffs",
    }
    if (
        not isinstance(terminal, dict)
        or set(terminal) != required_keys
        or (terminal["status"], terminal["intent"], terminal["template"], terminal["document"])
        != ("complete", "create", "brief", "documents/brief.md")
        or terminal["companions"] != []
        or terminal["open_questions"] != []
        or terminal["external_handoffs"] != []
        or not isinstance(terminal["assumptions"], list)
        or not all(isinstance(item, str) for item in terminal["assumptions"])
    ):
        raise ValueError("v7 Brief terminal result is incomplete or outside the supported profile")
    validate_document(document)
    workspace = run / "attempts" / str(attempt) / "workspace"
    templates = report.get("templates") if isinstance(report, dict) else None
    if (
        not isinstance(templates, list)
        or len(templates) != 1
        or not isinstance(templates[0], dict)
        or templates[0].get("id") != "brief"
        or templates[0].get("file") != str(workspace / "_bmad/v7-brief/templates/template-brief.md")
        or templates[0].get("view") != "never"
        or templates[0].get("order_problems") != []
        or templates[0].get("guidance") != str(workspace / "_bmad/v7-brief/templates/guidance-method.md")
        or templates[0].get("rubric") != str(workspace / "_bmad/v7-brief/templates/rubric-planning.md")
        or report.get("merged") != str(workspace / "merged-template.md")
        or report.get("unreachable") != []
        or report.get("tool_sources") != []
        or report.get("missing") != []
    ):
        raise ValueError("v7 Brief template selection differs from the pinned local profile")
    scratch_root = run / "attempts" / str(attempt) / "tmp"
    if not scratch_root.is_dir() or scratch_root.resolve() != scratch_root:
        raise ValueError("v7 Brief needs its isolated temporary directory")
    with tempfile.TemporaryDirectory(prefix="brief-template-check-", dir=scratch_root) as scratch:
        regenerated = Path(scratch) / "merged.md"
        env = {
            "PATH": os.environ.get("PATH", ""),
            "UV_OFFLINE": "1",
            "UV_NO_INDEX": "1",
            "UV_FIND_LINKS": str(workspace / "_bmad/v7-brief/wheelhouse"),
            "UV_PYTHON": sys.executable,
            "TMPDIR": scratch,
            "GIT_CEILING_DIRECTORIES": str(workspace.parent),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        try:
            checked = subprocess.run(
                [
                    "uv",
                    "run",
                    "--no-cache",
                    str(workspace / "_bmad/scripts/list_templates.py"),
                    "--libraries-of",
                    str(workspace / "_bmad/v7-brief/bmad-facilitate"),
                    str(workspace / "_bmad/v7-brief/templates/template-brief.md"),
                    "--project-root",
                    str(workspace),
                    "--template",
                    "brief",
                    "--merge",
                    str(regenerated),
                ],
                cwd=workspace,
                capture_output=True,
                text=True,
                env=env,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("v7 Brief template revalidation could not run offline") from exc
        if checked.returncode != 0:
            raise ValueError("v7 Brief template revalidation failed offline")
        try:
            fresh_report = json.loads(checked.stdout)
        except json.JSONDecodeError as exc:
            raise ValueError("v7 Brief template revalidation returned invalid JSON") from exc
        if {key: value for key, value in report.items() if key != "merged"} != {
            key: value for key, value in fresh_report.items() if key != "merged"
        } or regenerated.read_bytes() != contents["workspace/merged-template.md"]:
            raise ValueError("v7 Brief merged template differs from the pinned local template")
    template_hash = hashlib.sha256(contents["workspace/_bmad/v7-brief/templates/template-brief.md"]).hexdigest()
    expected_review = {
        "status": "pass",
        "source_sha256": binding["source_sha256"],
        "request_sha256": binding["request_sha256"],
        "document_sha256": hashlib.sha256(contents["workspace/documents/brief.md"]).hexdigest(),
        "template_sha256": template_hash,
        "merged_template_sha256": hashlib.sha256(contents["workspace/merged-template.md"]).hexdigest(),
        "findings": [],
    }
    if (
        not isinstance(review, dict)
        or set(review) != {*expected_review, "writer", "reviewer"}
        or any(review.get(key) != value for key, value in expected_review.items())
        or not all(isinstance(review.get(key), str) and review[key].strip() for key in ("writer", "reviewer"))
        or review["writer"] == review["reviewer"]
    ):
        raise ValueError("v7 Brief review is incomplete or does not bind the exact inputs")
    if result.get("artifacts") != [{"path": "brief.md", "content": document}]:
        raise ValueError("v7 Brief artifact differs from the reviewed document")
    return binding


def stage_runtime(run, attempt, *, languages=None, create=True):
    """Stage the pinned analyst, Facilitate, template, and offline helpers."""
    v7_build_contract.require_renderer_dependency()
    if type(attempt) is not int or attempt < 1:
        raise ValueError("v7 Brief requires a positive attempt number")
    run = Path(run).absolute()
    if run.resolve() != run:
        raise ValueError("v7 Brief run path must not be redirected")
    vendor = Path(__file__).resolve().parents[1] / "assets/v7-brief"
    data = (vendor / "manifest.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != MANIFEST_SHA256:
        raise ValueError("v7 Brief input manifest differs from its pin")
    manifest = json.loads(data)
    if manifest.get("upstream_commit") != UPSTREAM_COMMIT or manifest.get("runtime_dependencies") != {
        "pyyaml": "6.0.3"
    }:
        raise ValueError("v7 Brief inputs have the wrong revision or dependencies")
    files = {"_bmad/config.toml": ingest_binding.project_config(languages or {})}
    roots = {
        "skills/core-tools/bmad-facilitate/": "_bmad/v7-brief/bmad-facilitate/",
        "skills/method/bmad-agent-analyst/": "_bmad/v7-brief/bmad-agent-analyst/",
        "skills/core-tools/bmad/scripts/": "_bmad/scripts/",
        "skills/method/bmod-method/doc-templates/": "_bmad/v7-brief/templates/",
    }
    for source, expected in manifest["files"].items():
        prefix = next((prefix for prefix in roots if source.startswith(prefix)), None)
        if prefix is None:
            raise ValueError("v7 Brief input manifest has an unexpected path")
        path = vendor / source
        if not path.is_file() or path.resolve() != path:
            raise ValueError("v7 Brief input is missing or redirected")
        contents = path.read_bytes()
        if hashlib.sha256(contents).hexdigest() != expected:
            raise ValueError(f"v7 Brief input differs from its pin: {source}")
        files[roots[prefix] + source.removeprefix(prefix)] = contents
    dependencies = vendor.parent / "v7-brief-dependencies"
    deps_data = (dependencies / "manifest.json").read_bytes()
    if hashlib.sha256(deps_data).hexdigest() != DEPENDENCY_MANIFEST_SHA256:
        raise ValueError("v7 Brief dependency manifest differs from its pin")
    deps = json.loads(deps_data)
    files["_bmad/v7-brief/wheelhouse/manifest.json"] = deps_data
    for name, expected in deps["files"].items():
        path = dependencies / name
        if not path.is_file() or path.resolve() != path or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"v7 Brief dependency differs from its pin: {name}")
        files[f"_bmad/v7-brief/wheelhouse/{name}"] = path.read_bytes()
    with ExitStack() as stack:
        root = os.open(run, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, root)
        attempts = ingest_binding._open_dir(stack, root, "attempts")
        current = ingest_binding._open_dir(stack, attempts, str(attempt))
        workspace = ingest_binding._open_dir(stack, current, "workspace", create=create)
        bmad = ingest_binding._open_dir(stack, workspace, "_bmad", create=create)
        ingest_binding._guard_customization(
            stack,
            bmad,
            ("bmad-facilitate", "bmad-agent-analyst"),
            create=create,
            fixed={"bmad-facilitate.toml": OVERRIDE},
            empty_dirs=("facilitate-templates",),
        )
        targets = []
        for name, expected in files.items():
            parts = name.split("/")
            parent = workspace
            for part in parts[:-1]:
                parent = ingest_binding._open_dir(stack, parent, part, create=create)
            actual = ingest_binding._read_file(parent, parts[-1], limit=4 * 1024 * 1024)
            if actual is not None and actual != expected:
                raise ValueError(f"v7 Brief workspace contains a conflicting runtime file: {name}")
            if actual is None and not create:
                raise ValueError(f"v7 Brief workspace is missing a runtime file: {name}")
            targets.append((parent, parts[-1], expected, actual is not None))
        for parent, name, content, present in targets:
            if not present:
                ingest_binding._write_new(parent, name, content)
    return {"skill": "_bmad/v7-brief/bmad-facilitate", "template": "_bmad/v7-brief/templates/template-brief.md"}
