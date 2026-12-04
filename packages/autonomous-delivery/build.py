#!/usr/bin/env python3
"""Build standalone and portable Delivery archives from local, pinned inputs."""

import argparse
import hashlib
import importlib.util
import json
import os
import tempfile
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
SKILL = ROOT / "payload" / "bmad-deliver"
SOURCE = "bmad-deliver/assets/native/SOURCE.json"


def read_regular(path):
    if not path.is_file() or path.resolve() != path:
        raise ValueError(f"Missing or redirected input: {path}")
    return path.read_bytes()


def build_payload(plugin=False):
    spec = importlib.util.spec_from_file_location("delivery_layout", SKILL / "scripts/bundle_layout.py")
    layout = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(layout)
    paths = {**layout.worktree_inputs(), **layout.historical_inputs()}
    files = {"INSTALL.md": read_regular(ROOT / "INSTALL.md")}
    files.update({name: read_regular(ROOT / "payload" / name) for name in paths})
    pin_data = read_regular(ROOT / "pinned-inputs.json")
    if hashlib.sha256(pin_data).hexdigest() != "5ac04a22b186419ecf732e522841620f17d0ac17413f7e32ed83f7f3ca8a8312":
        raise ValueError("Pinned input manifest differs from the verified baseline")
    pins = json.loads(pin_data)
    native_inputs = {name for name in paths if name.startswith("bmad-deliver/assets/native/")}
    if set(pins["files"]) != native_inputs:
        raise ValueError("Pinned native input inventory differs from package inventory")
    actual_pins = {name: hashlib.sha256(files[name]).hexdigest() for name in pins["files"]}
    if actual_pins != pins["files"]:
        raise ValueError("Pinned native workflow input is missing or modified")
    v7_manifest_data = files[f"{layout.V7_INGEST}/manifest.json"]
    if (
        hashlib.sha256(v7_manifest_data).hexdigest()
        != "a270e6a4298d5cd411b1aa065b74a5f228479302b4aa6e4a40ea03e93a11d613"
    ):
        raise ValueError("Pinned v7 Ingest manifest differs from the approved inputs")
    v7_manifest = json.loads(v7_manifest_data)
    if v7_manifest.get("upstream_commit") != "d3861524fe06d70d3acfe28e993b6671f50ee022" or set(
        v7_manifest.get("files", {})
    ) != set(layout.V7_INGEST_FILES):
        raise ValueError("Pinned v7 Ingest input inventory differs from package inventory")
    for name, expected in v7_manifest["files"].items():
        if hashlib.sha256(files[f"{layout.V7_INGEST}/{name}"]).hexdigest() != expected:
            raise ValueError(f"Pinned v7 Ingest input is modified: {name}")
    build_manifest_data = files[f"{layout.V7_BUILD}/manifest.json"]
    if (
        hashlib.sha256(build_manifest_data).hexdigest()
        != "17683238f88d65a4a24d00f7b1cd900e96c508a754a44ac0adf1e14e977e412f"
    ):
        raise ValueError("Pinned v7 Build Auto manifest differs from the approved inputs")
    build_manifest = json.loads(build_manifest_data)
    if (
        build_manifest.get("upstream_commit") != "d3861524fe06d70d3acfe28e993b6671f50ee022"
        or set(build_manifest.get("files", {})) != set(layout.V7_BUILD_FILES)
        or build_manifest.get("runtime_dependencies") != {"jinja2": "3.1.6"}
    ):
        raise ValueError("Pinned v7 Build Auto inventory or dependencies differ from package inventory")
    for name, expected in build_manifest["files"].items():
        if hashlib.sha256(files[f"{layout.V7_BUILD}/{name}"]).hexdigest() != expected:
            raise ValueError(f"Pinned v7 Build Auto input is modified: {name}")
    deps_data = files[f"{layout.V7_BUILD_DEPS}/manifest.json"]
    if hashlib.sha256(deps_data).hexdigest() != "93e8865c2e1ba6e5b2aa1b92380714f4b1996500e0bec08ac3b51679c76a75c5":
        raise ValueError("Pinned offline renderer dependency manifest differs from the approved inputs")
    deps = json.loads(deps_data)
    if set(deps.get("files", {})) != set(layout.V7_BUILD_WHEELS):
        raise ValueError("Pinned offline renderer dependency inventory differs from the package")
    for name, expected in deps["files"].items():
        if hashlib.sha256(files[f"{layout.V7_BUILD_DEPS}/{name}"]).hexdigest() != expected:
            raise ValueError(f"Pinned offline renderer dependency is modified: {name}")
    brief_data = files[f"{layout.V7_BRIEF}/manifest.json"]
    if hashlib.sha256(brief_data).hexdigest() != "3bb43ee78d0d5639d5356d42eaf59608dd7d15ddaec0027edfa61e6a8362efbd":
        raise ValueError("Pinned v7 Brief manifest differs from the approved inputs")
    brief = json.loads(brief_data)
    if (
        brief.get("upstream_commit") != "d3861524fe06d70d3acfe28e993b6671f50ee022"
        or set(brief.get("files", {})) != set(layout.V7_BRIEF_FILES)
        or brief.get("runtime_dependencies") != {"pyyaml": "6.0.3"}
    ):
        raise ValueError("Pinned v7 Brief inventory or dependencies differ from the package")
    for name, expected in brief["files"].items():
        if hashlib.sha256(files[f"{layout.V7_BRIEF}/{name}"]).hexdigest() != expected:
            raise ValueError(f"Pinned v7 Brief input is modified: {name}")
    brief_deps_data = files[f"{layout.V7_BRIEF_DEPS}/manifest.json"]
    if (
        hashlib.sha256(brief_deps_data).hexdigest()
        != "36e5797b21457155c5c90d3ebb82b2df9645f0ec03edba3d25a2611c2097dd00"
    ):
        raise ValueError("Pinned offline Brief dependency manifest differs from the approved inputs")
    brief_deps = json.loads(brief_deps_data)
    if set(brief_deps.get("files", {})) != {layout.V7_BRIEF_WHEEL}:
        raise ValueError("Pinned offline Brief dependency inventory differs from the package")
    if (
        hashlib.sha256(files[f"{layout.V7_BRIEF_DEPS}/{layout.V7_BRIEF_WHEEL}"]).hexdigest()
        != brief_deps["files"][layout.V7_BRIEF_WHEEL]
    ):
        raise ValueError("Pinned offline Brief dependency is modified")
    files[SOURCE] = (
        json.dumps(
            {
                "manifest_version": 1,
                "release_version": layout.RELEASE_VERSION,
                "archive_format": "zip-stored-v1",
                "product_brief_revision": pins["brief_revision"],
                "source_archive_sha256": pins["source_archive_sha256"],
                "original_worktree_sources": pins["original_worktree_sources"],
                "original_historical_sources": pins["original_historical_sources"],
                "pinned_inputs_sha256": hashlib.sha256(pin_data).hexdigest(),
                "builder_sha256": hashlib.sha256(read_regular(ROOT / "build.py")).hexdigest(),
                "worktree_sources": {name: f"payload/{name}" for name in sorted(layout.worktree_inputs())},
                "historical_sources": {name: f"payload/{name}" for name in sorted(layout.historical_inputs())},
                "files": {name: hashlib.sha256(content).hexdigest() for name, content in sorted(files.items())},
            },
            indent=2,
        )
        + "\n"
    ).encode()
    if plugin:
        metadata = read_regular(ROOT / "plugin.json")
        icon = read_regular(ROOT / "delivery.svg")
        if (
            hashlib.sha256(metadata).hexdigest() != pins["plugin_metadata_sha256"]
            or hashlib.sha256(icon).hexdigest() != pins["plugin_icon_sha256"]
        ):
            raise ValueError("Pinned plugin metadata or icon differs from the verified baseline")
        manifest = json.loads(metadata)
        manifest["version"] = layout.RELEASE_VERSION
        return {
            "plugin.json": (json.dumps(manifest, indent=2) + "\n").encode(),
            "assets/delivery.svg": icon,
            **{f"skills/{name}": value for name, value in files.items() if name.startswith("bmad-deliver/")},
        }
    files["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(value).hexdigest()}  {name}\n" for name, value in sorted(files.items())
    ).encode()
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--plugin", action="store_true")
    parser.add_argument("--inputs", type=Path)
    args = parser.parse_args()
    temporary = None
    try:
        files = build_payload(args.plugin)
        manifest = files[("skills/" if args.plugin else "") + SOURCE]
        if args.inputs and json.loads(args.inputs.read_bytes()) != json.loads(manifest):
            raise ValueError("Build inputs differ from the supplied SOURCE.json")
        with tempfile.NamedTemporaryFile(dir=args.archive.parent, prefix=f".{args.archive.name}-", delete=False) as out:
            temporary = Path(out.name)
            with ZipFile(out, "w", compression=ZIP_STORED) as z:
                for name, data in sorted(files.items()):
                    info = ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
                    info.create_system = 3
                    info.external_attr = 0o100644 << 16
                    z.writestr(info, data)
            out.flush()
            os.fsync(out.fileno())
        os.link(temporary, args.archive)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        parser.exit(1, f"Delivery package: {exc}\n")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(f"{args.archive}: {len(files)} members")


if __name__ == "__main__":
    main()
