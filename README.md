# Echo of the Agent

**Course:** CMSC818I - Advanced Topics in Computer Systems; Large Language Models, Security, and Privacy
**Project type:** Course project  

## Team

- Mingyoung Ban
- Kathan Paresh Vyas
- Chirag Adwani

## Project idea

AI coding agents can install packages, download files, run scripts, call tools, and later remove some of those resources before a project is finished. A conventional Software Bill of Materials (SBOM) primarily reports what remains in the final codebase or build artifact. It can therefore miss temporary dependencies, failed installation attempts, exploratory downloads, and other resources that shaped the agent's development process.

**Echo of the Agent** investigates how to create a lightweight, evidence-based record of an AI coding agent's activity during a software task. We call this record a **Development-Time AI Bill of Materials (AI-BOM)**. Its purpose is to preserve an auditable "echo" of the external resources and tool actions involved while an agent creates or changes code.

## Research question

> What development-time resources used by an AI coding agent are absent from a final-state SBOM, and can simple activity evidence recover and classify them?

## Midterm goal

For the midterm, we will build a small prototype around one controlled coding task performed by **Codex** in an isolated local workspace.

The prototype will collect:

- The task prompt and available agent/tool activity.
- Terminal and package-manager output.
- Before-and-after snapshots of the project workspace.
- A final SBOM of the completed project.

We will use these artifacts to produce a small Development-Time AI-BOM that classifies observed resources into categories such as:

| Category | Meaning |
|---|---|
| Final dependency | Installed or used by the agent and retained in the completed project. |
| Temporary helper | Used during development but removed before the final state. |
| External resource | A downloaded file, dataset, script, or URL used during the task. |
| Failed attempt | A package or resource the agent attempted to use but could not successfully acquire or execute. |

### Midterm experiment

We will give Codex a bounded Python coding task in a clean repository. After the agent completes the task, we will compare:

1. A conventional final-state SBOM, generated from the completed project.
2. Our evidence-based Development-Time AI-BOM.

The experiment will help us learn whether the development-time record identifies resources that the final SBOM does not show. This is a feasibility study, not a claim that one task proves broad effectiveness.

## Initial system design

```mermaid
flowchart LR
    A[Codex coding task] --> B[Evidence collection]
    B --> C[Event normalization]
    C --> D[Resource and lifecycle classification]
    D --> E[Development-Time AI-BOM]

    B --> F[Prompt and agent activity]
    B --> G[Terminal and package logs]
    B --> H[Workspace snapshots]
    H --> I[Final-state SBOM]

    E --> J[Comparison]
    I --> J
```

## Expected final-project outcome

By the final report, we aim to deliver a reusable prototype that can:

- Collect development-time evidence from a local AI coding-agent session.
- Map tool activity, package installation output, file changes, and external resources to a single coding task.
- Distinguish retained dependencies from temporary, failed, or removed resources.
- Export a structured Development-Time AI-BOM in JSON, with a path toward CycloneDX-compatible output.
- Compare the Development-Time AI-BOM with a conventional SBOM and explain the differences.
- Evaluate the approach on multiple controlled coding tasks and document its limitations, including incomplete logs, ambiguous resource usage, and false classifications.

The final project will focus on practical auditability and reproducibility. It will not attempt to prove that every observed resource is malicious or that an AI-BOM alone prevents software supply-chain attacks.

## Project status

**Current phase:** Midterm prototype and experiment design.  
**Initial agent environment:** Codex running locally with a dedicated experiment workspace.  
**Planned expansion:** More tasks, stronger evidence collection, improved lifecycle classification, and structured AI-BOM export.

## Repository structure

```text
Echo_of_the_agent/
├── README.md
├── scenario-repo/        # Controlled coding task workspace
├── evidence/             # Logs, snapshots, and SBOM outputs
├── scripts/              # Evidence collection and AI-BOM generation
├── output/               # Generated AI-BOM records
└── docs/                 # Report figures and supporting documentation
```

## Running the evaluation

### Preparing an original SetupBench environment

