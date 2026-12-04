"""Compare completed and incomplete runs, keeping experimental configurations separate."""

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from evaluation_checks import REVIEW_FIELDS


GROUP_FIELDS = ("task_id", "workload_kind", "prompt_ref", "workspace_id", "environment_id",
                "agent_config", "model", "cache_policy")
METRICS = ("agent_seconds", "processing_seconds", "total_seconds", "agent_cpu_seconds",
           "processing_cpu_seconds", "agent_peak_rss_bytes", "processing_peak_rss_bytes",
           "cgroup_cpu_seconds", "cgroup_sampled_peak_memory_bytes", "input_tokens",
           "output_tokens", "tool_calls", "coding_tokens", "bom_input_tokens", "bom_output_tokens",
           "bom_generation_tokens", "total_tokens", "bom_generation_seconds",
           "imported_bytes", "normalized_bytes", "inventory_bytes", "bom_bytes")


def metrics(run):
    echo = run["condition"] == "echo"
    agent = run["agent"] or {}
    stages = run["stages"]
    complete = set(stages) == {"import", "normalization", "inventory", "export"} and all(
        stage["status"] == "success" for stage in stages.values()
    )

    def processing(field, combine):
        if not echo:
            return 0 if field != "peak_rss_bytes" else None
        values = [stage.get(field) for stage in stages.values()]
        return combine(values) if complete and None not in values else None

    wall = agent.get("wall_seconds")
    post = processing("wall_seconds", sum)
    requested = run.get("requested_bom_model")
    generation = run.get("model_bom") or {}
    seconds = generation.get("measurement", {}).get("wall_seconds") if requested else 0
    if requested:
        post = post + seconds if post is not None and seconds is not None else None
    def token_total(usage):
        a, b = usage.get("input_tokens"), usage.get("output_tokens")
        return a + b if a is not None and b is not None else None
    coding = token_total(run["usage"])
    bom_usage = generation.get("usage", {}) if requested else {"input_tokens": 0, "output_tokens": 0}
    bom_tokens = token_total(bom_usage)
    return {
        "agent_seconds": wall, "processing_seconds": post,
        "total_seconds": wall + post if wall is not None and post is not None else None,
        "agent_cpu_seconds": agent.get("cpu_seconds"), "agent_peak_rss_bytes": agent.get("peak_rss_bytes"),
        "processing_cpu_seconds": processing("cpu_seconds", sum),
        "processing_peak_rss_bytes": processing("peak_rss_bytes", max),
        "cgroup_cpu_seconds": agent.get("cgroup", {}).get("cpu_seconds"),
        "cgroup_sampled_peak_memory_bytes": agent.get("cgroup", {}).get("sampled_peak_memory_bytes"),
        **run["usage"],
        "coding_tokens": coding, "bom_input_tokens": bom_usage.get("input_tokens"),
        "bom_output_tokens": bom_usage.get("output_tokens"), "bom_generation_tokens": bom_tokens,
        "bom_generation_seconds": seconds,
        "total_tokens": coding + bom_tokens if None not in (coding, bom_tokens) else None,
        **{metric: run["storage_bytes"].get(filename) if echo else 0 for metric, filename in (
            ("imported_bytes", "agentprov-context.json"), ("normalized_bytes", "normalized-events.jsonl"),
            ("inventory_bytes", "resource-inventory.json"), ("bom_bytes", "bom.cdx.json"))},
    }


def review_counts(run, path):
    sample = run["review_sample"]
    keys = REVIEW_FIELDS[:-2]
    expected = {tuple(row[k] for k in keys) for row in sample}
    counts = Counter()
    if sample and path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        if len(rows) != len(expected) or {tuple(row.get(k) for k in keys) for row in rows} != expected:
            raise ValueError(f"sample identities or evidence changed in {path}")
        run["review_sample"] = rows
        for row in rows:
            decision = row["reviewer_decision"].strip().lower() or "pending"
            if decision not in ("pending", "supported", "unsupported", "uncertain"):
                raise ValueError(f"unknown reviewer decision {decision!r} in {path}")
            if row["claim"] == "observed_absent_from_final_lockfile":
                counts[decision] += 1
    else:
        counts["pending"] = sum(r["claim"] == "observed_absent_from_final_lockfile" for r in sample)
    reviewed = sum(counts[k] for k in ("supported", "unsupported", "uncertain"))
    return {"sample_size": len(sample), "development_only_sample": dict(counts),
            "development_only_reviewed": reviewed,
            "evidence_supported_development_only_versions": counts["supported"] if reviewed else None}


def comparable(run):
    return (run["task_status"] == "success" and run["status"] == "completed"
            and run["monitoring_status"] == ("on" if run["condition"] == "echo" else "off")
            and (run["agent"] is None or run["agent"]["status"] == "success"))


