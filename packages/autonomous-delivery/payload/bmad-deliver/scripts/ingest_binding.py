"""Source identity for the experimental, currently disabled v7 Ingest profile."""

import hashlib
import json
import os
import re
import stat
from contextlib import ExitStack
from datetime import date
from pathlib import Path

import intake_router

PROFILE = "v7.1.0-meeting"
UPSTREAM_COMMIT = "d3861524fe06d70d3acfe28e993b6671f50ee022"
TEMPLATE = "_bmad/v7-ingest/template-meeting.md"
TEMPLATE_SHA256 = "6a5af68fe9f078d091eff23122b8f8b4a886974130dbd9fe4a62f990ec7781c0"
V7_MANIFEST_SHA256 = "a270e6a4298d5cd411b1aa065b74a5f228479302b4aa6e4a40ea03e93a11d613"


def project_config(languages):
    """Render the saved language settings into the isolated project config."""
    if not isinstance(languages, dict) or set(languages) - {"communication_language", "document_output_language"}:
        raise ValueError("invalid native language settings")
    lines = [
        "[core]",
        'project_name = "Delivery"',
        "standalone = true",
        'output_folder = "{project-root}/_bmad-output"',
    ]
    for key in ("communication_language", "document_output_language"):
        value = languages.get(key, "English")
        if not isinstance(value, str) or not value.strip() or re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value):
            raise ValueError("invalid native language setting")
        lines.append(f"{key} = {json.dumps(value, ensure_ascii=False)}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def binding_for(state, attempt):
    """Derive the binding from the saved structured intake, never from worker text."""
    if not isinstance(state, dict) or not isinstance(state.get("intake"), dict):
        raise ValueError("Ingest requires a saved structured intake")
    if type(attempt) is not int or attempt < 1:
        raise ValueError("Ingest requires a positive attempt number")
    revision = state.get("intake_revision")
    if type(revision) is not int or revision < 1:
        raise ValueError("Ingest requires a positive intake revision")
    run_id = state.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("Ingest requires a run ID")
    selected = state.get("classification")
    if not isinstance(selected, dict) or (
        selected.get("route_id"),
        selected.get("subtype"),
        selected.get("intake_revision"),
    ) != ("sources", "ingest-note", revision):
        raise ValueError("Ingest requires the current cited-note selection")
    envelope = state["intake"]
    intake_router.validate_material(envelope)
    sources = envelope.get("sources", [])
    if len(sources) != 1:
        raise ValueError("Ingest requires exactly one source")
    source = sources[0]
    excerpt = source.get("excerpt", "")
    if not source.get("readable", True) or not excerpt.strip() or "\x00" in excerpt:
        raise ValueError("Ingest requires a nonempty readable text excerpt")
    source_bytes = excerpt.encode("utf-8")
    whole_intake = intake_router.canonical_text(envelope).encode("utf-8")
    return {
        "binding_version": 1,
        "profile": PROFILE,
        "upstream_commit": UPSTREAM_COMMIT,
        "run_id": run_id,
        "attempt": attempt,
        "intake_revision": revision,
        "intake_sha256": hashlib.sha256(whole_intake).hexdigest(),
        "source_id": source["id"],
        "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "source_byte_count": len(source_bytes),
        "source_line_count": len(excerpt.splitlines()),
    }


def validate_binding(binding, state, attempt):
    expected = binding_for(state, attempt)
    if (
        not isinstance(binding, dict)
        or binding.keys() != expected.keys()
        or any(type(binding[key]) is not type(value) or binding[key] != value for key, value in expected.items())
    ):
        raise ValueError("Ingest binding does not match the saved source and run")
    validate_frozen_plan(state, expected)


def validate_frozen_plan(state, binding):
    plan = state.get("execution_plan")
    if (
        not isinstance(plan, dict)
        or plan.get("route_id") != "sources"
        or plan.get("subtype") != "ingest-note"
        or type(plan.get("intake_revision")) is not int
        or plan["intake_revision"] != binding["intake_revision"]
        or plan.get("source_snapshot_sha256") != binding["intake_sha256"]
        or plan.get("profile") != PROFILE
        or plan.get("upstream_commit") != UPSTREAM_COMMIT
        or plan.get("input_manifest_sha256") != V7_MANIFEST_SHA256
        or not state.get("native_worker")
        or not state.get("verifier")
        or plan.get("native_worker") != state["native_worker"]
        or plan.get("verifier") != state["verifier"]
    ):
        raise ValueError("Ingest binding does not match the frozen delivery plan")


def _open_dir(stack, parent, name, *, create=False):
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    stack.callback(os.close, fd)
    return fd


def _read_file(directory, name, *, limit=intake_router.MAX_INPUT_BYTES + 4096):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"Ingest input is not a singly linked regular file: {name}")
        data = handle.read(limit + 1)
        if len(data) > limit:
            raise ValueError(f"Ingest input exceeds its size limit: {name}")
        return data


