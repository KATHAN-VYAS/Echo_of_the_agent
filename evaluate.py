"""Record a workload, evaluate an Echo experiment manifest, or compare repeated runs."""

import argparse
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from threading import Event, Thread
from datetime import datetime, timezone
from pathlib import Path

from evaluation_checks import (
    check, export_check, import_checks, inventory_checks, normalization_check, python_evidence_checks, reconcile, schema_check, write_review,
)
from evaluation_report import GROUP_FIELDS, write_report
from normalize_agentprov import unpack_payload


ROOT = Path(__file__).resolve().parent
STAGES = ("import", "normalization", "inventory", "export")
ARTIFACTS = ("agentprov-context.json", "normalized-events.jsonl", "resource-inventory.json", "bom.cdx.json")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def now():
    return datetime.now(timezone.utc).isoformat()


def measure(command, *, cwd=None, stdout=None, stderr=None):
    """On Linux, wait4 measures this child and reaped descendants, excluding external daemons."""
    linux = sys.platform.startswith("linux") and hasattr(os, "wait4")
    result = dict(started_at=now(), cpu_seconds=None, peak_rss_bytes=None, exit_code=None,
                  resource_method="linux_wait4" if linux else "unavailable")
    start = time.perf_counter()
    try:
        with subprocess.Popen(command, cwd=cwd, stdout=stdout, stderr=stderr) as child:
            try:
                if linux:
                    _, status, usage = os.wait4(child.pid, 0)
                    child.returncode = os.waitstatus_to_exitcode(status)
                    result.update(cpu_seconds=usage.ru_utime + usage.ru_stime,
                                  peak_rss_bytes=usage.ru_maxrss * 1024)
                else:
                    child.wait()
                result["status"] = "success" if child.returncode == 0 else "failed"
                if child.returncode in (-signal.SIGINT, -signal.SIGTERM):
                    result["status"] = "interrupted"
            except KeyboardInterrupt:
                child.kill()
                child.wait()
                result["status"] = "interrupted"
            result["exit_code"] = child.returncode
    except OSError as error:
        result.update(status="failed", error=str(error))
    result.update(wall_seconds=time.perf_counter() - start, ended_at=now())
    return result


def record(args):
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        raise ValueError("supply the workload command after --")
    with args.output.open("x", encoding="utf-8") as stream:
        try:
            measurement = (measure_cgroup(command, args.cwd, args.cgroup) if args.cgroup
                           else measure(command, cwd=args.cwd))
        except (OSError, ValueError) as error:
            measurement = {"status": "failed", "error": str(error), "exit_code": None}
            print(error, file=sys.stderr)
        json.dump(dict(measurement, run_id=args.run_id), stream, indent=2)
        stream.write("\n")
    return 0 if measurement["status"] == "success" else 1


def measure_cgroup(command, cwd, group):
    """Sample an operator-selected cgroup v2 containing the dedicated trial processes."""
    def memory_bytes():
        return int((group / "memory.current").read_text())

    def cpu_usec():
        stats = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
        if "usage_usec" not in stats:
            raise ValueError("cgroup cpu.stat is missing usage_usec")
        return int(stats["usage_usec"])

    start_cpu = cpu_usec()
    peak = memory_bytes()
    done = Event()
    errors = []

    def sample():
        nonlocal peak
        try:
            while not done.wait(0.05):
                peak = max(peak, memory_bytes())
        except (OSError, ValueError) as error:
            errors.append(str(error))

    thread = Thread(target=sample, daemon=True)
    thread.start()
    try:
        result = measure(command, cwd=cwd)
    finally:
        done.set()
        thread.join()
    result["cgroup"] = {"path": str(group), "method": "cgroup_v2_50ms",
                        "cpu_seconds": None, "sampled_peak_memory_bytes": None}
    try:
        cpu_delta = cpu_usec() - start_cpu
        peak = max(peak, memory_bytes())
        if cpu_delta < 0:
            raise ValueError("cgroup CPU counter was reset during the trial")
        if not errors:
            result["cgroup"].update(cpu_seconds=cpu_delta / 1_000_000, sampled_peak_memory_bytes=peak)
    except (OSError, ValueError) as error:
        errors.append(str(error))
    if errors:
        result["cgroup"]["measurement_error"] = errors[0]
    return result