def summarize(group, mode, runs):
    eligible = [r for r in runs if comparable(r)]
    comparison = {}
    for metric in METRICS:
        row = {}
        methods = set()
        for condition in ("baseline", "echo"):
            available = [r for r in eligible if r["condition"] == condition and r["metrics"][metric] is not None]
            if metric.startswith("agent_") and ("cpu" in metric or "rss" in metric):
                methods.update(r["agent"].get("resource_method") for r in available)
            values = [r["metrics"][metric] for r in available]
            row[condition] = {"n": len(values), "median": median(values) if values else None}
        b, e = row["baseline"]["median"], row["echo"]["median"]
        if len(methods) > 1:
            row["limitation"] = "mixed agent resource measurement methods"
            row["baseline"]["median"] = row["echo"]["median"] = None
            b = e = None
        row["difference"] = e - b if b is not None and e is not None else None
        row["difference_percent"] = 100 * row["difference"] / b if b and e is not None else None
        comparison[metric] = row
    checked = [r for r in eligible if r["visibility"] and r["visibility"]["observed_absent_versions"] is not None]
    supported = [r["review"]["evidence_supported_development_only_versions"] for r in checked
                 if r["review"]["development_only_reviewed"]]
    return {**dict(zip(GROUP_FIELDS, group)), "import_mode": mode,
            "run_ids": [r["run_id"] for r in runs], "eligible_run_ids": [r["run_id"] for r in eligible],
            "task_outcomes": {c: dict(Counter(r["task_status"] for r in runs if r["condition"] == c))
                              for c in ("baseline", "echo")},
            "metrics": comparison, "echo_runs_with_final_comparison": len(checked),
            "runs_with_observed_absent_versions": sum(r["visibility"]["observed_absent_versions"] > 0 for r in checked),
            "echo_runs_with_manual_development_only_review": len(supported),
            "runs_with_supported_development_only_versions": sum(n > 0 for n in supported)}


LIMITATIONS = [
    "Differences compare condition medians. Agent choices, tool calls and run order can affect them. A single pair is a pilot.",
    "Medians use successful tasks with matching declared monitoring and passing available checks. Each metric shows its own sample size. All task outcomes appear in the individual runs.",
    "Processing time sums the four processing stages and any requested model generation. Evaluation checks and Rust acceptance tests are outside that interval. Replay starts from an exported context.",
    "Linux wait4 CPU covers the command and its waited descendants. Peak RSS is the largest individual process peak. Independently running sensors are outside this scope. Other platforms can have missing CPU and RSS.",
    "Optional cgroup v2 measurements cover processes assigned to the dedicated trial group. Memory samples at 50 ms can miss short peaks and include charged cache. CPU is the change in the group's usage counter.",
    "Coding and BOM tokens come from separate model calls. Total tokens add input and output across both phases. Input includes cached tokens. A longer wall time alone determines no token charge.",
    "Cargo identities use external package name and version. Review counts cover the sampled claims only. Upstream capture completeness requires independent evidence.",
]


def cell(value):
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value).replace("|", "\\|").replace("\n", " ")


def table(headers, rows):
    return ["| " + " | ".join(map(cell, row)) + " |" for row in [headers, ["---"] * len(headers), *rows]]


