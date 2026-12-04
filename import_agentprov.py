import argparse
import json
import subprocess
import sys
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any

FILTERED_EVENT_TYPES = (
    "execve",
    "dns_query",
    "network_connect",
    "tls_write",
    "file_open",
    "file_write",
    "file_rename",
)


def run_json(command: list[str]) -> dict[str, Any]:
    completed = subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
    )
    value = json.loads(completed.stdout)
    if not isinstance(value, dict):
        raise ValueError("AgentProvenance returned a non-object JSON value")
    return value


def keep_file_event(
    event: dict[str, Any],
    workspace: Path | None,
    cargo_home: Path | None,
) -> bool:
    """Keep task source files and package-manager cache evidence, not build noise."""
    payload = event.get("payload", "")
    if not isinstance(payload, str):
        payload = json.dumps(payload, ensure_ascii=False)
    if "/.cargo/registry/cache/" in payload or "/.cargo/registry/src/" in payload:
        return True
    if cargo_home is not None:
        cargo_registry = (cargo_home / "registry").as_posix()
        if (
            f"{cargo_registry}/cache/" in payload
            or f"{cargo_registry}/src/" in payload
        ):
            return True
    if workspace is None:
        return False
    workspace_text = workspace.as_posix()
    if f"{workspace_text}/" not in payload:
        return False
    noisy_fragments = (
        f"{workspace_text}/.git/",
        f"{workspace_text}/./.git/",
        f"{workspace_text}/target/",
        f"{workspace_text}/./target/",
    )
    return not any(fragment in payload for fragment in noisy_fragments)


def read_lock_packages(lock_path: Path) -> list[dict[str, Any]]:
    document = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    packages = document.get("package")
    if not isinstance(packages, list) or not all(
        isinstance(p, dict) and isinstance(p.get("name"), str) and p["name"]
        and isinstance(p.get("version"), str) and p["version"]
        and ("source" not in p or isinstance(p["source"], str) and p["source"])
        for p in packages
    ):
        raise ValueError(f"Invalid Cargo package list in {lock_path}")
    return packages


def cargo_lock_packages(workspace: Path | None) -> list[dict[str, Any]]:
    if workspace is None or not (workspace / "Cargo.lock").is_file():
        return []
    return read_lock_packages(workspace / "Cargo.lock")


def filtered_context(
    agentprov_bin: str,
    data_dir: str,
    run_id: str,
    workspace: Path | None,
    cargo_home: Path | None,
) -> dict[str, Any]:
    """Page through high-value telemetry without constructing signal context."""
    events: list[dict[str, Any]] = []
    audit = {}
    base = [agentprov_bin, "--data-dir", data_dir, "telemetry", "list"]

    for event_type in FILTERED_EVENT_TYPES:
        cursor = ""
        seen_cursors = set()
        counts = Counter(pages=0, received=0, filtered=0, malformed=0, imported=0)
        while True:
            command = base + [
                "--run",
                run_id,
                "--type",
                event_type,
                "--limit",
                "100",
                "--json",
            ]
            if cursor:
                command.extend(["--cursor", cursor])
            page = run_json(command)
            page_events = page.get("events")
            if "events" in page and page_events is None and not page.get("has_more"):
                page_events = []
            if not isinstance(page_events, list):
                raise ValueError("AgentProvenance telemetry page has no event list")
            counts["pages"] += 1
            counts["received"] += len(page_events)
            for event in page_events:
                if (not isinstance(event, dict) or event.get("event_type") != event_type
                        or not isinstance(event.get("id"), str) or not event["id"]):
                    counts["malformed"] += 1
                    continue
                if event_type.startswith("file_") and not keep_file_event(
                    event, workspace, cargo_home
                ):
                    counts["filtered"] += 1
                    continue
                events.append(event)
                counts["imported"] += 1
            if not page.get("has_more"):
                break
            cursor = page.get("next_cursor", "")
            if not isinstance(cursor, str) or not cursor:
                raise ValueError("Telemetry pagination stopped without a cursor")
            if cursor in seen_cursors:
                raise ValueError("Repeated AgentProvenance pagination cursor")
            seen_cursors.add(cursor)
        audit[event_type] = dict(counts)

    lock_path = workspace / "Cargo.lock" if workspace else None
    lock_present = lock_path is not None and lock_path.is_file()
    return {
        "run_id": run_id,
        "runtime_events": events,
        "file_changes": [],
        "cargo_lock_packages": read_lock_packages(lock_path) if lock_present else [],
        "cargo_lock_status": "present" if lock_present else "unavailable",
        "export": {
            "mode": "filtered_paginated",
            "event_types": list(FILTERED_EVENT_TYPES),
            "counts_by_type": audit,
            "workspace": str(workspace.resolve()) if workspace else None,
            "cargo_home": str(cargo_home.resolve()) if cargo_home else None,
        },
    }


def main():
    parser = argparse.ArgumentParser(
        description="Export one AgentProvenance run as JSON."
    )
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--data-dir")
    parser.add_argument("--agentprov-bin")
    parser.add_argument("--input-context", type=Path, help="Replay an exported context")
    parser.add_argument("--final-lock", type=Path, help="Final Cargo.lock for this run")
    parser.add_argument(
        "--mode",
        choices=("full", "filtered"),
        default="full",
        help="full uses signal context; filtered pages high-value telemetry",
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        help="retain file evidence only for this workspace and Cargo caches",
    )
    parser.add_argument(
        "--cargo-home",
        type=Path,
        help="retain registry evidence from an isolated Cargo home",
    )
    args = parser.parse_args()

    if args.input_context:
        payload = json.loads(args.input_context.read_text(encoding="utf-8-sig"))
    elif not (args.agentprov_bin and args.data_dir):
        parser.error("live import requires --agentprov-bin and --data-dir")
    elif args.mode == "filtered":
        payload = filtered_context(
            args.agentprov_bin,
            args.data_dir,
            args.run_id,
            args.workspace.resolve() if args.workspace else None,
            args.cargo_home.resolve() if args.cargo_home else None,
        )
    else:
        from agentprov import Client

        client = Client(
            binary=args.agentprov_bin,
            data_dir=Path(args.data_dir),
        )
        context = client.eval_context(args.run_id)
        payload = context.raw if hasattr(context, "raw") else context

    if not isinstance(payload, dict) or payload.get("run_id") != args.run_id:
        raise ValueError("context run_id does not match the requested run")
    if args.final_lock:
        packages = read_lock_packages(args.final_lock)
        existing = payload.get("cargo_lock_packages")
        if existing or payload.get("cargo_lock_status") == "present":
            # Preserve imported claims so independent reconciliation can detect
            # disagreements. A partial legacy list cannot establish absence.
            def identities(entries):
                return sorted((p["name"], p["version"], p.get("source", "")) for p in entries)

            if identities(existing or []) == identities(packages):
                payload["cargo_lock_status"] = "present"
            else:
                payload["cargo_lock_status"] = "conflicting"
        else:
            payload["cargo_lock_packages"] = packages
            payload["cargo_lock_status"] = "present"

    json.dump(
        payload,
        sys.stdout,
        indent=2,
        ensure_ascii=False,
    )
    print()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
