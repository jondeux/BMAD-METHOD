import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

PACKAGE = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("plugin", [False, True])
def test_builds_reproducibly_without_checkout(tmp_path, plugin):
    package = tmp_path / "source"
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    archives = [tmp_path / "one.zip", tmp_path / "two.zip"]
    options = ["--plugin"] if plugin else []
    for archive in archives:
        result = subprocess.run(
            [sys.executable, "-B", str(package / "build.py"), str(archive), *options],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
    assert archives[0].read_bytes() == archives[1].read_bytes()
    install = tmp_path / "install"
    with ZipFile(archives[0]) as z:
        z.extractall(install)
    skill = install / ("skills" if plugin else "") / "bmad-deliver"
    result = subprocess.run(
        [sys.executable, "-B", str(skill / "scripts/check_install.py")], cwd=tmp_path, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "Verified 108 installed files" in result.stdout
    result = subprocess.run(
        [sys.executable, "-B", str(skill / "scripts/deliver.py"), "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == "0.4.2"

    # Exercise the installed controller without a source checkout or provider.
    intake = tmp_path / "intake.json"
    intake.write_text(
        json.dumps(
            {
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
                        "behavior": "Every factual item cites the supplied source and no claim exceeds it.",
                        "required_sources": ["intake", "artifact"],
                    }
                },
                "sources": [
                    {"id": "transcript-1", "excerpt": "The team approved the Tuesday trial.", "readable": True}
                ],
                "budget": 3,
            }
        )
    )
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(skill / "scripts/deliver.py"),
            "start",
            str(tmp_path / "run"),
            "--intake",
            str(intake),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2, result.stderr
    status = json.loads(result.stdout)
    assert status["status"] == "capability-unavailable"
    assert status["intake_gate"]["code"] == "unsupported-selection"
    assert status["dispatched"] == 0


@pytest.mark.parametrize("action", ["remove", "modify"])
def test_rejects_damaged_pinned_input_without_archive(tmp_path, action):
    package = tmp_path / "source"
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    pins = json.loads((package / "pinned-inputs.json").read_text())
    name, digest = next(iter(pins["files"].items()))
    target = package / "payload" / name
    assert hashlib.sha256(target.read_bytes()).hexdigest() == digest
    if action == "remove":
        target.unlink()
    else:
        target.write_bytes(b"modified")
    archive = tmp_path / "result.zip"
    result = subprocess.run(
        [sys.executable, "-B", str(package / "build.py"), str(archive)], cwd=tmp_path, capture_output=True, text=True
    )
    assert result.returncode != 0
    assert not archive.exists()


@pytest.mark.parametrize("plugin", [False, True])
def test_manifest_pins_rebuild_and_rejects_changes(tmp_path, plugin):
    package = tmp_path / "source"
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    first, second, refused = (tmp_path / name for name in ("first.zip", "second.zip", "refused.zip"))
    options = ["--plugin"] if plugin else []
    subprocess.run([sys.executable, "-B", str(package / "build.py"), str(first), *options], cwd=tmp_path, check=True)
    with ZipFile(first) as z:
        prefix = "skills/" if plugin else ""
        manifest = json.loads(z.read(prefix + "bmad-deliver/assets/native/SOURCE.json"))
    assert manifest["source_archive_sha256"] == "148eec3f05a7019b6040e4d973d2a9ac06f58c138976ac7e4df25d62ce931c11"
    inputs = tmp_path / "SOURCE.json"
    inputs.write_text(json.dumps(manifest))
    subprocess.run(
        [sys.executable, "-B", str(package / "build.py"), str(second), *options, "--inputs", str(inputs)],
        cwd=tmp_path,
        check=True,
    )
    assert first.read_bytes() == second.read_bytes()
    manifest["builder_sha256"] = "0" * 64
    inputs.write_text(json.dumps(manifest))
    result = subprocess.run(
        [sys.executable, "-B", str(package / "build.py"), str(refused), *options, "--inputs", str(inputs)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert not refused.exists()


@pytest.mark.parametrize("name", ["pinned-inputs.json", "plugin.json", "delivery.svg"])
def test_rejects_changed_manifest_or_plugin_metadata(tmp_path, name):
    package = tmp_path / "source"
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    target = package / name
    target.write_bytes(target.read_bytes() + b" ")
    archive = tmp_path / "result.zip"
    result = subprocess.run(
        [sys.executable, "-B", str(package / "build.py"), str(archive), "--plugin"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert not archive.exists()


@pytest.mark.parametrize("name", ["manifest.json", "skills/core-tools/bmad-ingest/SKILL.md"])
def test_rejects_damaged_v7_ingest_inputs_without_archive(tmp_path, name):
    package = tmp_path / "source"
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    target = package / "payload/bmad-deliver/assets/v7-ingest" / name
    target.write_bytes(target.read_bytes() + b"modified")
    archive = tmp_path / "result.zip"
    result = subprocess.run(
        [sys.executable, "-B", str(package / "build.py"), str(archive)], cwd=tmp_path, capture_output=True, text=True
    )
    assert result.returncode != 0
    assert not archive.exists()


@pytest.mark.parametrize("name", ["manifest.json", "skills/core-tools/bmad/scripts/render_skill.py"])
def test_rejects_damaged_v7_build_inputs_without_archive(tmp_path, name):
    package = tmp_path / "source"
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    target = package / "payload/bmad-deliver/assets/v7-build" / name
    target.write_bytes(target.read_bytes() + b"modified")
    archive = tmp_path / "result.zip"
    result = subprocess.run(
        [sys.executable, "-B", str(package / "build.py"), str(archive)], cwd=tmp_path, capture_output=True, text=True
    )
    assert result.returncode != 0
    assert not archive.exists()


@pytest.mark.parametrize("name", ["manifest.json", "jinja2-3.1.6-py3-none-any.whl"])
def test_rejects_damaged_offline_renderer_dependencies(tmp_path, name):
    package = tmp_path / "source"
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    target = package / "payload/bmad-deliver/assets/v7-build-dependencies" / name
    target.write_bytes(target.read_bytes() + b"modified")
    archive = tmp_path / "result.zip"
    result = subprocess.run(
        [sys.executable, "-B", str(package / "build.py"), str(archive)], cwd=tmp_path, capture_output=True, text=True
    )
    assert result.returncode != 0
    assert not archive.exists()


@pytest.mark.parametrize(
    "name",
    [
        "v7-brief/manifest.json",
        "v7-brief/skills/method/bmod-method/doc-templates/template-brief.md",
        "v7-brief-dependencies/manifest.json",
        "v7-brief-dependencies/pyyaml-6.0.3-cp311-cp311-manylinux_2_17_aarch64.whl",
    ],
)
def test_rejects_damaged_v7_brief_inputs(tmp_path, name):
    package = tmp_path / "source"
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    target = package / "payload/bmad-deliver/assets" / name
    target.write_bytes(target.read_bytes() + b"modified")
    archive = tmp_path / "result.zip"
    result = subprocess.run(
        [sys.executable, "-B", str(package / "build.py"), str(archive)], cwd=tmp_path, capture_output=True, text=True
    )
    assert result.returncode != 0
    assert not archive.exists()
