"""Run the SetupBench subset and produce separate BOMs and aggregate reports."""
import argparse
import json
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DATA = ROOT / "datasets" / "setupbench-subset" / "scenarios"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def stage(command, log, timeout):
    start = time.monotonic()
    try:
        with log.open("w", encoding="utf-8") as stream:
            p = subprocess.run([sys.executable, *map(str, command)], cwd=ROOT,
                               stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
        return {"exit_code": p.returncode, "seconds": time.monotonic() - start}
    except subprocess.TimeoutExpired:
        return {"exit_code": None, "seconds": time.monotonic() - start, "error": "stage timed out"}


def docker_bin():
    from setupbench_container import docker_executable
    return docker_executable()


def free_gb(path):
    return shutil.disk_usage(path).free / 2**30


def _docker(args, runner=subprocess.run):
    r = runner([docker_bin(), *args], capture_output=True, text=True, errors="replace", timeout=300)
    return r.returncode, (r.stdout + r.stderr).strip()


def cleanup_case(out, case, entry, run_dir, images, runner=subprocess.run):
    """Remove one case's container after its results are safely on disk.

    Preserved (never touched): boms/, reports/, runs/ (task result, timing, tokens).
    The container is kept, and the reason recorded, if the case claims a BOM that is missing.
    """
    env_file = Path(run_dir) / "environment.json"
    if not env_file.is_file():
        return {"container": "none_created"}
    meta = load(env_file)
    cid = meta.get("container_id")
    if meta.get("image_id"):
        images.add(meta["image_id"])
    if not cid:
        return {"container": "none_created"}
    if entry.get("status") == "completed" and not (entry.get("bom") and Path(entry["bom"]).is_file()):
        return {"container": "kept", "reason": "completed case has no BOM file on disk"}
    try:
        code, text = _docker(["rm", "-f", "-v", cid], runner)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        return {"container": "removal_failed", "reason": str(error)}
    if code == 0:
        return {"container": "removed"}
    if "no such container" in text.lower():
        return {"container": "absent"}
    return {"container": "removal_failed", "reason": text[:300]}


def cleanup_images(images, runner=subprocess.run):
    """Remove the base images pulled for this batch (not other images on the machine)."""
    removed, failed = [], []
    for image in sorted(images):
        try:
            code, text = _docker(["image", "rm", image], runner)
        except (OSError, subprocess.SubprocessError, ValueError):
            code, text = 1, "docker unavailable"
        (removed if code == 0 or "no such image" in text.lower() else failed).append(image)
    try:
        _docker(["builder", "prune", "-f"], runner)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return removed, failed


def summary(out, records):
    rows = list(records.values())
    done = [r for r in rows if r.get("success") is True]
    tested = [r for r in rows if r.get("success") is not None]
    times = [r["agent_seconds"] for r in rows if r.get("agent_seconds") is not None]
    tokens = [r["agent_tokens"] for r in rows if r.get("agent_tokens") is not None]
    bom_tokens = [r["bom_tokens"] for r in rows if r.get("bom_tokens") is not None]
    stats = {"total_cases": len(rows), "tested": len(tested), "successful": len(done),
             "cases_with_bom": sum(bool(r.get("bom")) for r in rows),
             "median_agent_seconds": statistics.median(times) if times else None,
             "median_agent_tokens": statistics.median(tokens) if tokens else None,
             "median_bom_tokens": statistics.median(bom_tokens) if bom_tokens else None,
             "bom_model_passed": sum(r.get("model_bom_status") == "pass" for r in rows),
             "cases": rows}
    report = out / "reports"
    write(report / "summary.json", stats)
    lines = ["# SetupBench case results", "", f"Cases in scope: {len(rows)}. "
             f"Verified: {len(tested)}. Successful: {len(done)}. Cases with an AI-BOM: {stats['cases_with_bom']}.",
             "", f"Median observed agent time: {stats['median_agent_seconds'] or 'unavailable'} seconds (n={len(times)}). "
             f"Median agent tokens: {stats['median_agent_tokens'] or 'unavailable'} (n={len(tokens)}). "
             f"Median model BOM tokens: {stats['median_bom_tokens'] or 'unavailable'} (n={len(bom_tokens)}). "
             f"Model BOMs passing fidelity checks: {stats['bom_model_passed']}.",
             "", "| Case | Task | Status | Success | Agent s | Agent tokens | BOM tokens | BOM | Model BOM check |",
             "| --- | --- | --- | --- | ---: | ---: | ---: | --- | --- |"]
    for r in rows:
        lines.append("| " + " | ".join(str(x if x is not None else "—") for x in (
            r["instance_id"], r["category"], r["status"], r.get("success"),
            round(r["agent_seconds"], 2) if r.get("agent_seconds") is not None else None,
            r.get("agent_tokens"), r.get("bom_tokens"), "available" if r.get("bom") else "—",
            (r.get("model_bom_status") or "—") + (" (rechecked)" if r.get("revalidated") else ""))) + " |")
    lines += ["", "The agent uses one host-controlled Codex session per shell command. "
              "Each command runs in the case container. BOMs reflect the command transcript, "
              "supported apt/pip output, any available Python snapshot, and supported initial and "
              "post-verification lockfiles. Lockfile entries do not establish installation or execution; "
              "npm, Bundler, Cargo and other runtime activity may be missing. No AgentProvenance sensor is active. "
              "Failed, unavailable and unverified cases remain visible.",
              "Large command output is truncated in the model prompt for the later runs; complete output is saved.",
              "", "These runs do not have matched baseline trials. Token or time overhead and "
              "complete historical visibility cannot be inferred from these results.", ""]
    (report / "analysis.md").write_text("\n".join(lines), encoding="utf-8")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--max-steps", type=int, default=20)
    p.add_argument("--only", action="append", default=[])
    p.add_argument("--batch-size", type=int, help="maximum eligible cases to start")
    p.add_argument("--retry-blocked", "--retry-storage", action="store_true",
                   help="retry cases blocked by storage, usage limits or interrupted preparation")
    p.add_argument("--docker-data-drive", type=Path, default=None,
                   help="drive holding Docker's virtual disk (e.g. E:\\); batch stops if it is low on space")
    p.add_argument("--min-free-gb", type=float, default=5.0,
                   help="stop before starting a case when free space on the output or Docker drive is below this")
    args = p.parse_args()
    if args.batch_size is not None and args.batch_size < 1:
        p.error("--batch-size must be positive")
    out = args.output.resolve()
    for name in ("runs", "boms", "reports"):
        (out / name).mkdir(parents=True, exist_ok=True)
    records = {}
    state = out / "reports" / "summary.json"
    if state.exists():
        records = {r["instance_id"]: r for r in load(state)["cases"]}
        for case, entry in records.items():
            log = out / "reports" / case / "prepare.log"
            if entry["status"] in ("preparing", "running"):
                entry["status"] = "interrupted"
            if entry["status"] == "preparation_failed" and log.exists():
                message = log.read_text(encoding="utf-8", errors="replace").lower()
                if "read-only file system" in message or "no space left on device" in message:
                    entry["status"] = "blocked_docker_storage"
                elif "unauthorized" in message or "authentication required" in message:
                    entry["status"] = "blocked_registry_auth"
            result_file = out / "runs" / case / "evaluation" / "result.json"
            if result_file.exists():
                model_usage = load(result_file).get("model_bom", {}).get("usage", {})
                if model_usage.get("input_tokens") is not None and model_usage.get("output_tokens") is not None:
                    entry["bom_tokens"] = model_usage["input_tokens"] + model_usage["output_tokens"]
    scenarios = []
    for filename in ("dependency_resolution.jsonl", "repo_setup.jsonl"):
        path = DATA / filename
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                scenario = json.loads(line)
                if not args.only or scenario["instance_id"] in args.only:
                    scenarios.append((path, scenario))
                    records.setdefault(scenario["instance_id"], {"instance_id": scenario["instance_id"],
                                       "category": scenario["task_type"], "status": "pending"})
    prior = ROOT / "experiment-results" / "setupbench-six-pilot-02"
    six_id = "benjaminp-six-c1b416f"
    if (six_id in records and records[six_id]["status"] == "pending"
            and (prior / "python-model-evaluation" / "result.json").is_file()
            and (prior / "verification.json").is_file()):
        evaluation = load(prior / "python-model-evaluation" / "result.json")
        agent = load(prior / "codex-agent" / "result.json")
        usage = agent["usage"]
        model_usage = evaluation.get("model_bom", {}).get("usage", {})
        bom = prior / "python-model-evaluation" / "model-bom.cdx.json"
        if bom.is_file() and evaluation.get("model_bom", {}).get("status") == "pass":
            shutil.copyfile(bom, out / "boms" / f"{six_id}.model.cdx.json")
            shutil.copyfile(prior / "python-model-evaluation" / "bom.cdx.json",
                            out / "boms" / f"{six_id}.cdx.json")
            case_report = out / "reports" / six_id
            case_report.mkdir(exist_ok=True)
            write(case_report / "result.json", evaluation)
            records[six_id].update(
                status="completed", success=load(prior / "verification.json")["success"],
                agent_seconds=agent["wall_seconds"],
                agent_tokens=usage["input_tokens"] + usage["output_tokens"],
                bom_tokens=model_usage["input_tokens"] + model_usage["output_tokens"],
                model_bom_status="pass", evaluation_status=evaluation["status"],
                bom=str(out / "boms" / f"{six_id}.cdx.json"),
                original_run=str(prior),
            )
    summary(out, records)
    started = 0
    images = set()
    for source, scenario in scenarios:
        case = scenario["instance_id"]
        entry = records[case]
        retryable = args.retry_blocked and entry["status"] in {
            "blocked_docker_storage", "preparation_failed", "interrupted", "agent_interrupted", "rate_limited"
        }
        if entry["status"] != "pending" and not retryable:
            continue
        if args.batch_size is not None and started >= args.batch_size:
            break
        # All Node cases use the same registry image which refused anonymous pulls.
        # Preserve the prior failure and avoid repeatedly requesting that image.
        if scenario["base_image"] == "codeexecservice.azurecr.io/setupbench-node-16:latest":
            entry["status"] = "blocked_registry_auth"
            entry["reason"] = "Upstream registry returned authentication required during preflight"
            summary(out, records)
            continue
        for drive in filter(None, (out, args.docker_data_drive)):
            if free_gb(drive) < args.min_free_gb:
                print(f"Only {free_gb(drive):.1f} GiB free on {drive}; stopping before {case}.", flush=True)
                cleanup_images(images)
                summary(out, records)
                return
        started += 1
        run_dir = out / "runs" / case
        logs = out / "reports" / case
        logs.mkdir(exist_ok=True)
        if run_dir.exists():
            attempt = 2
            while (run_dir / f"attempt-{attempt:02d}").exists():
                attempt += 1
            entry.setdefault("previous_attempts", []).append(
                {key: entry.get(key) for key in ("status", "prepare", "agent", "success", "bom")})
            run_dir = run_dir / f"attempt-{attempt:02d}"
            logs = logs / f"attempt-{attempt:02d}"
            logs.mkdir()
        entry["run_directory"] = str(run_dir)
        try:
            print(f"Starting {case}", flush=True)
            entry["status"] = "preparing"
            summary(out, records)
            result = stage([ROOT / "setupbench_container.py", "prepare", "--scenarios", source,
                            "--instance", case, "--output", run_dir], logs / "prepare.log", 1800)
            entry["prepare"] = result
            if result["exit_code"] != 0:
                entry["status"] = "preparation_failed"
                summary(out, records)
                continue
            entry["status"] = "running"
            summary(out, records)
            result = stage([ROOT / "setupbench_codex.py", "--run", run_dir, "--model", args.model,
                            "--max-steps", args.max_steps], logs / "agent.log", 7200)
            entry["agent"] = result
            agent_file = run_dir / "codex-agent" / "result.json"
            if not agent_file.exists():
                entry["status"] = "agent_interrupted"
                summary(out, records)
                continue
            agent = load(agent_file)
            entry.update(agent_status=agent["status"], agent_seconds=agent["wall_seconds"])
            usage = agent["usage"]
            if usage["input_tokens"] is not None and usage["output_tokens"] is not None:
                entry["agent_tokens"] = usage["input_tokens"] + usage["output_tokens"]
            if agent["status"] == "model_failed":
                logs_by_step = sorted((run_dir / "codex-agent").glob("step-*/stderr.log"))
                latest = logs_by_step[-1].read_text(encoding="utf-8", errors="replace").lower() if logs_by_step else ""
                if any(marker in latest for marker in ("usage limit", "rate limit", "too many requests", "status code: 429")):
                    entry["status"] = "rate_limited"
                    summary(out, records)
                    print(f"Usage limit reached during {case}; stopping this batch.", flush=True)
                    break
            if agent["status"] == "command_timeout":
                entry["status"] = "agent_command_timed_out"
                summary(out, records)
                continue
            result = stage([ROOT / "setupbench_container.py", "verify", "--run", run_dir],
                           logs / "verify.log", 660)
            verify_path = run_dir / "verification.json"
            if not verify_path.exists():
                entry["status"] = "verification_failed"
                summary(out, records)
                continue
            entry["success"] = load(verify_path)["success"]
            result = stage([ROOT / "setupbench_evidence.py", "--run", run_dir, "--output", run_dir / "evidence"],
                           logs / "evidence.log", 180)
            if result["exit_code"] != 0:
                entry["status"] = "evidence_failed"
                summary(out, records)
                continue
            result = stage([ROOT / "evaluate.py", "run", run_dir / "evidence" / "echo-manifest.json",
                            "--output", run_dir / "evaluation", "--bom-model", args.model],
                           logs / "evaluation.log", 1800)
            evaluation = run_dir / "evaluation"
            if (evaluation / "bom.cdx.json").exists():
                shutil.copyfile(evaluation / "bom.cdx.json", out / "boms" / f"{case}.cdx.json")
                entry["bom"] = str(out / "boms" / f"{case}.cdx.json")
            if (evaluation / "model-bom.cdx.json").exists():
                shutil.copyfile(evaluation / "model-bom.cdx.json", out / "boms" / f"{case}.model.cdx.json")
            if (evaluation / "result.json").exists():
                details = load(evaluation / "result.json")
                write(logs / "result.json", details)
                entry["model_bom_status"] = details.get("model_bom", {}).get("status")
                model = details.get("model_bom", {})
                model_usage = model.get("usage", {})
                if model_usage.get("input_tokens") is not None and model_usage.get("output_tokens") is not None:
                    entry["bom_tokens"] = model_usage["input_tokens"] + model_usage["output_tokens"]
                entry["evaluation_status"] = details["status"]
            entry["status"] = "completed" if result["exit_code"] == 0 else "evaluation_failed"
            summary(out, records)
        finally:
            # Runs on success, failure, break/continue and Ctrl-C. Results are already
            # written to summary.json by this point; only then are Docker objects removed.
            entry["cleanup"] = cleanup_case(out, case, entry, run_dir, images)
            summary(out, records)
    removed, failed = cleanup_images(images)
    print(f"Started {started} case(s) this batch.", flush=True)
    print(f"Batch cleanup: {len(removed)} image(s) removed, {len(failed)} could not be removed.", flush=True)
    print(f"Results: {out / 'reports' / 'analysis.md'}", flush=True)


if __name__ == "__main__":
    main()
