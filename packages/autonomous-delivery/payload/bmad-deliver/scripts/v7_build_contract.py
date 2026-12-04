"""Terminal checks for the staged, disabled v7 standalone Build Auto profile."""

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tomllib
from contextlib import ExitStack
from pathlib import Path

import ingest_binding

UPSTREAM_COMMIT = "d3861524fe06d70d3acfe28e993b6671f50ee022"
MANIFEST_SHA256 = "17683238f88d65a4a24d00f7b1cd900e96c508a754a44ac0adf1e14e977e412f"
PROFILE = "v7.1.0-build-auto-oneshot-quick"
RENDERER_SHA256 = "73bafdf24b674392b89b1fa4d9f993ea80268469c26f0310191a28f8dfa6a18f"
DEPENDENCY_MANIFEST_SHA256 = "93e8865c2e1ba6e5b2aa1b92380714f4b1996500e0bec08ac3b51679c76a75c5"


def profile_for(native_worker, verifier, *, blocking_reviewers):
    if (
        not isinstance(native_worker, list)
        or not native_worker
        or not isinstance(verifier, list)
        or len(verifier) != 1
        or not all(isinstance(value, str) and value for value in [*native_worker, *verifier])
        or native_worker == verifier
    ):
        raise ValueError("v7 Build Auto requires separate trusted native and verification workers")
    if blocking_reviewers is not True:
        raise ValueError("v7 Build Auto requires blocking reviewer capability")
    return {
        "id": PROFILE,
        "upstream_commit": UPSTREAM_COMMIT,
        "input_manifest_sha256": MANIFEST_SHA256,
        "renderer_sha256": RENDERER_SHA256,
        "renderer_version": 2,
        "jinja2_version": "3.1.6",
        "dependency_manifest_sha256": DEPENDENCY_MANIFEST_SHA256,
        "route": "oneshot",
        "review": "quick",
        "baseline_revision": "NO_VCS",
        "blocking_reviewers": True,
        "native_worker": list(native_worker),
        "verifier": list(verifier),
    }


def validate_profile(state):
    profile = state.get("v7_code_profile")
    if not isinstance(profile, dict):
        raise ValueError("v7 Build Auto profile differs from the pinned worker contract")
    expected = profile_for(
        state.get("native_worker"), state.get("verifier"), blocking_reviewers=profile.get("blocking_reviewers")
    )
    if profile.keys() != expected.keys() or any(
        type(profile[key]) is not type(value) or profile[key] != value for key, value in expected.items()
    ):
        raise ValueError("v7 Build Auto profile differs from the pinned worker contract")
    if (
        state.get("version") != 2
        or not isinstance(state.get("request"), dict)
        or state["request"].get("kind") != "code"
    ):
        raise ValueError("v7 Build Auto requires an isolated typed code request")
    return profile


def require_renderer_dependency():
    libc, libc_version = platform.libc_ver()
    try:
        glibc = tuple(int(part) for part in libc_version.split(".")[:2])
    except ValueError:
        glibc = ()
    if (
        sys.implementation.name != "cpython"
        or sys.version_info[:2] != (3, 11)
        or platform.system() != "Linux"
        or platform.machine() != "aarch64"
        or libc != "glibc"
        or glibc < (2, 17)
        or not shutil.which("uv")
    ):
        raise ValueError("offline v7 profiles require uv and CPython 3.11 on Linux aarch64 with glibc 2.17+")


