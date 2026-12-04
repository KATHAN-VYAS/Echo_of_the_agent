"""Convert a completed SetupBench Codex run into an Echo evaluation manifest."""
import argparse
import hashlib
import json
import re
import shlex
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from setupbench_container import docker_executable, save
from package_evidence import LOCK_NAMES, initial_lockfiles, parse_lock


def observed(commands):
    observations = []
    for index, item in enumerate(commands, 1):
        command = item.get("command")
        if not command:
            continue
        try:
            tokens = shlex.split(command, posix=True)
        except ValueError:
            tokens = []
        for name in ("apt-get", "apt", "python", "python3", "pip", "pip3", "pytest", "npm", "npx", "yarn", "pnpm", "cargo", "rustc", "bundle", "bundler", "gem", "go", "mvn", "gradle", "dotnet", "composer"):
            if name in tokens:
                observations.append({"kind": "tool", "name": name, "state": "requested",
                                     "basis": f"Tool named in shell command {index}", "command_id": f"command-{index}"})
        output = item.get("stdout", "")
        if not isinstance(output, str):
            continue
        for name, version in re.findall(r"(?m)^Setting up ([a-zA-Z0-9+.-]+)(?::[a-z0-9]+)? \(([^ )]+)\)", output):
            observations.append({"kind": "package", "ecosystem": "Debian", "name": name,
                                 "version": version, "state": "installation_reported",
                                 "basis": f"Package manager output in command {index}", "command_id": f"command-{index}"})
        for line in re.findall(r"(?m)^Successfully installed (.+)$", output):
            for package in line.split():
                match = re.fullmatch(r"(.+)-(\d[^\s]*)", package)
                if match:
                    observations.append({"kind": "package", "ecosystem": "PyPI", "name": match[1],
                                         "version": match[2], "state": "installation_reported",
                                         "basis": f"pip output in command {index}", "command_id": f"command-{index}"})
    return observations


def collect_final_locks(container):
    observations, problems = [], []
    command = ['find', '/testbed', '-type', 'f', '(', *sum((['-name', n, '-o'] for n in LOCK_NAMES), [])[:-1], ')', '-not', '-path', '*/node_modules/*', '-not', '-path', '*/.git/*', '-not', '-path', '*/target/*', '-not', '-path', '*/vendor/*']
    try:
        listing = subprocess.run([docker_executable(), 'exec', container, *command], capture_output=True, text=True, timeout=60)
        if listing.returncode: return [], ['Final lockfile listing failed: '+listing.stderr[:500]]
        for path in listing.stdout.splitlines()[:1000]:
            name = path.rsplit('/',1)[-1]
            result = subprocess.run([docker_executable(), 'exec', container, 'sh', '-c', 'test "$(wc -c < "$1")" -le 20000000 && cat "$1"', 'sh', path], capture_output=True, timeout=30)
            if result.returncode: problems.append(f'{path}: unable to read or too large'); continue
            try: observations.extend(parse_lock(name,result.stdout.decode('utf-8'), 'final',path))
            except (ValueError, UnicodeError, TypeError) as e: problems.append(f'{path}: {e}')
    except (OSError, subprocess.SubprocessError) as e: problems.append(str(e))
    return observations, problems