Install and start Docker with Linux-container support. The runner pulls the scenario's
base image on first use and records its resolved image ID and available registry
digests. It clones the scenario repository on the host, checks out its declared
commit, copies it into a fresh container at `/testbed`, and records the resolved
commit. The container stays running for the agent and verification steps.

```console
python setupbench_container.py prepare --scenarios datasets/setupbench-subset/scenarios/repo_setup.jsonl --instance habitat-5826ff8 --output experiment-results/habitat-original-01
python setupbench_container.py run --run experiment-results/habitat-original-01 -- AGENT_COMMAND
python setupbench_container.py verify --run experiment-results/habitat-original-01
```

Replace `AGENT_COMMAND` with an agent executable and arguments available **inside
the container**. Give it the original prompt from `scenario.json` and configure
its authentication and tool permissions for the isolated environment. This
runner does not install or authenticate an agent. `run` records wall time and
the agent process exit code in `agent-measurement.json`. The separate `verify`
step runs the scenario's success command and saves `verification.json`.

Use a fresh output directory and a fresh container for each trial. The output
folder retains the checked-out repository and metadata. The container is left
running so it can be inspected and its evidence collected. Remove it explicitly
with Docker when it is no longer needed. Node images hosted in the upstream
registry may require registry access.

The current runner prepares the original environment and runs a supplied agent.
AgentProvenance collection, provider token capture, Echo manifest generation,
and automated baseline-versus-Echo orchestration are not yet connected to this
runner. The existing Rust preflight workflow remains available separately.

For the host-controlled Codex pilot, prepare a container as above, then run:

Evidence capture recognizes npm package-lock/shrinkwrap, Cargo.lock, Gemfile.lock,
go.sum, poetry.lock and Pipfile.lock in the initial checkout and, where readable,
in the container after verification. The `present_in_initial_lockfile` and
`present_in_final_lockfile` claims mean only that a version is listed in that
file; the latter is a post-verification observation, not necessarily the state
at the moment the agent stopped. Collection errors are recorded in
`lockfile-observations.json`. Shell tool names are requests inferred from the
transcript; they do not prove execution. This is not an exhaustive process or
package monitor: child processes, unsupported lock formats, transient packages,
other workspaces, truncated/redirected output and container changes after the
snapshot can be missed. No kernel-level process sensor is active. Previously
generated BOMs are not automatically updated.

```console
python setupbench_codex.py --run experiment-results/habitat-original-01 --model gpt-6.2-astra
python setupbench_container.py verify --run experiment-results/habitat-original-01
python setupbench_evidence.py --run experiment-results/habitat-original-01
python evaluate.py run experiment-results/habitat-original-01/echo-manifest.json --output experiment-results/habitat-original-01/evaluation --bom-model gpt-6.2-astra
```

The controller asks a separate Codex session for each shell command and executes
that command inside the container. It records model usage and command results.
The resulting Echo context describes shell invocations and selected observations
from command output and a post-run Python package snapshot. It does not collect
AgentProvenance telemetry.

To reprocess a completed run without overwriting earlier evidence, use a new
directory. The evidence collector reads the command transcript and queries the
still-running container with Python's distribution metadata API:

```console
python setupbench_evidence.py --run experiment-results/setupbench-six-pilot-02 --output experiment-results/setupbench-six-pilot-02/python-evidence
python evaluate.py run experiment-results/setupbench-six-pilot-02/python-evidence/echo-manifest.json --output experiment-results/setupbench-six-pilot-02/python-evaluation
```

The inventory records tool names as requested when they appear as command
tokens. It records Debian packages when the apt output reports a package was
set up and Python packages when pip reports a successful installation. Python
distributions found in the separate post-run snapshot are marked present in
the final environment. Snapshot time and collection errors are recorded.
These observations do not establish complete historical package coverage.

Use Python 3.11 or later. To replay saved contexts and validate CycloneDX 1.7 exports, install the pinned exporter and its schema validator in your Python environment.

```console
python -m pip install "cyclonedx-python-lib[json-validation]==11.7.0"
python evaluate.py run examples/evaluation/baseline.json --output experiment-results/pilot/baseline
python evaluate.py run examples/evaluation/echo.json --output experiment-results/pilot/echo
python evaluate.py report experiment-results/pilot/baseline experiment-results/pilot/echo --output experiment-results/pilot
```