def stage_runtime(run, attempt, *, languages=None, create=True):
    """Stage the paired renderer and workflow without inheriting workspace rules."""
    require_renderer_dependency()
    if type(attempt) is not int or attempt < 1:
        raise ValueError("Build Auto requires a positive attempt number")
    run = Path(run).absolute()
    if run.resolve() != run:
        raise ValueError("Build Auto run path must not be redirected")
    vendor = Path(__file__).resolve().parents[1] / "assets/v7-build"
    manifest_data = (vendor / "manifest.json").read_bytes()
    if hashlib.sha256(manifest_data).hexdigest() != MANIFEST_SHA256:
        raise ValueError("Build Auto input manifest does not match the pinned release")
    manifest = json.loads(manifest_data)
    if manifest.get("upstream_commit") != UPSTREAM_COMMIT or manifest.get("runtime_dependencies") != {
        "jinja2": "3.1.6"
    }:
        raise ValueError("Build Auto inputs have the wrong revision or dependencies")
    files = {"_bmad/config.toml": ingest_binding.project_config(languages or {})}
    dependencies = vendor.parent / "v7-build-dependencies"
    deps_data = (dependencies / "manifest.json").read_bytes()
    if hashlib.sha256(deps_data).hexdigest() != DEPENDENCY_MANIFEST_SHA256:
        raise ValueError("Build Auto dependency manifest does not match the pinned inputs")
    deps = json.loads(deps_data)
    files["_bmad/v7-build/wheelhouse/manifest.json"] = deps_data
    for name, expected in deps["files"].items():
        path = dependencies / name
        if not path.is_file() or path.resolve() != path or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Build Auto offline dependency differs from its pin: {name}")
        files[f"_bmad/v7-build/wheelhouse/{name}"] = path.read_bytes()
    skill_prefix = "skills/method/bmad-build-auto/"
    script_prefix = "skills/core-tools/bmad/scripts/"
    for source, expected in manifest["files"].items():
        if source.startswith(skill_prefix):
            target = "_bmad/v7-build/bmad-build-auto/" + source.removeprefix(skill_prefix)
        elif source.startswith(script_prefix):
            target = "_bmad/scripts/" + source.removeprefix(script_prefix)
        else:
            raise ValueError("Build Auto input manifest has an unexpected path")
        path = vendor / source
        if not path.is_file() or path.resolve() != path:
            raise ValueError("Build Auto input is missing or redirected")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"Build Auto input differs from its pin: {source}")
        files[target] = data
    with ExitStack() as stack:
        root = os.open(run, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, root)
        attempts = ingest_binding._open_dir(stack, root, "attempts")
        current = ingest_binding._open_dir(stack, attempts, str(attempt))
        workspace = ingest_binding._open_dir(stack, current, "workspace", create=create)
        bmad = ingest_binding._open_dir(stack, workspace, "_bmad", create=create)
        ingest_binding._guard_customization(stack, bmad, "bmad-build-auto", create=create)
        targets = []
        for name, expected in files.items():
            parts = name.split("/")
            parent = workspace
            for part in parts[:-1]:
                parent = ingest_binding._open_dir(stack, parent, part, create=create)
            actual = ingest_binding._read_file(parent, parts[-1])
            if actual is not None and actual != expected:
                raise ValueError(f"Build Auto workspace contains a conflicting runtime file: {name}")
            if actual is None and not create:
                raise ValueError(f"Build Auto workspace is missing a runtime file: {name}")
            targets.append((parent, parts[-1], expected, actual is not None))
        for parent, name, content, present in targets:
            if not present:
                ingest_binding._write_new(parent, name, content)
    return {"skill": "_bmad/v7-build/bmad-build-auto", "renderer": "_bmad/scripts/render_skill.py"}


