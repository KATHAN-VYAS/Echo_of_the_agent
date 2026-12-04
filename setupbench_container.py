"""Prepare and assess an original SetupBench scenario in a fresh Docker container."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def run(command, **kwargs):
    return subprocess.run(command, check=True, text=True, **kwargs)


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def select_scenario(path, instance):
    with path.open(encoding="utf-8") as stream:
        matches = [json.loads(line) for line in stream if line.strip()
                   and json.loads(line).get("instance_id") == instance]
    if len(matches) != 1:
        raise ValueError(f"expected one scenario for {instance}, found {len(matches)}")
    scenario = matches[0]
    if scenario.get("task_type") not in ("dependency_resolution", "reposetup"):
        raise ValueError("expected a dependency-resolution or repository-setup scenario")
    for field in ("repo_url", "base_image", "problem_statement", "success_command"):
        if not isinstance(scenario.get(field), str) or not scenario[field]:
            raise ValueError(f"scenario is missing {field}")
    if not re.fullmatch(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?/?", scenario["repo_url"]):
        raise ValueError("scenario repository URL must be an HTTPS GitHub repository")
    revision = scenario.get("base_commit")
    if revision and not re.fullmatch(r"[a-fA-F0-9]{7,40}", revision):
        raise ValueError("invalid base commit")
    return scenario


def docker_executable():
    executable = shutil.which("docker")
    if executable:
        return executable
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        candidate = Path(os.environ["LOCALAPPDATA"]) / "Programs/DockerDesktop/resources/bin/docker.exe"
        if candidate.is_file():
            os.environ["PATH"] = str(candidate.parent) + os.pathsep + os.environ.get("PATH", "")
            return str(candidate)
    raise ValueError("Docker CLI is unavailable. Install and start a Docker-compatible runtime.")


def docker(*args, **kwargs):
    return run([docker_executable(), *map(str, args)], **kwargs)


def prepare(args):
    scenario = select_scenario(args.scenarios, args.instance)
    docker_executable()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    save(out / "scenario.json", scenario)
    metadata = {"instance_id": args.instance, "base_image": scenario["base_image"],
                "container_id": None, "status": "preparing", "resolved_commit": None}
    save(out / "environment.json", metadata)
    try:
        docker("info", stdout=subprocess.DEVNULL)
        docker("pull", scenario["base_image"])
        image = docker("image", "inspect", scenario["base_image"], capture_output=True)
        details = json.loads(image.stdout)[0]
        metadata.update(image_id=details["Id"], repo_digests=details.get("RepoDigests") or [],
                        architecture=details.get("Architecture"))
        # Resolve the repository outside the image so the benchmark starts with
        # the same packages as the original base image.
        repo = out / "repository"
        run(["git", "-c", "core.longpaths=true", "clone", "--no-checkout", scenario["repo_url"], str(repo)])
        revision = scenario.get("base_commit") or "HEAD"
        run(["git", "-C", str(repo), "-c", "core.longpaths=true", "checkout", "--detach", revision])
        changes = run(["git", "-C", str(repo), "-c", "core.longpaths=true", "-c", "core.filemode=false",
                       "status", "--porcelain", "--untracked-files=no"], capture_output=True)
        if changes.stdout.strip():
            raise ValueError("repository checkout is incomplete or modified: " + changes.stdout[:1000])
        metadata["resolved_commit"] = run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True
        ).stdout.strip()
        save(out / "environment.json", metadata)
        # The image ID freezes the pulled tag for this container.
        created = docker("create", "--workdir", "/testbed", details["Id"], "sh", "-c",
                         "while :; do sleep 3600; done", capture_output=True)
        metadata["container_id"] = created.stdout.strip()
        save(out / "environment.json", metadata)
        docker("cp", str(repo) + "/.", metadata["container_id"] + ":/testbed")
        docker("start", metadata["container_id"], stdout=subprocess.DEVNULL)
        docker("exec", metadata["container_id"], "sh", "-c",
               "test -d /testbed/.git", capture_output=True)
        metadata["status"] = "ready"
    except (subprocess.CalledProcessError, OSError, ValueError) as error:
        metadata.update(status="failed", error=str(error))
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            metadata["stderr"] = error.stderr
            print(error.stderr, file=sys.stderr)
        save(out / "environment.json", metadata)
        raise
    save(out / "environment.json", metadata)
    print(f"Prepared {args.instance} in container {metadata['container_id']}")


def execute(args):
    folder = args.run.resolve()
    metadata = json.loads((folder / "environment.json").read_text(encoding="utf-8"))
    if metadata["status"] != "ready":
        raise ValueError("environment is not ready")
    if not args.command:
        raise ValueError("supply an agent command after --")
    command = args.command[1:] if args.command[0] == "--" else args.command
    if not command:
        raise ValueError("supply an agent command after --")
    if (folder / "agent-measurement.json").exists():
        raise ValueError("this run already has an agent measurement")
    start = time.monotonic()
    started = datetime.now(timezone.utc).isoformat()
    # The command runs inside the already prepared container and inherits its terminal.
    result = subprocess.run([docker_executable(), "exec", "-i", "-w", "/testbed", metadata["container_id"], *command])
    measurement = {"started_at": started, "ended_at": datetime.now(timezone.utc).isoformat(),
                   "wall_seconds": time.monotonic() - start, "exit_code": result.returncode}
    with (folder / "agent-measurement.json").open("x", encoding="utf-8") as stream:
        json.dump(measurement, stream, indent=2)
    return result.returncode


def verify(args):
    folder = args.run.resolve()
    metadata = json.loads((folder / "environment.json").read_text(encoding="utf-8"))
    scenario = json.loads((folder / "scenario.json").read_text(encoding="utf-8"))
    if metadata["status"] != "ready":
        raise ValueError("environment is not ready")
    try:
        result = subprocess.run([docker_executable(), "exec", "-w", "/testbed", metadata["container_id"],
                                 "sh", "-c", scenario["success_command"]],
                                capture_output=True, text=True, errors="replace", timeout=args.timeout)
        output = result.stdout + result.stderr
    except subprocess.TimeoutExpired:
        with (folder / "verification.json").open("x", encoding="utf-8") as stream:
            json.dump({"success": None, "exit_code": None, "error": "verification timed out"}, stream)
        return 1
    success = (result.returncode == 0 if scenario["task_type"] == "dependency_resolution"
               else "Setup successful" in output)
    with (folder / "verification.json").open("x", encoding="utf-8") as stream:
        json.dump({"success": success, "exit_code": result.returncode, "output": output}, stream, indent=2)
    print("Setup successful" if success else "Setup failed")
    return 0 if success else 1


def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="action", required=True)
    create = commands.add_parser("prepare")
    create.add_argument("--scenarios", type=Path, required=True)
    create.add_argument("--instance", required=True)
    create.add_argument("--output", type=Path, required=True)
    agent = commands.add_parser("run")
    agent.add_argument("--run", type=Path, required=True)
    agent.add_argument("command", nargs=argparse.REMAINDER)
    check = commands.add_parser("verify")
    check.add_argument("--run", type=Path, required=True)
    check.add_argument("--timeout", type=int, default=600)
    args = p.parse_args()
    if args.action == "prepare":
        prepare(args)
        return 0
    if args.action == "run":
        return execute(args)
    return verify(args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"error: {error}")