The shipped fixture has two observed Cargo versions. One also appears in the final lockfile, one appears only in runtime evidence, and a third version appears only in the lockfile. The manifest leaves task outcome, monitoring status and agent usage unknown because the fixture contains synthetic records. It exercises the stages and review sheet; overhead estimates require measured trials.

### Real-model Rust comparison

The JSON examples above exercise the parser and exporter. Both fixtures declare unknown outcomes and monitoring status, so neither qualifies for a performance median. A metric's `n` counts eligible trials with an actual value for that metric.

The measured pilot uses the Habitat and Servo revisions from Microsoft's [SetupBench Rust scenario records](https://github.com/microsoft/SetupBench/blob/041a412f01348c2a6f8b1b6a910138fe01885aee/setupbench/scenarios/repo_setup.jsonl). It adapts those scenarios into a Rust setup preflight. The original benchmark bootstraps each project in a fresh Ubuntu 22.04 image. In this pilot, the model receives workspace member patterns and selected lock records from the pinned files, generates Rust source with two public constants, and a separate Rust compilation checks their types and values against both original TOML files. Source answers must contain literal declarations. Runs require an authenticated Codex CLI and rustc. Each run uses a fresh directory.

```console
python setupbench_rust.py habitat baseline --inputs experiment-results/inputs --fetch --output experiment-results/habitat-base-1 --model gpt-6.2-astra
python setupbench_rust.py habitat echo --inputs experiment-results/inputs --output experiment-results/habitat-echo-1 --model gpt-6.2-astra
python evaluate.py run experiment-results/habitat-base-1/manifest.json --output experiment-results/habitat-base-1/evaluation
python evaluate.py run experiment-results/habitat-echo-1/manifest.json --output experiment-results/habitat-echo-1/evaluation --bom-model gpt-6.2-astra --bom-package syn
python evaluate.py report experiment-results/habitat-base-1/evaluation experiment-results/habitat-echo-1/evaluation --output experiment-results/habitat-report
```

Use `servo` to select the second pinned project. Alternate condition order across repetitions. Both conditions archive the Codex JSONL for timing and provider usage. During Echo runs, the recorder also captures completed model responses and tool events live, then records the generated source file. This is the midterm transcript-and-workspace collection method. It measures evidence visible at that boundary. The Linux AgentProvenance collector is a separate experiment configuration.

Echo makes a second model call with the evidence records. Its response is saved as `model-bom.cdx.json` and checked for CycloneDX 1.7 validity, component identity, lifecycle states and evidence IDs against the scoped inventory. `--bom-package syn` includes every runtime resource and the task-relevant locked versions of syn. The regular `bom.cdx.json` includes the entire external lockfile inventory. The model's original response, usage and timing are retained under `model-generation/`.

The report gives separate coding, BOM-generation and combined token counts. Cached input is already included in provider input tokens. A failed trial remains visible in the individual results. A missing platform-specific resource measurement has its own zero sample count.

### Measuring a trial

1. Give each repetition its own `run_id`. Restore the same starting workspace, environment and cache policy for each condition. Use the same task acceptance check. Alternate the order of baseline and Echo across repetitions. Keep agent tasks and fixed scripted workloads in separate groups.
2. Start the baseline with monitoring off. For Echo, use your configured AgentProvenance launcher and sensor on the Linux VM. Wrap the actual workload command (or the monitored launcher) with `record`. It inherits the terminal, records UTC boundaries and exit status, and writes metrics even when the command fails.
3. After the workload ends, record the task acceptance outcome in the manifest. Save the final `Cargo.lock` from that exact trial. For an Echo run, supply either an exported context or a live AgentProvenance store. If the monitoring system assigned a different run ID, set `capture_run_id` to that ID. The evaluator checks the context against it.
4. Run `evaluate.py run` for each manifest and pass all result directories to `report`. A run requires a fresh output directory. Reports can be regenerated after manual review.

For example, in a prepared Rust workspace with an existing lockfile and offline dependencies, this records a fixed Cargo workload. Replace the command after `--` with the agent or monitored launcher for the corresponding trial.

