# Autonomous Delivery v7 candidate evidence

Base: handoff commit `65025e8412d6cdecab9284a50e8a28e17ebdb3e8`. The 0.4.2 package is a development candidate and is not installed, published, or live-qualified.

The candidate preserves the legacy Code, Product Brief, and mixed workflows and adds opt-in offline profiles for a single cited Ingest source, isolated v7 Build Auto, and v7 Product Brief. The mixed v7 Brief profile retains the legacy Code stage first. v7 workflow sources are pinned to upstream commit `d3861524fe06d70d3acfe28e993b6671f50ee022`; manifests record the individual file hashes. The builder checks those pins and produces both standalone and portable archives from the package source.

Offline tests exercise the preserved v0.4.1 synthetic Ingest gate, the same run's revision and original checks, A/B/C authority, source and verifier gates, exact source copies, citation and quote checks, independent-verifier receipts, publication refusal on changed evidence, and late-receipt recovery. Archived v0.4.0 classifier receipts are replayed for Code, Brief, and mixed delivery; v0.4.1 rejects the new attempt protocols without changing saved files. The archived v0.4.1 standalone digest and its own checker were used in a separate synthetic rollback rehearsal.

The v7 Code tests run the actual version-2 renderer through `uv run --no-cache` with indexes disabled and a pinned local wheelhouse. They check isolated Git discovery, blocking-reviewer preflight, matching plan and terminal status, rejection of checkpoint and blocked results, renderer snapshot revalidation, typed verification, duplicate submission, and receipt recovery. The v7 Brief tests run the actual template merger and progress helper offline, verify the pinned local template, regenerate the merged template before adoption, preserve the approved source and typed checks, reject partial or wrong-template results, and resume mixed work without rebuilding its saved Code receipt.

The final boundary checks also bind each experimental job to the saved attempt using its SHA-256, reject changed job authority or checks before submission and adoption, reject additional Ingest links and ambiguous frontmatter, and retain the approved communication and document output languages in each isolated profile. An Ingest note larger than the intake limit was accepted within the separate receipt limit.

The offline Code and Brief profiles currently support CPython 3.11 on Linux aarch64 with glibc 2.17 or later and require `uv`. Their wheels were deterministically reconstructed from locally cached installed distributions after verifying each listed `RECORD` file hash. The original wheel archives were unavailable, so the reconstructed wheel hashes do not equal the separately recorded lockfile hashes. This is provenance for these exact candidate inputs, not a claim that the repacked archives are the original registry artifacts. Wheel licenses remain inside the wheels.

The tests use synthetic workers and fixtures. They do not establish actual model output quality, the existence or quality of an independent host reviewer, a provider's included allowance, an owner's usefulness verdict, or safety of real-source retention. Actual launcher discovery in the owner's plugin registry is not demonstrated by archive extraction. The original installed release and worker paths must remain available. Live-provider use, actual-source retention, installed-registry changes, publication, and Git commit/push remain outside the approved offline execution boundary.

## Offline verification results

The implementation followed the approved handoff plan on the base commit above:

| Plan step | Evidence |
| --- | --- |
| 0 — Replay the base | Both v0.4.1 archive digests and the archive's 50-file checker passed; the saved synthetic Ingest selection remained gated before opt-in. |
| 1–2 — Independent package and legacy behavior | `packages/autonomous-delivery/build.py` builds isolated layouts from pinned inputs; extracted-runtime legacy replay and the archived checker exercise the preserved controller contract. |
| 3 — Ingest | The package tests resume the original saved gate with the original revision and checks, source binding, review, and separate verifier. |
| 4 — v7 Code | The package tests invoke the bundled version-2 renderer offline and exercise terminal, isolation, review, verification, and resume gates. |
| 5 — v7 Brief and mixed | The package tests invoke the pinned template merger and exercise source and review validation, final-document gates, and mixed-run recovery. |
| 6 — Package and documentation | The checks, archive digests, rollback rehearsal, and live-qualification limits are recorded below. |