def validate_render(workspace, manifest_name):
    """Validate the renderer provenance and every generated workflow file."""
    workspace = Path(workspace).absolute()
    relative = Path(manifest_name)
    parts = relative.parts
    if (
        relative.is_absolute()
        or len(parts) != 6
        or parts[:3] != ("_bmad", "render", "bmad-build-auto")
        or parts[-1] != "manifest.json"
        or not all(re.fullmatch(r"[A-Za-z0-9_.-]+", part) and part not in (".", "..") for part in parts)
    ):
        raise ValueError("Build Auto renderer manifest path is invalid")
    path = workspace / relative
    if not path.is_file() or path.resolve() != path or path.stat().st_nlink != 1:
        raise ValueError("Build Auto renderer manifest is missing or redirected")
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("Build Auto renderer manifest exceeds its size limit")
    manifest = json.loads(path.read_bytes())
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema_version") != 1
        or manifest.get("skill") != "bmad-build-auto"
    ):
        raise ValueError("Build Auto renderer manifest is invalid")
    inputs = manifest.get("inputs")
    if not isinstance(inputs, dict):
        raise ValueError("Build Auto renderer inputs are missing")
    values = inputs.get("resolved_values")
    vendor = Path(__file__).resolve().parents[1] / "assets/v7-build"
    pins_data = (vendor / "manifest.json").read_bytes()
    if hashlib.sha256(pins_data).hexdigest() != MANIFEST_SHA256:
        raise ValueError("Build Auto input manifest does not match the pinned release")
    pins = json.loads(pins_data)["files"]
    skill_prefix = "skills/method/bmad-build-auto/"
    expected_sources = {
        name.removeprefix(skill_prefix): sha
        for name, sha in pins.items()
        if name.startswith(skill_prefix)
        and name.removeprefix(skill_prefix) not in ("SKILL.md", "bmod.toml", "customize.toml")
    }
    customization = tomllib.loads((vendor / f"{skill_prefix}customize.toml").read_text())["workflow"]
    expected_values = {
        "customization.workflow.route": "oneshot",
        "customization.workflow.review": "quick",
        "customization.workflow.activation_steps_prepend": [],
        "customization.workflow.activation_steps_append": [],
        "customization.workflow.persistent_facts": [],
        "customization.workflow.on_complete": "",
        "customization.workflow.quick_lenses": customization["quick_lenses"],
        "config.core.output_folder": str(workspace / "_bmad-output"),
        "initiative_folder": str(workspace / "_bmad-output"),
    }
    if (
        inputs.get("renderer_sha256") != RENDERER_SHA256
        or inputs.get("jinja2_version") != "3.1.6"
        or inputs.get("project_root") != str(workspace)
        or inputs.get("skill_root") != str(workspace / "_bmad/v7-build/bmad-build-auto")
        or inputs.get("source_sha256") != expected_sources
        or not isinstance(values, dict)
        or any(values.get(key) != value for key, value in expected_values.items())
    ):
        raise ValueError("Build Auto renderer inputs differ from the pinned isolated profile")
    outputs = manifest.get("outputs")
    if not isinstance(outputs, dict) or set(outputs) != set(expected_sources):
        raise ValueError("Build Auto renderer outputs differ from the pinned workflow")
    identity = json.dumps(inputs, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if (
        manifest.get("generation_hash") != hashlib.sha256(identity).hexdigest()[:20]
        or path.parent.name != manifest["generation_hash"]
    ):
        raise ValueError("Build Auto renderer generation does not match its inputs")
    for name, expected in outputs.items():
        output = path.parent / name
        if (
            not output.is_relative_to(path.parent)
            or output.resolve() != output
            or not output.is_file()
            or output.stat().st_nlink != 1
            or hashlib.sha256(output.read_bytes()).hexdigest() != expected
        ):
            raise ValueError(f"Build Auto rendered output differs from its manifest: {name}")
    return manifest


def _scalar(frontmatter, name):
    matches = re.findall(rf"(?m)^{re.escape(name)}\s*:\s*([^\n]*)$", frontmatter)
    if len(matches) != 1:
        raise ValueError(f"Build Auto plan needs exactly one {name} field")
    value = matches[0].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def validate_frontmatter(frontmatter):
    """Require unambiguous top-level keys in the bounded YAML profile."""
    keys = set()
    for line in frontmatter.splitlines():
        if not line.strip() or line.lstrip().startswith("#") or line[0].isspace():
            continue
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):(?:[ \t]|$)", line)
        if match is None or match[1] in keys:
            raise ValueError("document has ambiguous or duplicate frontmatter keys")
        keys.add(match[1])


def validate_terminal(plan, *, reviewers_available, previous_status=None):
    """Accept a completed isolated build, never a checkpoint or unreviewed result."""
    if reviewers_available is not True:
        raise ValueError("v7 Build Auto requires blocking reviewer capability")
    if not isinstance(plan, str):
        raise ValueError("Build Auto plan must be text")
    parts = plan.split("---\n", 2)
    if len(parts) != 3 or parts[0]:
        raise ValueError("Build Auto plan requires frontmatter")
    frontmatter, body = parts[1:]
    validate_frontmatter(frontmatter)
    status = _scalar(frontmatter, "status")
    if status != "built" and not (status == "done" and previous_status == "done"):
        raise ValueError("Build Auto has not produced an eligible final status")
    if _scalar(frontmatter, "baseline_revision") != "NO_VCS":
        raise ValueError("v7 standalone Build Auto requires NO_VCS")
    if _scalar(frontmatter, "review") != "quick":
        raise ValueError("v7 standalone Build Auto requires quick review")
    if not re.fullmatch(r"\[\s*['\"]?quick['\"]?\s*\]", _scalar(frontmatter, "lenses_ran")):
        raise ValueError("v7 standalone Build Auto requires the quick review lens")
    headers = list(re.finditer(r"(?m)^## Auto Run Result\s*$", body))
    if len(headers) != 1:
        raise ValueError("Build Auto needs exactly one Auto Run Result")
    section = body[headers[0].end() :]
    next_heading = re.search(r"(?m)^##\s+", section)
    if next_heading:
        section = section[: next_heading.start()]
    statuses = re.findall(r"(?m)^\s*(?:-\s*)?Status:\s*([^\n]+?)\s*$", section)
    if len(statuses) != 1 or statuses[0] != status:
        raise ValueError("Build Auto result status must match its frontmatter exactly once")
    return status


