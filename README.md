# Echo of the Agent

Echo builds a **development-time AI Bill of Materials (AI-BOM)** for a coding-agent task. A final-state SBOM helps answer what is in the resulting software. Echo helps answer what packages, tools, files, and external services the agent encountered while working, and what evidence supports each observation. This distinction matters when an agent tries a dependency, switches versions, or uses a helper that never appears in the finished project.

**CMSC818I course project** · Mingyoung Ban, Kathan Paresh Vyas, and Chirag Adwani

## How it works

1. **Run a task.** The SetupBench runner checks out the case's repository revision, prepares a fresh Linux container, and runs shell commands selected by a host-controlled Codex agent. A separate benchmark command checks whether the setup succeeded.
2. **Collect observations.** Echo uses command transcripts, supported package-manager output, lockfile observations, and available environment snapshots. An optional AgentProvenance sensor adds selected Linux process, file, and network events scoped to the benchmark container.
3. **Build the inventory.** Echo normalizes observations into events, groups them by resource, and attaches lifecycle claims and evidence IDs. A lockfile entry supports a resolution or presence claim. Package-manager output can support a reported installation. A process execution event supports an execution claim for the observed tool.
4. **Export and evaluate.** Echo exports a CycloneDX 1.7 JSON BOM and checks it against the schema and available evidence. An optional separate model call generates a second BOM for comparison with the evidence-based inventory. The deterministic exporter works without that call.

```mermaid
flowchart LR
    A[SetupBench case] --> B[Codex task in fresh container]
    B --> C[Benchmark success check]
    B --> D[Transcripts, package observations, optional sensor events]
    D --> E[Normalized events and resource inventory]
    E --> F[CycloneDX 1.7 AI-BOM]
    F --> G[Evidence review and advisory screening]
```

A component can include a name, version, ecosystem, type, and stable reference. Echo stores its evidence IDs and lifecycle claims in CycloneDX properties such as `echo:evidence_ids` and `echo:lifecycle_claims`. The IDs point back to the saved observations. Package evidence includes supported pip and apt output, Python environment snapshots, and supported lockfiles such as npm, Cargo, Bundler, Go, Poetry, and Pipenv files. Coverage varies with the available artifacts and the parser.

## Evaluation results

The main benchmark used repository setup tasks from [Microsoft SetupBench](https://github.com/microsoft/SetupBench). Task completion, BOM generation, and BOM accuracy are separate outcomes. The benchmark's success command measures task completion. Measuring BOM accuracy requires independently reviewed evidence.

| Measure | Earlier SetupBench study | Later AgentProvenance reruns |
| --- | ---: | ---: |
| Cases verified | 22 | 22 |
| Benchmark checks passed | 13 | 15 |
| Evidence-based BOMs generated | 22 | 22 |
| Mean agent task tokens | 91,076 (n = 20) | 96,781 (n = 22) |
| Mean separate model-BOM tokens | 44,576 (n = 20) | Step skipped |
| Mean recorded agent time | 133.50 s (n = 22) | 103.57 s (n = 22) |

The later reruns retained 602,900 scoped sensor events. The earlier token means use the recorded values for each stage, with different contributing cases possible. Neither main SetupBench study used matched baseline trials, so the figures describe observed costs and cannot isolate Echo's overhead. The table reports agent time, which excludes BOM processing. The saved studies are separate under `experiment-results/setupbench-study/` and `experiment-results/setupbench-agentprov-study/`.

The advisory screen used the **earlier evidence-based BOMs**. The deps.dev API returned advisory records for 41 of 350 successfully looked-up PyPI versions, out of 359 queried. A preliminary OSV screen returned advisory records for 13 of 411 Ubuntu 22.04 package versions queried. That screen queried binary names directly, which can miss advisories indexed by source package name. Review a match alongside the lifecycle evidence and exposure conditions before deciding how to respond.

Separate experiments explored package identity and lifecycle evidence using 30 LibHalluBench-derived runs and six new runs based on SWE-Chat prompts. One enriched BOM preserved a failed install and import attempt that was absent from the final source and environment. These experiments and the repository's Rust preflight, retrospective package, incident scoping, and synthetic package lab workflows are separate from the SetupBench results above.

## Quick start

Use Python 3.11 or later. Install the dependencies in a virtual environment with `python -m pip install -r requirements.txt`. Installing the pinned AgentProvenance Python package requires Git.

Replay the bundled fixtures from the repository root. This requires neither Docker nor Codex and writes to fresh output directories:

```console
python evaluate.py run examples/evaluation/baseline.json --output experiment-results/demo/baseline
python evaluate.py run examples/evaluation/echo.json --output experiment-results/demo/echo
python evaluate.py report experiment-results/demo/baseline experiment-results/demo/echo --output experiment-results/demo
```

The fixtures illustrate the evidence and report formats. Their task outcomes and performance measurements are unknown.

For real SetupBench runs, use Docker with Linux containers, Git, and an authenticated Codex CLI on the host. Place `dependency_resolution.jsonl` and `repo_setup.jsonl` from the selected SetupBench revision under `datasets/setupbench-subset/scenarios/`. Use a model available to your Codex account. The command below selects one repository setup case and incurs agent model usage:

```console
python setupbench_batch.py --output experiment-results/my-setupbench-study --model gpt-6.2-astra --only python-hyper-rfc3986-75e77ba --batch-size 1 --skip-model-bom
```

Use `--agentprov` to require the native sensor in the Windows and WSL setup. This mode expects Docker Desktop's WSL backend, root access in the WSL `Ubuntu` distribution, kernel support for BPF, and the verified native sensor at `experiment-results/agentprov-tooling/agentprov-sensor`. The runner checks whether it can observe an exec event for the exact container before starting the agent. Sensor and transcript-only experiments should use separate output directories. Dataset records and experiment outputs are local and excluded from Git.

## Repository guide

| Path | Purpose |
| --- | --- |
| `setupbench_batch.py`, `setupbench_container.py`, `setupbench_codex.py` | Prepare cases, run the agent, verify outcomes, and aggregate batch results. |
| `setupbench_evidence.py`, `setupbench_agentprov.py` | Collect package observations and optional container telemetry. |
| `import_agentprov.py`, `normalize_agentprov.py`, `build_inventory.py` | Import observations and turn them into events and resource claims. |
| `export_cyclonedx.py`, `evaluate.py`, `evaluation_checks.py`, `model_bom.py` | Export BOMs, run checks and reports, and optionally generate a model BOM. |
| `regenerate_saved_boms.py` | Rebuild the earlier study BOMs from saved evidence without rerunning the task agent. |
| `scan_bom_advisories.py`, `scan_ubuntu_boms.py` | Screen packages in the earlier study against deps.dev and OSV. |
| `scripts/`, `autonomous_dev_package_lab.py`, `dependency_track_experiment/` | Supporting experiments and utilities. |

A batch writes per-case artifacts under `runs/`, exported BOMs under `boms/`, and summaries under `reports/` in its output directory. Per-case artifacts include the benchmark verification output. The evaluator also writes normalized events, a resource inventory, and stage checks.

## Scope and limitations

Echo is a research prototype for audit and incident review. Its BOM reflects the evidence it received. A passing task check and a schema-valid BOM establish different properties, and neither establishes capture completeness. Container telemetry covers selected event types. Kernel-level event loss is unknown, TLS plaintext capture is disabled, and container attribution alone cannot tie each event to a specific agent command. Preserve original evidence for review and inspect commands, paths, and network metadata before sharing artifacts. Broader ecosystem coverage, independently reviewed reference inventories, and matched baseline trials are needed to measure accuracy and overhead.