def manifest_data(path):
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError("the manifest must be an object")
    for key in ("run_id", *GROUP_FIELDS):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(f"manifest requires a non-empty {key}")
    choices = {
        "condition": ("baseline", "echo"), "monitoring_status": ("on", "off", "unknown"),
        "task_status": ("success", "failed", "interrupted", "unknown"),
        "workload_kind": ("agent", "scripted"),
    }
    for key, options in choices.items():
        if data.get(key) not in options:
            raise ValueError(f"{key} must be one of {options}")
    if "capture_run_id" in data and not (isinstance(data["capture_run_id"], str) and data["capture_run_id"].strip()):
        raise ValueError("capture_run_id must be a non-empty string")
    for key in ("agent_metrics", "context", "final_lock"):
        if key in data and not isinstance(data[key], str):
            raise ValueError(f"{key} must be a path")
    evidence = data.get("evidence_files", {})
    if not isinstance(evidence, dict) or not all(isinstance(v, str) for v in evidence.values()):
        raise ValueError("evidence_files must map source labels to paths")
    for key, fields in (("expected_claims", ("resource_id", "state", "evidence_id")),
                        ("expected_events", ("event_type",))):
        if not isinstance(data.get(key, []), list):
            raise ValueError(f"{key} must be a list")
        for item in data.get(key, []):
            if (not isinstance(item, dict) or not all(isinstance(item.get(f), str) for f in fields)
                    or not isinstance(item.get("attributes", {}), dict)):
                raise ValueError(f"invalid {key} entry")
    usage = data.get("usage", {})
    if not isinstance(usage, dict):
        raise ValueError("usage must be an object")
    for key in ("input_tokens", "cached_input_tokens", "output_tokens", "tool_calls"):
        value = usage.get(key)
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f"usage.{key} must be a non-negative integer or null")
    return data


def agent_measurement(path, run_id):
    metrics = read_json(path)
    if metrics.get("run_id") != run_id:
        raise ValueError("agent metrics belong to another run")
    for field in ("wall_seconds", "cpu_seconds", "peak_rss_bytes"):
        value = metrics.get(field)
        if value is not None and (type(value) not in (float, int) or not math.isfinite(value) or value < 0):
            raise ValueError(f"invalid agent measurement {field}")
    if metrics.get("status") not in ("success", "failed", "interrupted"):
        raise ValueError("agent metrics require a command status")
    if (any(metrics.get(f) is not None for f in ("cpu_seconds", "peak_rss_bytes"))
            and not metrics.get("resource_method")):
        raise ValueError("CPU and RSS measurements require a resource_method")
    if "cgroup" in metrics:
        group = metrics["cgroup"]
        if not isinstance(group, dict) or group.get("method") != "cgroup_v2_50ms":
            raise ValueError("unrecognized cgroup measurement method")
        for key in ("cpu_seconds", "sampled_peak_memory_bytes"):
            value = group.get(key)
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
                raise ValueError(f"invalid cgroup measurement {key}")
    return metrics