The final candidate regression command was `UV_OFFLINE=1 uv run --frozen python -B -m pytest -q packages/autonomous-delivery/tests -n 3`. The milestone checks also ran `python3 -B docs/_checks/check_references.py`, `node docs-site/scripts/validate-doc-links.js`, `uv run --frozen python -B tools/validate_skills.py --strict`, `uv run --frozen python -B tools/validate_file_refs.py --strict`, and `git diff --check`. The archived-runtime replay uses the package's `candidate_runtime_plugin` with `BMAD_DELIVERY_CANDIDATE_SCRIPTS` set to the extracted candidate scripts; the profile replays use the same variable with the three `test_*_end_to_end.py` files.

- Full frozen repository suite in the handoff worktree, with `UV_OFFLINE=1`, `UV_NO_INDEX=1`, and `UV_FIND_LINKS` set to the candidate's local renderer wheelhouse: **1,412 passed, 1 skipped, 198 subtests passed**. The skipped optional `tiktoken` test was run separately in the earlier milestone and **passed**, using a locally cached tokenizer and a cached encoding checked against its packaged SHA-256 while network connections were disabled. An earlier full rerun without the local wheelhouse failed seven renderer-dispatch subtests because offline dependency resolution could not find Jinja2; those cases and the full suite passed after providing the wheelhouse.
- Candidate package and offline-profile suite on the handoff branch: **126 passed**. The archived v0.4.0 Code, Brief, and mixed classifier-receipt cases, both with and without a budget-only increase, passed **6** additional cases against the extracted standalone candidate.
- Legacy controller replay against the final extracted standalone candidate: **144 passed**. The preserved v0.3.0 Code, Brief, and mixed cases, v0.4.0 raw receipts, v0.4.1 rollback, and newer-reader rejection are included.
- End-to-end profile replay against each extracted archive: **25 passed** for standalone and **25 passed** for portable. The first concurrent replays each hit a 10-second test wait while their worker was still running. After increasing the test wait to 30 seconds, both replays passed; the earlier failure is not counted as a pass.
- Both v0.4.1 published archive checksums passed. The archived standalone checker verified 50 files, and its runtime resumed a representative synthetic saved run after the candidate inspected it without changing its state.
- A read-only query of the local `bmad-delivery-local` registry still showed Autonomous Delivery Beta **0.4.1 enabled**. The candidate has not been installed, and a fresh-session launcher discovery of the candidate was not tested.
- Documentation freshness passed for **53 documents**; the docs-site link check passed for **50 Markdown files**. Strict validators passed for **33 skills** and **498 file references across 293 source files**. Candidate lint, formatting, and `git diff --check` passed.

The package was copied by itself to a temporary directory. Each layout was built twice, then rebuilt a third time using its extracted `SOURCE.json`; the three archives for each layout were byte-identical. Each extracted package's own checker verified **108 installed files** and its controller reported `0.4.2`:

| Layout | SHA-256 |
| --- | --- |
| Standalone | `0ad45f2217c8104199ced72889a918dd0913033cbb2958ee4f0f324bbaab5674` |
| Portable plugin | `c9eabcf4e3f86cee855d5f29b4a6c7561ab3f77d5eaaee5f8210a4d19fcd5374` |

The final offline candidate archives are under `/tmp/bmad-v7-final-gnwb8b2c/`. These temporary files are not published release artifacts.

## Existing saved worker path

A read-only audit of nine existing Delivery states found one missing absolute worker component among 35 checked: the native host for a **completed** v0.2.0 run at `/config/workspace/BMAD-METHOD/_bmad-output/delivery-u7-memory-palace-INuxbC/run`. Its recorded cache path is `/config/.codex/plugins/cache/created-by-me-remote/autonomous-delivery-beta/0.2.0/skills/bmad-deliver/scripts/native_host.py`. The archive's separately published v0.2.0 checksum passed; its own checker verified 42 files, and its controller read the completed state successfully without writing to that run. A temporary extraction is at `/tmp/bmad-v020-recovery-ffssfohp/`. The missing original path predates this candidate and was not recreated in the plugin cache, so not every historical absolute worker path currently resolves. The v0.4.1 rollback test and the other inspected paths passed; restoration of this older cache path remains a separate installation decision.