def collect_final(container):
    script = (
        "import json,importlib.metadata as m; "
        "print(json.dumps([{'name':d.metadata.get('Name'),'version':d.version} "
        "for d in m.distributions() if d.metadata.get('Name') and d.version]))"
    )
    result = subprocess.run([docker_executable(), "exec", container, "python3", "-c", script],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        return {"status": "unavailable", "error": result.stderr.strip(), "packages": []}
    try:
        packages = json.loads(result.stdout)
        if not isinstance(packages, list):
            raise ValueError("expected a package list")
    except ValueError as error:
        return {"status": "unavailable", "error": str(error), "packages": []}
    return {"status": "available", "packages": packages,
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "method": "python3 importlib.metadata.distributions"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="new directory for derived inputs")
    args = parser.parse_args()
    root = args.run.resolve()
    metadata = json.loads((root / "environment.json").read_text(encoding="utf-8"))
    scenario = json.loads((root / "scenario.json").read_text(encoding="utf-8"))
    agent = json.loads((root / "codex-agent/result.json").read_text(encoding="utf-8"))
    commands = json.loads((root / "codex-agent/commands.json").read_text(encoding="utf-8"))
    verification = json.loads((root / "verification.json").read_text(encoding="utf-8"))
    destination = args.output.resolve() if args.output else root
    destination.mkdir(parents=True, exist_ok=args.output is None)
    context = destination / "echo-context.json"
    manifest = destination / "echo-manifest.json"
    metrics = destination / "echo-agent-metrics.json"
    if any(p.exists() for p in (context, manifest, metrics)):
        raise ValueError("Echo inputs already exist")
    events = []
    for i, item in enumerate(commands, 1):
        if "command" not in item:
            continue
        events.append({"id": f"command-{i}", "run_id": metadata["instance_id"],
                       "event_type": "agent_tool_call", "source": "codex_exec_jsonl",
                       "payload": {"payload": {"raw": {"tool": "container_shell",
                       "command": item["command"], "exit_code": item.get("exit_code")}}}})
    observations = observed(commands)
    initial, initial_errors = initial_lockfiles(root / 'repository')
    final, final_errors = collect_final_locks(metadata['container_id'])
    lock_observations = initial + final
    save(destination / 'lockfile-observations.json', {'observations': lock_observations, 'errors': initial_errors + final_errors, 'scope': 'Recognized lockfiles only; lockfile presence does not prove installation or execution'})
    observations.extend(lock_observations)
    snapshot = collect_final(metadata["container_id"])
    save(destination / "python-final-snapshot.json", snapshot)
    if snapshot["status"] == "available":
        for package in snapshot["packages"]:
            if isinstance(package, dict) and isinstance(package.get("name"), str) and isinstance(package.get("version"), str):
                observations.append({"kind": "package", "ecosystem": "PyPI", "name": package["name"],
                                     "version": package["version"], "state": "present_in_final_environment",
                                     "basis": "Post-run Python distribution metadata snapshot"})
    for index, observation in enumerate(observations, 1):
        events.append({"id": f"observation-{index}", "run_id": metadata["instance_id"],
                       "event_type": "transcript_observation", "source": "setupbench_evidence",
                       "payload": {"payload": {"raw": observation}}})
    save(context, {"run_id": metadata["instance_id"], "runtime_events": events,
                   "file_changes": [], "cargo_lock_packages": []})
    save(metrics, {"run_id": metadata["instance_id"], "status": "success" if agent["status"] == "agent_completed" else "failed",
                   "wall_seconds": agent["wall_seconds"], "cpu_seconds": None, "peak_rss_bytes": None,
                   "resource_method": "unavailable", "started_at": agent["started_at"], "ended_at": agent["ended_at"]})
    save(manifest, {
        "run_id": metadata["instance_id"], "task_id": metadata["instance_id"], "condition": "echo",
        "workload_kind": "agent", "prompt_ref": hashlib.sha256(scenario["problem_statement"].encode()).hexdigest(),
        "workspace_id": metadata["resolved_commit"], "environment_id": metadata["image_id"],
        "agent_config": "codex-host-command-protocol", "model": agent["model"],
        "cache_policy": "fresh-container", "task_status": ("unknown" if verification["success"] is None
                                                               else "success" if verification["success"] else "failed"),
        "monitoring_status": "on", "agent_metrics": metrics.name, "context": context.name,
        "usage": agent["usage"], "evidence_files": {"command_transcript": str(root / "codex-agent/commands.json"),
                                                       "lockfile_observations": str(destination / "lockfile-observations.json"),
                                                       "python_final_snapshot": str(destination / "python-final-snapshot.json")},
        "monitoring_scope": "Codex command transcript and post-run Python metadata snapshot; no AgentProvenance telemetry",
    })
    print(f"Wrote {manifest}")


if __name__ == "__main__":
    main()