```console
python evaluate.py record --run-id cargo-base-01 --output baseline-metrics.json --cwd /path/to/task -- cargo check --locked --offline
```

On Linux the recorder uses `wait4` for CPU and peak process RSS. To include a separately running sensor, place the trial processes in a dedicated cgroup v2 and pass `--cgroup /sys/fs/cgroup/TRIAL` before `--`. The recorder reads that group's CPU counter and samples charged memory every 50 ms. The operator controls process membership. Use the same scope for the baseline. Individual process peaks and cgroup memory are reported separately.

### Dataset inputs

Start with the two [example manifests](examples/evaluation/). Paths in a manifest resolve relative to that manifest. CLI paths resolve from the current directory.

| Field | Meaning |
| --- | --- |
| `run_id`, `task_id`, `condition` | Unique repetition ID, task ID, and `baseline` or `echo`. |
| `workload_kind`, `prompt_ref`, `workspace_id`, `environment_id`, `agent_config`, `model`, `cache_policy` | Grouping fields. Use stable identifiers for the prompt, starting snapshot, VM/toolchain, and configuration. Use `scripted` or `agent` for workload kind. |
| `task_status`, `monitoring_status` | Acceptance outcome (`success`, `failed`, `interrupted`, `unknown`) and observed sensor state (`on`, `off`, `unknown`). Record the acceptance outcome separately from the workload command's exit code. |
| `agent_metrics` | Optional path to the JSON written by `record`. Its run ID must match the manifest. |
| `usage` | Optional object with provider-reported `input_tokens`, `output_tokens` and recorded `tool_calls`. Omit missing values or use JSON `null`. |
| `context`, `capture_run_id`, `final_lock` | Saved AgentProvenance context, optional sensor run ID and independent final lockfile. A live filtered import can replace the saved context. |
| `evidence_files` | Optional map of expected evidence sources to paths, such as `{"sensor_log":"sensor.log","transcript":"session.jsonl"}`. Checks record availability and sizes. |
| `expected_events`, `expected_claims` | Optional controlled checks. Supply event types and selected raw attributes, or resource IDs, lifecycle states and supporting event IDs. The Echo example contains both shapes. |

For a live import, omit `context` and point the evaluator to the existing collector store, executable, completed task workspace and optional isolated Cargo home.

```console
python evaluate.py run echo-run.json --output experiment-results/echo-01 --data-dir /path/to/store --agentprov-bin /path/to/agentprov --workspace /path/to/completed-task --cargo-home /path/to/cargo-home
```

### Reading the results

Each run writes `result.json` with task and evaluation status, measurements, stage checks and artifact sizes. The Echo run also writes its imported context, normalized JSONL, resource inventory, BOM, and a copy of the supplied final lockfile. Import accounting distinguishes filtered records, malformed records and imported events when upstream page counts exist. Older contexts can still be replayed. A complete lock snapshot is required to classify a downloaded or extracted package as temporary. A supplied final lockfile enables independent reconciliation and review of historical visibility.

Open `review.csv` in an Echo run directory. For each sampled row, find the named evidence IDs in `normalized-events.jsonl`, check the original observation and compare the package name and version with the saved `Cargo.lock`. Fill in `reviewer_decision` with `supported`, `unsupported` or `uncertain`, and put the reasoning in `notes`. Leave unreviewed rows blank. Sampling is deterministic and defaults to five observed-and-retained and five observed-but-absent claims per run. Set `--sample-size` to change the maximum per group.

`comparison.json` and `report.md` show individual runs, task outcomes, eligible sample sizes, condition medians, absolute differences and percentage differences where the baseline is nonzero. Replayed and live imports are grouped separately. End-to-end time combines agent wall time with the four Echo stage times. An absent agent measurement stays unavailable. Eligible historical-visibility counts use the external Cargo package name/version pairs in the supplied lockfile. Human-supported counts apply only to reviewed claims.

Run the regression suite with `python -m unittest discover -v`.

## Intended use

This repository is an academic research prototype for CMSC818I. It is designed to study visibility into AI-agent development activity, not to serve as a production security product.
