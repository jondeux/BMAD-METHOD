# Run a delivery

## Beta capabilities

Use Python 3.11 or later on a POSIX host. For native delivery, use `uv` for workflow dependencies and an authorized workspace agent that can serve native jobs, run workflow tools, and launch workflow review subagents. The prepared native workspace uses the request's language settings and defaults each to English. A trusted executable integration can serve native jobs with `--native-worker`.

| Request kind | Native workflow |
| --- | --- |
| `code` | Build Auto |
| `non-code` | Product Brief |
| `mixed` | Build Auto, then Product Brief |

Native delivery covers these workflows. Review supports their internal steps. For a request requiring another native workflow, agree on a supported route or arrange the additional workflow separately before dispatch.

The independently packaged 0.4.2 development candidate also has three explicitly opted-in **offline** profiles: `--experimental-ingest` for one readable `sources/ingest-note` excerpt, `--experimental-v7-code --blocking-reviewers` for an isolated typed structured Code request, and `--experimental-v7-brief --blocking-reviewers` for an explicitly named Product Brief or Code plus Product Brief. The latter two require separate trusted native and verification workers, `uv`, and CPython 3.11 on Linux aarch64 with glibc 2.17 or later. They use pinned, locally supplied dependencies and do not use network indexes. These profiles have synthetic test evidence, not a live-provider or owner-usefulness qualification. See the [native host contract](native-host.md) for exact inputs, review, and evidence requirements.

The controller publishes run-local UTF-8 text files under `artifacts/`. Each complete serialized JSON receipt can be at most 4 MiB, including all artifact contents, paths, and metadata in that receipt. The native helper checks the exact encoded size before submission. Reduce the text or omit optional outputs when the helper reports an oversized receipt. The `--codex` adapter reads up to 8 MiB per job. When it verifies a mixed run, the job includes both builds' artifacts, the original request, and job metadata. Size the combined output for that limit. Binary deliverables, deployment, and integration into an existing worktree require a separate workflow.

## Pin the runtime for saved runs

Verify each portable or standalone ZIP against its separately published SHA-256 digest before extracting it into its own directory. The extracted standalone archive also includes `SHA256SUMS` for checking its contents. The portable plugin places the skill under `skills/bmad-deliver/`. Run `scripts/check_install.py` from the extracted skill for the release you are verifying.

Starting with v0.4.0, `deliver.py --version` reports the controller release and `assets/native/SOURCE.json` records `release_version` and the pinned inputs. For v0.3.0, identify the release by the root `plugin.json` in the verified portable archive.

Install each release in a separate project or worktree and keep its installed path available. Saved worker paths are absolute. v0.4.0 can resume v0.3.0 structured runs while preserving their existing protocols. Use v0.4.0 for raw-intake states. v0.3.0 refuses their newer attempt protocol. To roll back new starts, reopen the project with the verified v0.3.0 installation. Keep v0.4.0 available at its existing path for its saved runs.

## Start, inspect, and resume

Use a new run directory whose parent already exists. For a native run, start the controller in the background so the workspace agent can [serve its jobs](native-host.md). The commands below assume the project has an installed skill and a `request.json` file. In a source checkout, set `delivery` to `packages/autonomous-delivery/payload/bmad-deliver/scripts/deliver.py`.

```bash
delivery="$PWD/.agents/skills/bmad-deliver/scripts/deliver.py"
mkdir -p _bmad-output
python3 "$delivery" start _bmad-output/check-in-run --request request.json --codex --native-host &
```

Use `status` while the controller is active or after it stops. It reads one saved snapshot and reports the pending attempt, its job path, the assigned native workflow when present, and the next action. A pending attempt can represent a stopped controller. To continue a native run when its gate permits, resume the same run from the workspace agent and serve its pending jobs.

```bash
python3 "$delivery" status _bmad-output/check-in-run
python3 "$delivery" resume _bmad-output/check-in-run &
```