def _write_new(directory, name, data):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.fsync(directory)


def _guard_customization(stack, bmad, skill, *, create, fixed=None, empty_dirs=()):
    """Mask linked-worktree personal fallbacks with pinned empty local layers."""
    custom = _open_dir(stack, bmad, "custom", create=create)
    skills = (skill,) if isinstance(skill, str) else skill
    files = {"config.user.toml": b"", "rules.user.toml": b"", **{f"{name}.user.toml": b"" for name in skills}}
    files.update(fixed or {})
    if set(os.listdir(custom)) - files.keys() - set(empty_dirs):
        raise ValueError("workspace contains unapproved customization")
    for name, expected in files.items():
        data = _read_file(custom, name)
        if data is None and create:
            _write_new(custom, name, expected)
        elif data != expected:
            raise ValueError("workspace contains unapproved customization")
    for name in empty_dirs:
        directory = _open_dir(stack, custom, name, create=create)
        if os.listdir(directory):
            raise ValueError("workspace contains unapproved customization")


def source_files(run, state, attempt, *, create=False):
    """Write or revalidate exact private source copies and the attempt manifest."""
    run = Path(run).absolute()
    if run.resolve() != run:
        raise ValueError("Ingest run path must not be redirected")
    binding = binding_for(state, attempt)
    validate_frozen_plan(state, binding)
    source = state["intake"]["sources"][0]["excerpt"].encode("utf-8")
    manifest = (json.dumps(binding, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    name = binding["source_id"] + ".txt"
    with ExitStack() as stack:
        root = os.open(run, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, root)
        attempts = _open_dir(stack, root, "attempts")
        current = _open_dir(stack, attempts, str(attempt))
        private_raw = _open_dir(stack, root, "raw", create=create)
        workspace = _open_dir(stack, current, "workspace", create=create)
        workspace_raw = _open_dir(stack, workspace, "raw", create=create)
        files = (
            (private_raw, name, source),
            (workspace_raw, name, source),
            (workspace, "source-manifest.json", manifest),
        )
        existing = []
        for directory, filename, expected in files:
            actual = _read_file(directory, filename)
            if actual is not None and actual != expected:
                raise ValueError(f"Ingest source file conflicts with the saved intake: {filename}")
            if actual is None and not create:
                raise ValueError(f"Ingest source file is missing: {filename}")
            existing.append(actual is not None)
        if create:
            for (directory, filename, expected), present in zip(files, existing, strict=True):
                if not present:
                    _write_new(directory, filename, expected)
    return binding


def stage_runtime(run, state, attempt, *, create=True):
    """Stage the pinned offline skill and isolated config into an existing attempt."""
    source_files(run, state, attempt)
    vendor = Path(__file__).resolve().parents[1] / "assets/v7-ingest"
    manifest_data = (vendor / "manifest.json").read_bytes()
    if hashlib.sha256(manifest_data).hexdigest() != V7_MANIFEST_SHA256:
        raise ValueError("Ingest input manifest does not match the pinned release")
    manifest = json.loads(manifest_data)
    if manifest.get("upstream_commit") != UPSTREAM_COMMIT:
        raise ValueError("Ingest inputs have the wrong upstream revision")
    names = {
        "skills/core-tools/bmad-ingest/SKILL.md": "_bmad/v7-ingest/bmad-ingest/SKILL.md",
        "skills/core-tools/bmad-ingest/bmod.toml": "_bmad/v7-ingest/bmad-ingest/bmod.toml",
        "skills/core-tools/bmad-ingest/customize.toml": "_bmad/v7-ingest/bmad-ingest/customize.toml",
        "skills/core-tools/bmod-core-tools/ingest-templates/template-meeting.md": TEMPLATE,
        "skills/core-tools/bmad/scripts/config_utils.py": "_bmad/scripts/config_utils.py",
        "skills/core-tools/bmad/scripts/resolve_config.py": "_bmad/scripts/resolve_config.py",
        "skills/core-tools/bmad/scripts/resolve_customization.py": "_bmad/scripts/resolve_customization.py",
    }
    if set(manifest.get("files", {})) != set(names):
        raise ValueError("Ingest input manifest has an unexpected inventory")
    files = {"_bmad/config.toml": project_config(state.get("native_languages", {}))}
    for source, target in names.items():
        path = vendor / source
        if not path.is_file() or path.resolve() != path:
            raise ValueError("Ingest input is missing or redirected")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != manifest["files"][source]:
            raise ValueError(f"Ingest input differs from its pin: {source}")
        files[target] = data
    with ExitStack() as stack:
        root = os.open(Path(run).absolute(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, root)
        attempts = _open_dir(stack, root, "attempts")
        current = _open_dir(stack, attempts, str(attempt))
        workspace = _open_dir(stack, current, "workspace")
        bmad = _open_dir(stack, workspace, "_bmad", create=create)
        _guard_customization(stack, bmad, "bmad-ingest", create=create)
        targets = []
        for name, expected in files.items():
            parts = name.split("/")
            parent = workspace
            for part in parts[:-1]:
                parent = _open_dir(stack, parent, part, create=create)
            actual = _read_file(parent, parts[-1])
            if actual is not None and actual != expected:
                raise ValueError(f"Ingest workspace contains a conflicting runtime file: {name}")
            if actual is None and not create:
                raise ValueError(f"Ingest workspace is missing a runtime file: {name}")
            targets.append((parent, parts[-1], expected, actual is not None))
        for parent, name, content, present in targets:
            if not present:
                _write_new(parent, name, content)
    return {"skill": "_bmad/v7-ingest/bmad-ingest", "template": TEMPLATE}


def validate_note(note, source, binding, unclear):
    """Validate the supported note structure; semantic review remains independent."""
    if not isinstance(note, str) or not isinstance(source, str):
        raise ValueError("Ingest note and source must be UTF-8 text")
    data = source.encode("utf-8")
    lines = source.splitlines()
    if (
        hashlib.sha256(data).hexdigest() != binding["source_sha256"]
        or len(data) != binding["source_byte_count"]
        or len(lines) != binding["source_line_count"]
    ):
        raise ValueError("Ingest note source differs from the binding")
    parts = note.split("---\n", 2)
    if len(parts) != 3 or parts[0]:
        raise ValueError("Ingest note requires frontmatter")
    metadata = {}
    for line in parts[1].splitlines():
        key, separator, value = line.partition(":")
        if not separator or not re.fullmatch(r"[a-z][a-z0-9_]*", key) or key in metadata:
            raise ValueError("Ingest note has invalid frontmatter")
        value = value.strip()
        if value.startswith('"'):
            try:
                value = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValueError("Ingest note has invalid frontmatter") from exc
        elif value.startswith("'") and value.endswith("'") and len(value) >= 2:
            value = value[1:-1].replace("''", "'")
        elif any(mark in value for mark in ("#", ": ", "'", '"')):
            raise ValueError("Ingest note has unsupported frontmatter")
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Ingest note has an empty frontmatter value")
        metadata[key] = value
    expected = {
        "template": "meeting",
        "source": f"../../raw/{binding['source_id']}.txt",
        "source_id": binding["source_id"],
        "source_sha256": binding["source_sha256"],
        "source_snapshot_sha256": binding["intake_sha256"],
    }
    if not {"title", "description", "ingested", *expected} <= metadata.keys() or any(
        metadata.get(key) != value for key, value in expected.items()
    ):
        raise ValueError("Ingest note frontmatter does not match its source")
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", metadata["ingested"]):
            raise ValueError("invalid date format")
        date.fromisoformat(metadata["ingested"])
    except ValueError as exc:
        raise ValueError("Ingest note needs an ISO ingestion date") from exc
    body = parts[2]
    if (
        re.search(r"\[[^\]\n]+\]\s*(?:\(|\[)", body)
        or re.search(r"(?m)^\s*\[[^\]\n]+\]:\s*\S", body)
        or re.search(r"(?i)\b(?:[a-z][a-z0-9+.-]*://|mailto:|data:|javascript:)", body)
        or re.search(r"</?[A-Za-z][^>\n]*>|<[^<>\s]+@[^<>\s]+>", body)
    ):
        raise ValueError("Ingest note cannot contain additional links or external destinations")
    for heading in ("Summary", "Decisions", "Action items", "Open questions", "Discussion"):
        if len(re.findall(rf"(?m)^## {re.escape(heading)}\s*$", body)) != 1:
            raise ValueError(f"Ingest note needs exactly one {heading} section")
    citation = re.compile(r"\[([A-Za-z0-9][A-Za-z0-9_-]{0,79}):L([0-9]+)-L([0-9]+)\]")
    found = list(citation.finditer(body))
    if not found or re.search(r"\[[A-Za-z0-9][A-Za-z0-9_-]{0,79}:", citation.sub("", body)):
        raise ValueError("Ingest note has missing or malformed citations")
    for match in found:
        first, last = int(match[2]), int(match[3])
        if match[1] != binding["source_id"] or not 1 <= first <= last <= len(lines):
            raise ValueError("Ingest note cites the wrong source or an invalid line range")
    for line in body.splitlines():
        quotes = re.findall(r'"([^"\n]+)"|“([^”\n]+)”', line)
        if quotes:
            spans = ["\n".join(lines[int(m[2]) - 1 : int(m[3])]) for m in citation.finditer(line)]
            if any(not any((left or right) in span for span in spans) for left, right in quotes):
                raise ValueError("Ingest quote does not match the cited source")
    if type(unclear) is not int or unclear < 0:
        raise ValueError("Ingest result needs a nonnegative unclear count")
    section = re.search(r"(?m)^## Unclear in the source\s*$", body)
    if unclear == 0 and section:
        raise ValueError("Ingest note has an unexpected uncertainty section")
    if unclear > 0:
        if not section:
            raise ValueError("Ingest note is missing its uncertainty section")
        text_after = body[section.end() :]
        next_header = re.search(r"(?m)^## ", text_after)
        contents = text_after[: next_header.start()] if next_header else text_after
        if len(re.findall(r"(?m)^\s*[-*] ", contents)) != unclear:
            raise ValueError("Ingest uncertainty count differs from the note")


def validate_receipt(run, state, attempt, result):
    """Check a bounded Ingest receipt independently of the submitting worker."""
    binding = binding_for(state, attempt)
    validate_frozen_plan(state, binding)
    source_files(run, state, attempt)
    stage_runtime(run, state, attempt, create=False)
    source_id = binding["source_id"]
    native = result.get("native") if isinstance(result, dict) else None
    if (
        not isinstance(native, dict)
        or result.get("status") != "ok"
        or native.get("workflow") != "bmad-ingest"
        or native.get("status") != "complete"
        or set(native) != {"workflow", "status", "evidence", "artifact_sources", "source_binding"}
    ):
        raise ValueError("Ingest requires its completed native receipt")
    validate_binding(native.get("source_binding"), state, attempt)
    note_name = f"workspace/_bmad-output/notes/{source_id}.md"
    names = {
        note_name,
        f"workspace/raw/{source_id}.txt",
        "workspace/source-manifest.json",
        "workspace/ingest-result.json",
        "workspace/ingest-review.json",
        f"workspace/{TEMPLATE}",
    }
    evidence = native.get("evidence")
    published = f"notes/{source_id}.md"
    if (
        not isinstance(evidence, dict)
        or set(evidence) != names
        or native.get("artifact_sources") != {published: note_name}
    ):
        raise ValueError("Ingest evidence inventory differs from the supported profile")
    contents = {}
    with ExitStack() as stack:
        root = os.open(Path(run).absolute(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, root)
        attempts = _open_dir(stack, root, "attempts")
        directory = _open_dir(stack, attempts, str(attempt))
        for name in names:
            parts = name.split("/")
            parent = directory
            for part in parts[:-1]:
                parent = _open_dir(stack, parent, part)
            data = _read_file(parent, parts[-1], limit=4 * 1024 * 1024)
            if data is None or hashlib.sha256(data).hexdigest() != evidence[name]:
                raise ValueError(f"Ingest evidence hash mismatch: {name}")
            contents[name] = data
    template = (
        Path(__file__).resolve().parents[1]
        / "assets/v7-ingest/skills/core-tools/bmod-core-tools/ingest-templates/template-meeting.md"
    )
    template_bytes = template.read_bytes()
    if (
        hashlib.sha256(template_bytes).hexdigest() != TEMPLATE_SHA256
        or contents[f"workspace/{TEMPLATE}"] != template_bytes
    ):
        raise ValueError("Ingest template differs from the pinned meeting template")
    try:
        terminal = json.loads(contents["workspace/ingest-result.json"])
        review = json.loads(contents["workspace/ingest-review.json"])
        note = contents[note_name].decode("utf-8")
        source = contents[f"workspace/raw/{source_id}.txt"].decode("utf-8")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("Ingest evidence must contain valid UTF-8 and JSON") from exc
    if (
        not isinstance(terminal, dict)
        or set(terminal) != {"note", "raw", "template", "unclear"}
        or (terminal["note"], terminal["raw"], terminal["template"])
        != (f"_bmad-output/notes/{source_id}.md", f"raw/{source_id}.txt", TEMPLATE)
    ):
        raise ValueError("Ingest terminal result does not match the supported paths")
    validate_note(note, source, binding, terminal["unclear"])
    note_hash = hashlib.sha256(contents[note_name]).hexdigest()
    expected_review = {
        "status": "pass",
        "source_sha256": binding["source_sha256"],
        "source_snapshot_sha256": binding["intake_sha256"],
        "note_sha256": note_hash,
        "template_sha256": hashlib.sha256(template_bytes).hexdigest(),
        "findings": [],
    }
    if (
        not isinstance(review, dict)
        or set(review) != {*expected_review, "writer", "reviewer"}
        or any(review.get(key) != value for key, value in expected_review.items())
        or not all(isinstance(review.get(key), str) and review[key].strip() for key in ("writer", "reviewer"))
        or review["writer"] == review["reviewer"]
    ):
        raise ValueError("Ingest review is incomplete or is not bound to the exact inputs")
    if result.get("artifacts") != [{"path": published, "content": note}]:
        raise ValueError("Ingest artifact differs from the reviewed note")
    return binding
