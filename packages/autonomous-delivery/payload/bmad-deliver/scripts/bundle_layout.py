"""Allowlisted BMad delivery beta archive inputs."""

SKILL = "bmad-deliver"
RELEASE_VERSION = "0.4.2"
NATIVE = f"{SKILL}/assets/native"
DELIVERY_FILES = (
    "SKILL.md",
    "references/intake-questions.md",
    "references/native-host.md",
    "references/run-record.md",
    "references/evaluate-delivery.md",
    "references/intake-routes.json",
    "references/intake-routes-v1.json",
    "references/intake-routes-v2.json",
    "scripts/bundle_layout.py",
    "scripts/check_install.py",
    "scripts/codex_worker.py",
    "scripts/deliver.py",
    "scripts/intake_router.py",
    "scripts/ingest_binding.py",
    "scripts/v7_build_contract.py",
    "scripts/v7_brief_contract.py",
    "scripts/native_host.py",
    "scripts/run_metrics.py",
    "scripts/run_telemetry.py",
    "scripts/subscription.py",
)
RUNTIME_FILES = ("config_utils.py", "memlog.py", "render_skill.py", "resolve_config.py", "resolve_customization.py")
BUILD_FILES = (
    "customize.toml",
    "plan-template.md",
    "references/claims-check.md",
    "references/deletion-check.md",
    "review-prompts/edge-case-hunter.md",
    "review-prompts/verification-gap.md",
    "step-01-clarify-and-route.md",
    "step-02-plan.md",
    "step-03-implement.md",
    "step-04-review.md",
    "workflow.md",
)
BRIEF_FILES = ("assets/brief-template.md", "customize.toml")
REVIEW_FILES = (
    "customize.toml",
    "references/editorial-common.md",
    "references/lens-adversarial.md",
    "references/lens-edge-case-hunter.md",
    "references/lens-prose.md",
    "references/lens-structure.md",
    "references/lens-verification-gap.md",
    "references/structure-models.md",
    "scripts/word_metrics.py",
)
V7_INGEST = f"{SKILL}/assets/v7-ingest"
V7_INGEST_FILES = (
    "skills/core-tools/bmad-ingest/SKILL.md",
    "skills/core-tools/bmad-ingest/bmod.toml",
    "skills/core-tools/bmad-ingest/customize.toml",
    "skills/core-tools/bmod-core-tools/ingest-templates/template-meeting.md",
    "skills/core-tools/bmad/scripts/config_utils.py",
    "skills/core-tools/bmad/scripts/resolve_config.py",
    "skills/core-tools/bmad/scripts/resolve_customization.py",
)
V7_BUILD = f"{SKILL}/assets/v7-build"
V7_BUILD_FILES = tuple(
    f"skills/method/bmad-build-auto/{name}"
    for name in ("SKILL.md", "bmod.toml", "help/unattended-builds.md", *BUILD_FILES)
) + ("skills/core-tools/bmad/scripts/config_utils.py", "skills/core-tools/bmad/scripts/render_skill.py")
V7_BUILD_DEPS = f"{SKILL}/assets/v7-build-dependencies"
V7_BUILD_WHEELS = (
    "jinja2-3.1.6-py3-none-any.whl",
    "markupsafe-3.0.3-cp311-cp311-manylinux_2_17_aarch64.whl",
)
V7_BRIEF = f"{SKILL}/assets/v7-brief"
V7_BRIEF_FILES = (
    *(
        f"skills/core-tools/bmad-facilitate/{name}"
        for name in (
            "SKILL.md",
            "assets/rubric-document-template.md",
            "assets/template-document-template.md",
            "bmod.toml",
            "customize.toml",
            "help/facilitate.md",
            "references/finalize.md",
            "references/headless.md",
            "references/rubric-general.md",
            "references/update-validate.md",
            "scripts/frontmatter.py",
            "scripts/progress.py",
        )
    ),
    *(f"skills/method/bmad-agent-analyst/{name}" for name in ("SKILL.md", "bmod.toml", "customize.toml")),
    *(
        f"skills/core-tools/bmad/scripts/{name}"
        for name in (
            "config_utils.py",
            "resolve_config.py",
            "resolve_customization.py",
            "list_templates.py",
            "frontmatter.py",
        )
    ),
    *(
        f"skills/method/bmod-method/doc-templates/{name}"
        for name in (
            "template-brief.md",
            "guidance-method.md",
            "rubric-planning.md",
        )
    ),
)
V7_BRIEF_DEPS = f"{SKILL}/assets/v7-brief-dependencies"
V7_BRIEF_WHEEL = "pyyaml-6.0.3-cp311-cp311-manylinux_2_17_aarch64.whl"


def worktree_inputs():
    files = {f"{SKILL}/{name}": name for name in ("LICENSE", "CONTRIBUTORS.md")}
    files.update({f"{SKILL}/{name}": f"skills/method/{SKILL}/{name}" for name in DELIVERY_FILES})
    files.update(
        {
            f"{SKILL}/references/{name}": f".ai-context/delivery-u7/{name}"
            for name in ("holdout-cases.json", "check_holdout_code.py")
        }
    )
    files.update({f"{NATIVE}/runtime/{name}": f"skills/core-tools/bmad/scripts/{name}" for name in RUNTIME_FILES})
    files.update({f"{V7_INGEST}/{name}": name for name in V7_INGEST_FILES})
    files[f"{V7_INGEST}/manifest.json"] = "manifest.json"
    files.update({f"{V7_BUILD}/{name}": name for name in V7_BUILD_FILES})
    files[f"{V7_BUILD}/manifest.json"] = "manifest.json"
    files.update({f"{V7_BUILD_DEPS}/{name}": name for name in V7_BUILD_WHEELS})
    files[f"{V7_BUILD_DEPS}/manifest.json"] = "manifest.json"
    files.update({f"{V7_BRIEF}/{name}": name for name in V7_BRIEF_FILES})
    files[f"{V7_BRIEF}/manifest.json"] = "manifest.json"
    files[f"{V7_BRIEF_DEPS}/{V7_BRIEF_WHEEL}"] = V7_BRIEF_WHEEL
    files[f"{V7_BRIEF_DEPS}/manifest.json"] = "manifest.json"
    for workflow, source, members in (
        ("bmad-build-auto", "skills/method", BUILD_FILES),
        ("bmad-review", "skills/core-tools", REVIEW_FILES),
    ):
        files[f"{NATIVE}/entrypoints/{workflow}.md"] = f"{source}/{workflow}/SKILL.md"
        for name in members:
            files[f"{NATIVE}/workflows/{workflow}/{name}"] = f"{source}/{workflow}/{name}"
    return files


def historical_inputs():
    files = {f"{NATIVE}/entrypoints/bmad-product-brief.md": "skills/bmad-product-brief/SKILL.md"}
    files.update(
        {f"{NATIVE}/workflows/bmad-product-brief/{name}": f"skills/bmad-product-brief/{name}" for name in BRIEF_FILES}
    )
    return files