def validate_receipt(run, state, attempt, result):
    """Validate an isolated Code receipt without trusting the native submitter."""
    profile = validate_profile(state)
    native = result.get("native") if isinstance(result, dict) else None
    if (
        not isinstance(native, dict)
        or result.get("status") != "ok"
        or native.get("workflow") != "bmad-build-auto"
        or native.get("profile") != profile
        or set(native) != {"workflow", "status", "evidence", "artifact_sources", "profile", "renderer_manifest"}
    ):
        raise ValueError("v7 Build Auto requires its pinned native receipt")
    manifest_name = native["renderer_manifest"]
    if not isinstance(manifest_name, str):
        raise ValueError("v7 Build Auto requires its renderer manifest")
    evidence = native["evidence"]
    sources = native["artifact_sources"]
    artifacts = result.get("artifacts")
    if (
        not isinstance(evidence, dict)
        or not isinstance(sources, dict)
        or not isinstance(artifacts, list)
        or not artifacts
    ):
        raise ValueError("v7 Build Auto requires artifact evidence")
    if any(
        not isinstance(item, dict) or not isinstance(item.get("path"), str) or not isinstance(item.get("content"), str)
        for item in artifacts
    ) or any(not isinstance(path, str) for path in sources.values()):
        raise ValueError("v7 Build Auto artifact paths and contents must be text")
    if set(sources) != {item["path"] for item in artifacts} or len(sources) != len(artifacts):
        raise ValueError("v7 Build Auto artifacts differ from their source map")
    required = {"workspace/plan.md", f"workspace/{manifest_name}", *sources.values()}
    if set(evidence) != required:
        raise ValueError("v7 Build Auto evidence inventory is invalid")
    run = Path(run).absolute()
    if run.resolve() != run:
        raise ValueError("Build Auto run path must not be redirected")
    stage_runtime(run, attempt, languages=state.get("native_languages", {}), create=False)
    contents = {}
    with ExitStack() as stack:
        root = os.open(run, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, root)
        attempts = ingest_binding._open_dir(stack, root, "attempts")
        directory = ingest_binding._open_dir(stack, attempts, str(attempt))
        for name, sha in evidence.items():
            if not isinstance(name, str) or not name.startswith("workspace/"):
                raise ValueError("Build Auto evidence path is invalid")
            parts = name.split("/")
            if not all(re.fullmatch(r"[A-Za-z0-9_.-]+", part) and part not in (".", "..") for part in parts):
                raise ValueError("Build Auto evidence path is invalid")
            parent = directory
            for part in parts[:-1]:
                parent = ingest_binding._open_dir(stack, parent, part)
            data = ingest_binding._read_file(parent, parts[-1], limit=4 * 1024 * 1024)
            if data is None or hashlib.sha256(data).hexdigest() != sha:
                raise ValueError(f"Build Auto evidence hash mismatch: {name}")
            contents[name] = data
    workspace = run / "attempts" / str(attempt) / "workspace"
    validate_render(workspace, manifest_name)
    scratch = run / "attempts" / str(attempt) / "tmp"
    if not scratch.is_dir() or scratch.resolve() != scratch:
        raise ValueError("v7 Build Auto needs its isolated temporary directory")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "UV_OFFLINE": "1",
        "UV_NO_INDEX": "1",
        "UV_FIND_LINKS": str(workspace / "_bmad/v7-build/wheelhouse"),
        "UV_PYTHON": sys.executable,
        "TMPDIR": str(scratch),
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
                str(workspace / "_bmad/scripts/render_skill.py"),
                "--project-root",
                str(workspace),
                "--skill",
                str(workspace / "_bmad/v7-build/bmad-build-auto"),
                "--require-version",
                "2",
                "--no-workspace",
                "--set",
                "workflow.route=oneshot",
                "--set",
                "workflow.review=quick",
            ],
            cwd=workspace,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("v7 Build Auto renderer revalidation could not run offline") from exc
    if (
        checked.returncode != 0
        or checked.stdout != (workspace / Path(manifest_name).parent / "workflow.md").read_text()
    ):
        raise ValueError("v7 Build Auto renderer snapshot failed offline revalidation")
    try:
        plan = contents["workspace/plan.md"].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Build Auto plan must be UTF-8") from exc
    status = validate_terminal(plan, reviewers_available=profile["blocking_reviewers"])
    if native["status"] != status:
        raise ValueError("Build Auto receipt status differs from the plan")
    for item in artifacts:
        if not isinstance(item, dict) or not isinstance(item.get("content"), str):
            raise ValueError("Build Auto artifact must contain UTF-8 text")
        path = sources[item["path"]]
        if not isinstance(path, str) or path not in contents or contents[path] != item["content"].encode("utf-8"):
            raise ValueError("Build Auto artifact differs from its evidence")
    return profile