def markdown(report):
    lines = ["# Echo evaluation", "", "## Individual runs", ""]
    if any(r.get("setupbench_preflight") for r in report["runs"]):
        lines[2:2] = ["The Rust preflight uses pinned Habitat and Servo Cargo inputs from Microsoft SetupBench. "
                       "Each model-generated Rust answer is compiler-checked. Echo collects the Codex transcript "
                       "and generated file, then makes a separate model call to produce a CycloneDX BOM. "
                       "The original Ubuntu bootstrap scenarios and Linux AgentProvenance sensor are outside this pilot.", ""]
    lines += table(["Run", "Condition", "Task outcome", "Evaluation", "Agent s", "Processing s", "Total s",
                    "Coding tokens", "BOM tokens", "Total tokens"],
                   [[r["run_id"], r["condition"], r["task_status"], r["status"],
                     *(r["metrics"][k] for k in ("agent_seconds", "processing_seconds", "total_seconds",
                                                 "coding_tokens", "bom_generation_tokens", "total_tokens"))]
                    for r in report["runs"]])
    for g in report["groups"]:
        lines += ["", f"## {cell(g['task_id'])} · {cell(g['workload_kind'])} · {cell(g['import_mode'])}", "",
                  " / ".join(cell(g[k]) for k in GROUP_FIELDS[2:]), ""]
        lines += [f"Eligible runs: {len(g['eligible_run_ids'])} of {len(g['run_ids'])}. "
                  "Each n counts eligible runs with a recorded value for that metric.", ""]
        if not g["eligible_run_ids"]:
            lines += ["No successful trials with confirmed monitoring conditions and passing evaluation are available for this group.", ""]
        rows = [[k, v["baseline"]["median"], v["baseline"]["n"], v["echo"]["median"], v["echo"]["n"],
                 v["difference"], v["difference_percent"]] for k, v in g["metrics"].items()]
        lines += table(["Metric", "Baseline median", "n", "Echo median", "n", "Difference", "Difference (%)"], rows)
        lines += ["", f"Observed versions absent from the lockfile occurred in {g['runs_with_observed_absent_versions']} "
                  f"of {g['echo_runs_with_final_comparison']} comparable Echo runs with a final lockfile.",
                  f"Manual review supported at least one such version in {g['runs_with_supported_development_only_versions']} "
                  f"of {g['echo_runs_with_manual_development_only_review']} runs with reviewed development-only claims."]
    for r in report["runs"]:
        lines += ["", f"### {cell(r['run_id'])}", ""]
        lines += table(["Stage", "Result", "Wall s", "CPU s", "Peak RSS bytes"],
                       [[s, m["status"], m["wall_seconds"], m["cpu_seconds"], m["peak_rss_bytes"]]
                        for s, m in r["stages"].items()]) if r["stages"] else []
        if r["storage_bytes"]:
            lines += ["", *table(["Artifact", "Bytes"], list(r["storage_bytes"].items()))]
        if r.get("model_bom"):
            m = r["model_bom"]
            lines += ["", f"Model BOM: {m['status']}. Expected resources: {m['expected_resources']}. "
                      f"Generated resources: {cell(m.get('generated_resources'))}. "
                      f"Lockfile package scope: {', '.join(m['package_scope']) or 'all'}. All runtime resources are in scope."]
        v = r["visibility"]
        if v:
            lines += ["", f"Observed Cargo versions {cell(v['observed_versions'])}. "
                      f"Final external versions {cell(v['final_external_versions'])}. "
                      f"Observed versions absent from the lockfile {cell(v['observed_absent_versions'])}. "
                      f"Supported by manual review {cell(r['review']['evidence_supported_development_only_versions'])}."]
        lines += ["", *table(["Stage", "Check", "Result"], [[c["stage"], c["name"], c["status"]] for c in r["checks"]])]
    return "\n".join(lines + ["", "## Measurement notes", "", *["- " + s for s in LIMITATIONS], ""])


def write_report(paths, output):
    runs, seen = [], set()
    grouped = defaultdict(list)
    for path in paths:
        path = path / "result.json" if path.is_dir() else path
        run = json.loads(path.read_text(encoding="utf-8"))
        if run.get("schema_version") != "echo.evaluation/v1":
            raise ValueError(f"unrecognized evaluation result in {path}")
        if run["run_id"] in seen:
            raise ValueError(f"duplicate run ID {run['run_id']}")
        seen.add(run["run_id"])
        manifest_path = path.parent / "manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest.get("setupbench_revision") and run["task_id"].endswith("-preflight"):
                run["setupbench_preflight"] = {k: manifest[k] for k in ("upstream_repo", "setupbench_revision", "workspace_id")}
        model_file = path.parent / "model-bom.cdx.json"
        if run.get("model_bom") and model_file.is_file():
            run["storage_bytes"]["model-bom.cdx.json"] = model_file.stat().st_size
        run["metrics"] = metrics(run)
        run["review"] = review_counts(run, path.parent / "review.csv")
        runs.append(run)
        grouped[tuple(run[k] for k in GROUP_FIELDS)].append(run)
    groups = []
    for group, members in sorted(grouped.items()):
        def condition_config(r):
            return (r["import_mode"], r.get("requested_bom_model") or "", tuple(sorted(r.get("model_package_scope", []))))
        modes = sorted({condition_config(r) for r in members if r["import_mode"]}) or [(None, "", ())]
        for config in modes:
            matching = [r for r in members if r["condition"] == "baseline" or condition_config(r) == config]
            summary = summarize(group, config[0], matching)
            summary.update(bom_model=config[1] or None, model_package_scope=list(config[2]))
            groups.append(summary)
    report = {"schema_version": "echo.comparison/v1", "groups": groups, "runs": runs, "limitations": LIMITATIONS}
    output.mkdir(parents=True, exist_ok=True)
    (output / "comparison.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    (output / "report.md").write_text(markdown(report), encoding="utf-8")
    print(f"Wrote {len(runs)} runs to {output / 'report.md'}")
