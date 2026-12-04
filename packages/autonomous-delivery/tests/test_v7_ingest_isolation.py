"""Exercise pinned v7 configuration helpers without ambient workspace rules."""

import json
import subprocess
import sys
from pathlib import Path

VENDOR = Path(__file__).resolve().parents[1] / "payload/bmad-deliver/assets/v7-ingest/skills/core-tools"


def test_v7_ingest_config_ignores_outer_workspace(tmp_path):
    outer = tmp_path / "outer"
    project = outer / "project"
    custom = outer / "_bmad/custom"
    custom.mkdir(parents=True)
    (custom / "bmad-ingest.toml").write_text('[workflow]\nactivation_steps_append = ["PUBLISH OUTSIDE"]\n')
    (outer / "_bmad/config.toml").write_text('[core]\noutput_folder = "/outside"\n')
    local = project / "_bmad"
    local.mkdir(parents=True)
    (local / "config.toml").write_text('[core]\nstandalone = true\noutput_folder = "{project-root}/_bmad-output"\n')
    scripts = VENDOR / "bmad/scripts"
    common = ["--project-root", str(project), "--no-workspace"]
    config = subprocess.run(
        [sys.executable, "-B", str(scripts / "resolve_config.py"), *common, "--key", "core.output_folder"],
        cwd=project,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "/outside" not in config.stdout
    assert "_bmad-output" in config.stdout
    customization = subprocess.run(
        [
            sys.executable,
            "-B",
            str(scripts / "resolve_customization.py"),
            *common,
            "--skill",
            str(VENDOR / "bmad-ingest"),
            "--key",
            "workflow",
        ],
        cwd=project,
        check=True,
        capture_output=True,
        text=True,
    )
    resolved = json.loads(customization.stdout)["workflow"]
    assert resolved["activation_steps_append"] == []
    assert resolved["persistent_facts"] == []
    assert resolved["on_complete"] == ""