Choose `--codex` or `--worker /path/to/trusted-executable` to supply a worker, including when using native builds. `--codex` requires the `codex` executable on `PATH` and a configured provider. It opens a fresh read-only session for each stage it handles. Use source material authorized for that provider. Add `--model` or `--effort` when supported by the provider.

The controller dispatches verification after the native builds. Use `--verify-worker /path/to/trusted-checker` for typed executable checks. The trusted local checker receives the job and receipt paths, exercises the artifact snapshot with the required runtime, and consumes one dispatch.

### Subscription-backed intake

Use the signed-in subscription session you already use for workspace delivery. `--codex` is the supported subscription intake launcher. The Codex classifier has signed-in routing smoke evidence. `--intake-host claude` is a Claude Code workspace preview with deterministic evidence only. Both enter the saved `route` phase with the same intake envelope. Each model classifier decision consumes one controller dispatch. [Release evidence](evaluate-delivery.md#v040-release-evidence) · [Codex authentication](https://learn.chatgpt.com/docs/auth) · [Claude Code authentication](https://code.claude.com/docs/en/authentication)

Before using `--confirm-plan-only`, verify available included allowance on the selected account. For Codex, confirm that the account has no purchased-credit balance and that automatic reload is off. For Claude, turn off usage credits. For a workspace-hosted phase, check the actual serving session and the settings its review agents use. The controller checks Codex account and quota data before model-backed dispatch. Claude workspace intake checks local first-party subscription sign-in and relies on the serving workspace’s current allowance check. [Codex credits](https://help.openai.com/en/articles/12642688-using-credits-for-flexible-usage-in-chatgpt-personal-plans) · [Claude usage credits](https://support.claude.com/en/articles/12429409-manage-usage-credits-for-paid-claude-plans)

Select one launch command. In a source checkout, set `delivery` to `packages/autonomous-delivery/payload/bmad-deliver/scripts/deliver.py`.

```bash
python3 "$delivery" start "$RUN" --intake intake.json --codex --native-host \
  --verify-worker /path/to/local-checker --confirm-plan-only &

python3 "$delivery" start "$RUN" --intake intake.json --intake-host claude --native-host \
  --verify-worker /path/to/local-checker --confirm-plan-only &
```

Run the command that matches your host, then use `status` to find its pending job or gate. With Codex, `--model` and `--effort` use the CLI's supported options. In a Claude workspace, choose the model and effort in the serving session. Follow the [workspace host instructions](native-host.md) to serve Claude classification and native build jobs. An independent checker keeps verification local. Codex can also verify source-inspection and judgment checks through the guarded subscription adapter.

At `subscription-paused`, read the fixed reason in status and resume the saved run when the subscription is available. Use `resume "$RUN" --confirm-plan-only` after verifying the account settings. A preflight pause consumes zero dispatches. A provider allowance refusal after a dispatch remains counted and requires fresh confirmation before another model-backed dispatch. A detectable subscription account change also requires fresh confirmation. Keep controller call limits and subscription allowance separate.

Before the request freezes, a manual intake update with `route_id` and `subtype` can skip classification. For a fully local continuation use trusted native and verification workers. At a managed subscription pause, `resume --native-worker PATH` can replace an unavailable workspace build host, or `resume --verify-worker PATH` can supply a local verifier when one is missing. The controller retains the approved request and completed artifacts.

### Offline raw intake

The source controller can open a saved run before the structured delivery request is complete. Use `--intake FILE` for this path, or `--request FILE` for the existing structured path. For offline verification of the intake contract, provide a trusted local classifier and a trusted native worker. A manual route can start with a trusted native worker and verifier, with no classifier.

```bash
delivery="$PWD/packages/autonomous-delivery/payload/bmad-deliver/scripts/deliver.py"
python3 "$delivery" start "$RUN" --intake intake.json \
  --worker /path/to/local-classifier --native-worker /path/to/local-native-worker \
  --verify-worker /path/to/local-checker
python3 "$delivery" status "$RUN"
python3 "$delivery" resume "$RUN" --intake-update owner-update.json
python3 "$delivery" resume "$RUN" --approve "$PROPOSAL_ID"
```

An intake file can contain plain UTF-8 text or a JSON envelope of up to 512 KiB. Supply the owner-agreed limits, output, typed checks, and budget when they are known. This example takes the owner-selected Product Brief route.

```json
{
  "text": "Write a Product Brief for a library booking trial. The simulation excluded false releases.",
  "route_id": "thinking",
  "subtype": "product-brief",
  "authority": {
    "mode": "C",
    "outcome": "Decide whether to trial a library booking policy",
    "deliverable": "Library booking Product Brief",
    "limits": ["Preserve the simulation's limitation"]
  },
  "checks": {
    "limitation": {
      "kind": "source-inspection",
      "behavior": "State that the simulation excluded false releases"
    }
  },
  "budget": 2
}
```

The classifier spends one dispatch in `route`. An explicit owner route and subtype can skip that dispatch. The controller maps the accepted classification to a [catalog entry](intake-routes.json), checks that its native workflows are available, and applies the owner's authority before saving the canonical request and its typed acceptance checks. Build and verification then continue in the same run.

The executable catalog entries cover run-local code, Product Briefs, and approved code with a Product Brief. Other entries remain available for classification and appear as `capability-unavailable` when their handler is missing.

Supply the intended output class in `kind` when it is known. The owner can explicitly choose the route and subtype or approve the proposed plan when the classifier supplies a choice that the existing owner fields do not authorize. The name `Product Brief` identifies the standalone brief. A mixed contract can name its deliverable as the code output followed by `and Product Brief`.

Use the saved status to see the current revision, decision, and proposal. Supply a positive call budget and a timeout of 1 to 86,400 seconds. The timeout defaults to 600 seconds.

For missing structured fields or an explicit route correction, supply an owner update file before canonical freeze. If status asks only for a subtype, the owner update can supply just `subtype` for the selected route. Use `--approve` with the current proposal ID if the gate requests approval. An update invalidates the prior proposal.

Use `--budget` when an existing run needs a higher dispatch cap. An explicit `allowance` of `unknown` or `exhausted` pauses routing until the owner confirms `available` in an update. The numerical dispatch cap applies independently of provider allowance.

If a pending intake stops because a native worker or verifier is missing, attach it with `resume --native-worker PATH`, `resume --native-host`, or `resume --verify-worker PATH`, as applicable. The controller takes executable paths from the command line.

An owner-supplied source entry uses an opaque `id` and an authorized `excerpt`. Set `readable: false` if the material still needs preparation. Use an update file to replace the source list with the prepared excerpts. The router consumes supplied text and source excerpts. Preparing or retaining original documents or recordings requires a separate capability.

A classifier receives the job and receipt paths in the same way as other trusted workers. Its `phase: route` job carries `intake_version: 1`, the saved material, owner answers, and the catalog choices under `routes`. For a decision, return `status: ok`, copy `run_id`, `attempt`, and `intake_revision` from the job, and supply a catalog `route_id` and an optional `subtype` from that route. To defer and ask the owner for clarification, set `route_id` to `null` and omit `subtype`. The controller validates the receipt and derives any workflow steps from the catalog.

Legacy raw states use `attempt_version: 2`. The experimental Ingest, v7 Code, and v7 Brief profiles use versions 3, 4, and 5 respectively. Older controllers reject these newer states; retain the matching candidate runtime and its saved worker paths for every run that uses them. Legacy structured runs keep their existing state and worker protocols. Share only the exported telemetry with support agents. Keep the private intake, source excerpts, owner answers, classifier jobs, and receipts in the run directory.

For these experimental protocols, each dispatched attempt records the SHA-256 of its exact job file. The native host and controller reject a changed job before submission or receipt adoption. Budget-only updates do not change that job or invalidate an otherwise eligible receipt. The isolated v7 project configuration retains the saved communication and document output languages.

### Usage and support

`status` reports dispatches, elapsed time, recorded retries, and observed model tokens by attempt. For each built-in `--codex` call, the controller reads the latest usable cumulative `turn.completed` counters from the final 1 MiB of the log. New calls save the provider's JSONL event stream in `provider.jsonl` and diagnostics in `worker.log`. Older calls use the combined `worker.log`. Each observed attempt labels its source. Input includes cached reads. The noncached count is input minus cached reads. Cache writes and reasoning are breakdowns of the reported input and output. [Codex usage event implementation](https://github.com/openai/codex/blob/main/codex-rs/exec/src/event_processor_with_jsonl_output.rs)

`usage.coverage` is `observed` when every dispatch has a recognized final event, `partial` when any dispatch lacks one or falls back to an earlier observation, and `unavailable` when no usable counters were captured. Token totals cover the observed events. A missing optional counter is `null` for that attempt and its aggregate. Zero is a reported counter. Nested native usage is `unavailable` once a native workflow has dispatched. Independent checkers and custom workers have no built-in token reporting. Use provider billing for charges.

`elapsed_basis: last-saved-activity` measures wall time through the latest recorded dispatch, resolution, or publication. Attempt elapsed time measures from dispatch to the recorded decision, including any wait before a late receipt was adopted. An unresolved attempt or a historical run without a start time reports `null` for its duration. Retries count new dispatches for an interruption, a re-verification, or the start of an artifact repair. A late receipt that avoids the replacement leaves the retry count unchanged. The summary includes the number of attempts missing retry metadata.

Generate a local support summary with fixed status and worker labels, attempt numbers, and accounting figures.

```bash
python3 "$delivery" support _bmad-output/check-in-run > delivery-support.json
```

Keep the rest of the run directory private. It contains the job packets, receipts, raw logs, and artifacts.

### Shareable telemetry

Each new run writes `telemetry.json` inside its private run directory. The controller refreshes the file after saving state and carries forward observed usage for settled attempts. Share this JSON by itself with an agent that needs to diagnose delivery. It contains fixed labels, counts, and relative timings. It excludes task text, owner answers, custom names and paths, artifact hashes and contents, command arguments, raw errors and logs, and credentials. It stays local until you choose to share it.

For an interrupted or active run, or a run created with an older version, export a fresh snapshot. The export reads saved state without taking the mutation lock or altering the run.

```bash
python3 "$delivery" telemetry _bmad-output/check-in-run > delivery-telemetry.json
```

For raw runs, `intake` shows the current catalog route and subtype, decision source, intake revision, and any fixed gate and reason. `intake.history` keeps the latest 128 recorded changes, including route corrections and provider pauses. Each entry reports the phase and how many attempts had been dispatched at that point. Join that count with `usage.attempts` to follow retries and late receipts. A count of zero records an event before the first dispatch.

`history_truncated` tells you when earlier diagnostic entries have rolled out of that history. Older runs can have `null` intake fields and an empty history. In that case use the available attempt and verification metadata to diagnose recovery.

Use `usage.attempts` to follow controller dispatches in order. `process_outcome` distinguishes a worker exit, timeout, interruption, launch error, or inability to open the worker log. `status` describes the receipt decision. A successful verification receipt can still contain failing checks. `verification` preserves the verdict counts for each recorded verification. `gate` identifies the last owner decision or recovery pause recorded on that attempt. `receipt_source` distinguishes ordinary adoption, adoption on controller resume, and a receipt accepted after absence was recorded. `receipt_missing_after_seconds` retains when absence was recorded, even after late adoption. `budget_extensions` records the totals and dispatch counts when the owner extended the cap. Missing fields from older runs remain unknown or `null`.

When the controller can read provider counters, the exported usage reports their coverage. Native subagent usage may remain unavailable. File writes are best effort, so if a run stops between saving state and writing the diagnostic, use the export command to read its current state.

### What workers receive

Every structured delivery job contains the original request and checks, accumulated owner answers, the current route, any saved artifacts and verification feedback, and the remaining budget and timeout.

| Worker | Access to the job |
| --- | --- |
| `--codex` | The adapter sends the job text to the configured provider. Small artifacts travel inline and the provider session can inspect larger artifacts under `snapshot/`. |
| `--native-host` | The authorized workspace agent reads the job and serves the selected workflow using its configured tools and provider. |
| `--worker`, `--native-worker`, `--verify-worker` | The executable receives local job and receipt paths and inherits the controller's environment. Its downstream tool and provider use depends on its configuration. |

## Request

```json
{
  "kind": "non-code",
  "intake": {
    "kind": "literature",
    "text": "Synthetic trial note: the simulation omitted false releases. Draft a director decision brief."
  },
  "authority": {
    "mode": "C",
    "outcome": "Decide whether to trial a booking release policy",
    "deliverable": "Director decision brief",
    "limits": ["Local draft only", "Preserve the study limitation"]
  },
  "checks": {
    "limitation": {
      "kind": "source-inspection",
      "behavior": "The brief says the simulation omitted false releases"
    },
    "decision": {
      "kind": "source-inspection",
      "behavior": "The brief records a proposed decision and identifies its owner"
    }
  },
  "budget": 5,
  "timeout_seconds": 600
}
```

Use `code`, `non-code`, or `mixed`. The intake kinds are `idea`, `literature`, `brainstorm`, and `forge`. Set a positive worker-call budget and provide at least one acceptance check. The original checks are mandatory. Use stable IDs. For B supply explicit delegation limits. For C supply the named deliverable. For A request a specific proposal and approve it before building. When acceptance or authority requires information from a real stakeholder, the run waits for the owner.

### Native language settings

Set optional top-level `communication_language` and `document_output_language` strings in a new request. Use a nonempty single-line name such as `Français` or `Português (Brasil)`. The controller records the validated settings for native jobs. The native helper writes each value to the `[core]` table of the prepared workspace's `_bmad/config.toml`. An omitted setting defaults to `English`. Saved jobs from before language settings use their original English defaults. Pass the selected languages to native workflows that take their language from the conversation.

### Acceptance checks

Use a `kind` and a `behavior` for each acceptance check in a new request.

| Kind | Evidence for a pass |
| --- | --- |
| `executable` | The trusted checker reports the command it ran, a successful exit, and captured output from exercising the artifact. |
| `source-inspection` | The verifier explains the observation and cites an exact line range in the artifact snapshot. For checks that need the original source text, include it in the intake and set `required_sources` to `["intake"]` or `["artifact", "intake"]` as appropriate. |
| `judgment` | The verifier explains the criteria applied and its assessment. The result is labeled as judgment. |

Typed checks use version 2. Every verdict is tied to the SHA-256 map of the files sent to verification. A request whose checks are all strings still uses version 1, with the earlier prose receipt format. `status` labels version-1 verification as `legacy-prose`. Existing runs keep their version and their original checks. Use the current controller to resume a version-2 run.

### Mode B delegation

Mode B requires prose `limits`, structured `boundaries`, or both. Each allowlist is optional. When supplied, it must contain at least one entry. Use the owner's exact deliverable labels, including case and punctuation.

```json
{
  "mode": "B",
  "outcome": "Decide whether to trial a booking release policy",
  "limits": ["Local draft only", "Preserve the study limitation"],
  "boundaries": {
    "allowed_output_classes": ["non-code"],
    "allowed_deliverables": ["Director decision brief", "One-page decision memo"]
  }
}
```

The request's `kind` sets the output class for the whole run. It must be on `allowed_output_classes` when supplied. A route may declare its class with `kind`. Omitted route classes inherit the request class. When the class allowlist is present, the route must also exclude known native workflows for a different class. When both allowlists are present, the route must satisfy both. The controller stops a conflicting route before dispatch and records the error. To change a structured boundary, obtain owner authorization for a new request.

An allowlisted deliverable can proceed automatically. Without a name allowlist, an explicit `authority.deliverable` can identify a route under prose limits. If the proposed name differs from that label or the owner supplied no label, the controller saves a proposal and its reason for owner approval. A class-only boundary without prose permits any deliverable within the fixed class. Workers must follow the prose limits in every phase. The controller checks route fields and cannot infer a deliverable's contents or interpret prose limits from its name. Previously selected routes remain readable and retain their recorded decisions.

## Resume and verify

| Status | Action |
| --- | --- |
| `dispatched` | Use the pending job path to serve a workspace-hosted workflow. If the controller stopped, resume the saved run. |
| `approval-required` | Review the route and use `resume --approve PROPOSAL_ID` when the owner approves it. |
| `answer-required` | Use `resume --answer 'OWNER ANSWER'` for an owner question or `resume --intake-update FILE` for structured intake fields. |
| `capability-unavailable` | Inspect the selected route. An owner intake update can select a supported route. Resume with the trusted native or verification worker flag if a worker is missing. |
| `subscription-paused` | If the intake is pending and needs an allowance update, use `resume --intake-update FILE` to record the owner's confirmed allowance. If the request is frozen, use the [managed subscription resume](#subscription-backed-intake) with `resume "$RUN" --confirm-plan-only` after verifying the account settings. |
| `interrupted` | Use a bare resume to adopt a saved late receipt. Use `resume --retry` to request a new attempt. |
| `checker-fault` | Repair the checker and use `resume --reverify` to check the saved build. Add `--budget NEW_TOTAL` if the current budget is exhausted. |
| `budget-exhausted` | Use `resume --budget NEW_TOTAL` after the owner extends the cap. |
| `complete` | Read the files under `artifacts/` and the verification results from `status`. |

A bare resume reuses committed receipts and advances stages with available budget. An owner update limited to the worker-call budget or allowance preserves any pending receipt and its intake revision. If a valid late receipt has already committed, even `resume --retry` adopts that receipt first. If retry wins and has budget, it closes the old attempt to further submission. At the cap the pending attempt can still accept its receipt. Extending the budget rechecks that attempt before starting a replacement. Each new dispatch uses one unit, including verification, failed attempts, and retries. A native run needs three dispatches for code or documents, or four for mixed delivery, when every stage succeeds on its first attempt. The runner enforces the call cap before dispatch and a per-call timeout. Billed tokens are provider usage. The call cap is independent of token count.

A declared checker fault pauses in verification until the checker is repaired. Re-verification uses the same saved build. For older independent checker receipts that reported a failure as an artifact verdict, `resume --reverify --budget NEW_TOTAL` remains available after the run stops at its cap. Verification failure or inapplicability leaves the check open and the controller allocates a repair attempt if budget remains. It publishes only when every check passes and, in version 2, the files match the verified hashes.

## Persisted record and worker interface

The run contains a versioned `state.json`, `attempts/<number>/job.json`, the worker log and any committed `receipt.json`. State stores the original request, current budget and its extensions, phase, dispatches, owner answers and approvals, B replacements, verification results and published file hashes. An owner-approved Mode B replacement records its proposal ID in `approval`. The run lock covers controller writes and a subprocess that outlives the controller. Status reads the atomically replaced state without taking that lock. Structured runs use `attempt_version: 1` for receipt and retry. Older structured records gain the marker on the next controller save. An attempt retired by retry while still missing its receipt is marked `superseded`.

A trusted worker receives two arguments, the absolute job path and absolute receipt path, and runs in the attempt directory. It reads the job and writes a single JSON receipt using a temporary file, fsync and atomic rename. Integrations that submit receipts outside the worker process use `commit_receipt(job_path, result)` from `deliver.py` to coordinate with retry. Treat the executable and its provider as part of the trusted environment. Limit effects to this delivery.

Structured delivery jobs have these fields:

| Key | Value |
| --- | --- |
| `attempt`, `phase` | Dispatch number starting at 1, and `route`, `build` or `verify`. |
| `request`, `route` | Original request and the selected route, which is `null` before selection. |
| `answers` | Owner responses as objects with `question` and `answer`. |
| `artifacts`, `verification` | The latest build's array of `path` and `content` objects, and the most recent verification results. Both start empty. Custom workers use the array to construct their own snapshot. The Codex adapter writes it to `snapshot/` and includes small snapshots in the prompt for direct inspection. |
| `verification_worker` | `independent` when an explicit checker is attached, else `default`. |
| `verification_version`, `verification_id`, `artifact_sha256` | Typed jobs carry version `2`. A verify job also carries a unique ID and the complete path-to-SHA-256 map for its artifact snapshot. |
| `verification_artifact_sha256` | When present, identifies the earlier snapshot covered by the accompanying `verification` feedback. |
| `native_workflows`, `native_workflow` | With native dispatch enabled, the ordered workflows for this run and the assigned workflow for a build job. |
| `native_languages` | Validated language settings for a native build job. |
| `budget_remaining_after_dispatch`, `timeout_seconds` | Unused calls after the current dispatch, and the time limit for this call. |

Return one of the following receipts:

- For `route`, return `status: ok`, a `deliverable`, `workflows` array, `rationale`, and `assumptions` array. In Mode B, the route can also declare its output class in `kind`. An assumption must be reversible. Cite why a workflow is needed.
- For `build`, return `status: ok` and `artifacts`, each with relative `path` and full `content`. On repair the job contains the prior snapshot and verification. To propose replacement use `status: replace` and the route fields with new evidence in the rationale. In Mode B, a replacement can also declare its output class in `kind`.
- For `verify`, return `status: ok` and `checks`, with `id`, `status` (pass, fail or inapplicable) and explanatory `evidence` for every original ID. For typed checks also include `verification_version: 2`, the job's `verification_id`, and the exact `artifact_sha256` map at the receipt root. Include the check's declared `kind` in every row. Verify the hashes of the actual snapshot before testing or inspecting it.
- For a fault in an independent checker, return `status: checker-fault` and an `error` describing the checker failure. Omit `checks`. For typed checks include the same version, job ID, and artifact hash map as a verification receipt. A `checker-fault` or native `failed` receipt can optionally supply a shareable `diagnostic_code` of `configuration`, `dependency-unavailable`, `execution-error`, `preview-unreachable`, `selector-mismatch`, or `timeout`. The full error stays in the private run. Telemetry ignores unrecognized codes.
- For a question requiring the owner, return `status: blocked` and `question` during any phase. The answer is persisted before a new call.

For a typed executable pass the local checker must record an `observation` object in the check row. It contains the observed argument vector in `argv`, the integer `exit_code`, and captured strings `stdout` and `stderr`. Use empty strings for quiet streams. Keep relevant excerpts when full output would exceed the 4 MiB receipt limit. The checker should exit successfully on the expected behavior, including when it tests an expected failure. The controller treats the owner-configured checker as the source of execution observations.

For a typed source-inspection pass, add a nonempty `references` array to the row. Each reference uses `source: intake` for the original intake text or `source: artifact` with the exact artifact `path`. Specify the one-based `line_start`, optional inclusive `line_end`, and the verbatim `quote` with lines joined by LF. The controller resolves the range and matches the quote exactly. The verifier explains how the cited text supports the behavior. A failed or inapplicable check may omit its observation or references. A judgment row carries its evidence explanation and kind.

The status summary's `verification_artifact_sha256` identifies the snapshot for the latest typed verification rows. At completion it matches `artifact_sha256`, the manifest recorded at publication. Use that manifest to check any files edited after publication.

Exit status 0 indicates completion or a successful status query. Status 2 indicates a run stopped at a gate. Status 1 indicates an invocation, storage or locking error. Only use this prototype for run-local artifacts. Installation, deployment, and integration with an existing worktree are separate actions.


## Native Build setup

A BMad renderer and its skill templates must come from the same BMad revision. In a source checkout, match the checkout's `skills/core-tools/bmad/scripts/render_skill.py` with its own `skills/method/bmad-build` or `skills/method/bmad-build-auto` directory. Use the renderer from the installed suite when running installed templates. Older preview templates use expressions such as `{{.implementation_artifacts}}` and can fail with `unexpected '.'` when paired with the checkout's Jinja renderer.