def pipeline(args, manifest, inputs, output, result):
    paths = [output / name for name in ARTIFACTS]
    importer = [sys.executable, str(ROOT / "import_agentprov.py"), "--run-id", result["capture_run_id"]]
    context = inputs.get("context")
    if context is not None:
        importer.extend(["--input-context", str(context)])
    else:
        importer.extend(["--mode", "filtered", "--data-dir", str(args.data_dir.resolve()),
                         "--agentprov-bin", args.agentprov_bin])
        for flag in ("workspace", "cargo_home"):
            value = getattr(args, flag)
            if value:
                importer.extend(["--" + flag.replace("_", "-"), str(value.resolve())])
    lock = inputs.get("final_lock")
    snapshot = None
    if lock and lock.is_file():
        snapshot = output / "Cargo.lock"
        shutil.copyfile(lock, snapshot)
        result["storage_bytes"]["Cargo.lock"] = snapshot.stat().st_size
        importer.extend(["--final-lock", str(snapshot)])
    result["checks"].append(check("collection", "final Cargo.lock available",
                                  True if snapshot else (False if lock else None),
                                  str(lock) if lock else None))
    commands = [importer] + [
        [sys.executable, str(ROOT / script), str(paths[i]), str(paths[i + 1])]
        for i, script in enumerate(("normalize_agentprov.py", "build_inventory.py", "export_cyclonedx.py"))
    ]
    for name, command, artifact in zip(STAGES, commands, paths):
        log = output / f"{name}.stderr"
        with log.open("wb") as errors:
            if name == "import":
                with artifact.open("wb") as stream:
                    measurement = measure(command, stdout=stream, stderr=errors)
            else:
                measurement = measure(command, stdout=subprocess.DEVNULL, stderr=errors)
        result["stages"][name] = measurement
        if measurement["status"] != "success":
            result["checks"].append(check(name, "stage completed", False,
                                         measurement.get("error") or log.name))
            break
        result["storage_bytes"][artifact.name] = artifact.stat().st_size

    # Evaluation and review time is outside all four measured processing stages.
    checks = result["checks"]
    succeeded = {s for s, m in result["stages"].items() if m["status"] == "success"}
    if "import" in succeeded:
        imported = read_json(paths[0])
        checks.extend(import_checks(imported, read_json(context) if context else None))
        expected = manifest.get("expected_events", [])
        runtime = imported.get("runtime_events", [])
        misses = []
        for item in expected:
            if not any(isinstance(event, dict) and event.get("event_type") == item["event_type"]
                       and all(unpack_payload(event)[0].get(k) == v for k, v in item.get("attributes", {}).items())
                       for event in runtime):
                misses.append(item)
        checks.append(check("collection", "imported runtime or transcript records present", bool(runtime), len(runtime)))
        checks.append(check("collection", "controlled actions observed", not misses if expected else None, misses))
        if imported.get("cargo_lock_status") == "conflicting":
            checks.append(check("import", "embedded lock agrees with supplied lock", False, "conflicting package entries"))
    if "normalization" in succeeded:
        with paths[1].open(encoding="utf-8") as stream:
            events = [json.loads(line) for line in stream if line.strip()]
        checks.append(normalization_check(imported, events))
    if "inventory" in succeeded:
        inventory = read_json(paths[2])
        checks.extend(inventory_checks(inventory, events, manifest.get("expected_claims", [])))
        evidence_paths = manifest.get("evidence_files", {})
        if "python_final_snapshot" in evidence_paths and "command_transcript" in evidence_paths:
            base = args.manifest.resolve().parent
            checks.extend(python_evidence_checks(
                events, (base / evidence_paths["command_transcript"]).resolve(),
                (base / evidence_paths["python_final_snapshot"]).resolve(),
                (base / evidence_paths["lockfile_observations"]).resolve() if "lockfile_observations" in evidence_paths else None))
        result["visibility"], comparison, candidates = reconcile(inventory, snapshot)
        checks.append(comparison)
        for group in candidates.values():
            for row in group:
                row["run_id"] = manifest["run_id"]
        result["review_sample"] = write_review(output / "review.csv", candidates, args.sample_size)
    if "export" in succeeded:
        bom = read_json(paths[3])
        checks.append(export_check(inventory, bom))
        checks.append(schema_check(bom))
        if args.bom_model:
            from model_bom import generate
            model_result = generate(output, events, inventory, args.bom_model, args.bom_package)
            result["model_bom"] = model_result
            usage = model_result["usage"]
            result["processing_tokens"] = (usage["input_tokens"] + usage["output_tokens"]
                                           if None not in (usage["input_tokens"], usage["output_tokens"]) else None)
            checks.append(check("model generation", "model BOM schema, identities, lifecycle and evidence",
                                model_result["status"] == "pass", model_result["status"]))


def evaluate(args):
    manifest_path = args.manifest.resolve()
    manifest = manifest_data(manifest_path)
    inputs = {key: (manifest_path.parent / manifest[key]).resolve()
              for key in ("agent_metrics", "context", "final_lock") if manifest.get(key)}
    echo = manifest["condition"] == "echo"
    if args.bom_model and not echo:
        raise ValueError("--bom-model requires an Echo run")
    if args.bom_package and not args.bom_model:
        raise ValueError("--bom-package requires --bom-model")
    live = args.data_dir is not None
    if live and (not echo or "context" in inputs):
        raise ValueError("use --data-dir only for a live Echo import without a saved context")
    if live and "final_lock" not in inputs and args.workspace:
        inputs["final_lock"] = args.workspace.resolve() / "Cargo.lock"
    if args.sample_size < 0:
        raise ValueError("sample size must be non-negative")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    save_json(output / "manifest.json", manifest)
    result = {
        "schema_version": "echo.evaluation/v1", "run_id": manifest["run_id"],
        **{k: manifest[k] for k in (*GROUP_FIELDS, "condition", "monitoring_status", "task_status")},
        "input_manifest": str(manifest_path), "started_at": now(), "agent": None, "stages": {},
        "import_mode": ("live" if live else "replay" if "context" in inputs else "unavailable") if echo else None,
        "capture_run_id": manifest.get("capture_run_id", manifest["run_id"]) if echo else None,
        "monitoring_scope": manifest.get("monitoring_scope"),
        "storage_bytes": {}, "checks": [], "visibility": None, "review_sample": [],
        "usage": {k: manifest.get("usage", {}).get(k) for k in ("input_tokens", "cached_input_tokens", "output_tokens", "tool_calls")},
        "requested_bom_model": args.bom_model, "model_package_scope": args.bom_package,
        "processing_tokens": None if args.bom_model else 0,
    }
    checks = result["checks"]
    sensor = manifest["monitoring_status"]
    checks.append(check("collection", "declared monitoring condition",
                        None if sensor == "unknown" else sensor == ("on" if echo else "off"), sensor))
    evidence = {k: (manifest_path.parent / v).resolve() for k, v in manifest.get("evidence_files", {}).items()}
    if echo and "context" in inputs:
        evidence["input_context"] = inputs["context"]
    for label, path in evidence.items():
        size = path.stat().st_size if path.is_file() else None
        checks.append(check("collection", f"evidence file {label}", bool(size), str(path)))
        result["storage_bytes"][f"evidence/{label}"] = size
    if "agent_metrics" in inputs:
        try:
            result["agent"] = agent_measurement(inputs["agent_metrics"], manifest["run_id"])
        except (OSError, ValueError, TypeError, AttributeError) as error:
            checks.append(check("measurement", "agent metrics", False, str(error)))
    if echo and not live and "context" not in inputs:
        checks.append(check("collection", "Echo evidence available", False, "no context or live store supplied"))
    elif echo:
        try:
            pipeline(args, manifest, inputs, output, result)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            checks.append(check("evaluation", "process supplied evidence", False, str(error)))
        except KeyboardInterrupt:
            checks.append(check("evaluation", "processing completed", False, "interrupted"))
    result["ended_at"] = now()
    result["status"] = "failed" if any(c["status"] == "fail" for c in checks) else "completed"
    save_json(output / "result.json", result)
    print(f"{manifest['run_id']} {result['status']} -> {output / 'result.json'}")
    return int(result["status"] == "failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    recorder = commands.add_parser("record", help="measure one explicit workload command")
    recorder.add_argument("--run-id", required=True)
    recorder.add_argument("--output", type=Path, required=True)
    recorder.add_argument("--cwd", type=Path, default=Path.cwd())
    recorder.add_argument("--cgroup", type=Path, help="dedicated cgroup v2 containing workload and sensor")
    recorder.add_argument("command", nargs=argparse.REMAINDER)
    run = commands.add_parser("run", help="evaluate one run manifest into a new directory")
    run.add_argument("manifest", type=Path)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--sample-size", type=int, default=5, help="maximum claims per review group")
    run.add_argument("--bom-model", help="run a real Codex generation after deterministic export")
    run.add_argument("--bom-package", action="append", default=[], help="include runtime resources plus named lockfile packages in model scope")
    run.add_argument("--data-dir", type=Path, help="AgentProvenance store for live filtered import")
    run.add_argument("--agentprov-bin", default="agentprov")
    run.add_argument("--workspace", type=Path, help="completed workspace for live import")
    run.add_argument("--cargo-home", type=Path, help="isolated Cargo home for live import")
    report = commands.add_parser("report", help="compare individual runs and condition medians")
    report.add_argument("results", type=Path, nargs="+", help="run directories or result.json paths")
    report.add_argument("--output", type=Path, required=True, help="directory for comparison.json and report.md")
    args = parser.parse_args()
    if args.action == "record":
        return record(args)
    if args.action == "run":
        return evaluate(args)
    write_report(args.results, args.output)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError) as error:
        raise SystemExit(f"error: {error}")
