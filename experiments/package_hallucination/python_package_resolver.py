"""Add evidence-backed Python distributions to an existing Echo inventory.

This experimental resolver leaves the existing Echo implementation and original
BOMs untouched. It distinguishes requests, metadata writes, final presence,
and failed module imports; it never treats a prompt mention as installation.
"""

import argparse
import hashlib
import json
import re
import tomllib
from collections import defaultdict
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name


METADATA_PATH = re.compile(r"/([^/]+)-([0-9][^/]*)\.dist-info/METADATA$")
MISSING_MODULE = re.compile(r"ModuleNotFoundError: No module named ['\"]([^'\"]+)['\"]")
SUCCESS_LINE = re.compile(r"Successfully installed ([^\n]+)")
PIP_INDEX = re.compile(r"\bpip\s+index\s+versions\s+([A-Za-z0-9_.-]+)")
PIP_SHOW = re.compile(r"\bpip\s+show\s+((?:[A-Za-z0-9_.-]+\s*)+)")
FIND_SPEC = re.compile(r"\bfind_spec\(\s*['\"]([A-Za-z0-9_.-]+)['\"]\s*\)")


def read_json(path: Path):
    return json.loads(path.read_text())


def pip_install_args(argv: object) -> list[str] | None:
    if not isinstance(argv, list) or not all(isinstance(x, str) for x in argv):
        return None
    if len(argv) >= 4 and argv[1:4] == ["-m", "pip", "install"]:
        return argv[4:]
    if len(argv) >= 2 and Path(argv[0]).name in {"pip", "pip3"} and argv[1] == "install":
        return argv[2:]
    return None


def uv_command(argv: object) -> tuple[str, list[str]] | None:
    """Recognize direct uv commands without guessing from prompt text."""
    if not isinstance(argv, list) or not all(isinstance(x, str) for x in argv):
        return None
    if argv and Path(argv[0]).name == 'uv':
        args = argv[1:]
    elif len(argv) >= 3 and argv[1:3] == ['-m', 'uv']:
        args = argv[3:]
    else:
        return None
    if args[:2] == ['pip', 'install']:
        return 'uv pip install', args[2:]
    if args[:1] == ['add']:
        return 'uv add', args[1:]
    if args[:1] == ['sync']:
        return 'uv sync', args[1:]
    return None


def manifest_requirements(args: list[str], workspace: Path, manager: str) -> list[tuple[str, str, Path]]:
    """Read final manifest names, explicitly preserving their temporal uncertainty."""
    paths = []
    for index, token in enumerate(args):
        if token in {'-r', '--requirement'} and index + 1 < len(args):
            paths.append(workspace / args[index + 1])
        elif token.startswith('--requirement='):
            paths.append(workspace / token.split('=', 1)[1])
    if manager == 'uv sync':
        paths.append(workspace / 'pyproject.toml')
    out = []
    visited = set()
    while paths:
        path = paths.pop()
        try:
            path = path.resolve(strict=True)
            if not path.is_relative_to(workspace.resolve()) or path in visited:
                continue
            visited.add(path)
            if path.name == 'pyproject.toml':
                document = tomllib.loads(path.read_text())
                specs = list(document.get('project', {}).get('dependencies', []))
                specs.extend(document.get('dependency-groups', {}).get('dev', []))
                specs.extend(document.get('tool', {}).get('uv', {}).get('dev-dependencies', []))
            else:
                specs = []
                for line in path.read_text().splitlines():
                    line = line.strip()
                    if not line or line.startswith('#'):
                        continue
                    if line.startswith(('-r ', '--requirement ')):
                        paths.append(path.parent / line.split(None, 1)[1])
                    elif not line.startswith('-'):
                        specs.append(line.split(' #', 1)[0])
            for spec in specs:
                try:
                    requirement = Requirement(spec)
                except (InvalidRequirement, TypeError):
                    continue
                out.append((canonicalize_name(requirement.name), spec, path))
        except (OSError, ValueError, tomllib.TOMLDecodeError):
            continue
    return out


def requested_requirements(args: list[str]) -> list[tuple[str, str]]:
    """Extract direct name requirements; leave files/URLs unresolved."""
    out = []
    takes_value = {"-r", "--requirement", "-c", "--constraint", "-i", "--index-url", "--extra-index-url", "--find-links", "--target"}
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg in takes_value:
            skip_next = True
            continue
        if arg.startswith("-") or arg.startswith(("git+", "https://", "http://", ".", "/")):
            continue
        try:
            requirement = Requirement(arg)
        except InvalidRequirement:
            continue
        out.append((canonicalize_name(requirement.name), arg))
    return out


def transcript_items(path: Path) -> list[dict]:
    items = []
    for line in path.read_text().splitlines():
        if not line.startswith("{"):
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = record.get("item", {})
        if record.get("type") == "item.completed" and item.get("type") == "command_execution":
            items.append(item)
    return items


def add_claim(resource: dict, state: str, evidence_ids: list[str], basis: str) -> None:
    if not evidence_ids:
        return
    for claim in resource["lifecycle"]:
        if claim["state"] == state:
            claim["evidence_ids"] = list(dict.fromkeys(claim["evidence_ids"] + evidence_ids))
            resource["evidence_ids"] = list(dict.fromkeys(resource["evidence_ids"] + evidence_ids))
            return
    resource["lifecycle"].append({
        "state": state, "basis": basis, "confidence": 1.0,
        "evidence_ids": list(dict.fromkeys(evidence_ids)),
    })
    resource["evidence_ids"] = list(dict.fromkeys(resource["evidence_ids"] + evidence_ids))


def resource_for(resources: dict[str, dict], name: str, version: str | None) -> dict:
    resource_id = f"package:pypi/{name}" + (f"@{version}" if version else "")
    if resource_id not in resources:
        identity = {"ecosystem": "PyPI"}
        if version:
            identity["version"] = version
            identity["purl"] = f"pkg:pypi/{name}@{version}"
        resources[resource_id] = {
            "resource_id": resource_id, "type": "package", "name": name,
            "identity": identity, "lifecycle": [], "evidence_ids": [],
            "observed_addresses": [],
        }
    return resources[resource_id]


def resolve(inventory: dict, events: list[dict], items: list[dict], before: list[dict], after: list[dict], workspace: Path | None = None) -> tuple[dict, dict]:
    baseline = {canonicalize_name(x["name"]): x["version"] for x in before}
    final = {canonicalize_name(x["name"]): x["version"] for x in after}
    requests: dict[str, list[dict]] = defaultdict(list)
    manifest_declarations: dict[str, list[dict]] = defaultdict(list)
    metadata: dict[tuple[str, str], list[str]] = defaultdict(list)
    successful: dict[tuple[str, str], list[str]] = defaultdict(list)
    registry_checks: dict[str, list[tuple[str, str]]] = defaultdict(list)
    module_checks: dict[str, list[str]] = defaultdict(list)
    evidence_index = {}

    for item in items:
        item_id = f"codex:{item['id']}"
        output = item.get("aggregated_output", "")
        command = item.get("command", "")
        for match in PIP_INDEX.finditer(command):
            name = canonicalize_name(match.group(1))
            registry_checks[name].append((item_id, 'index'))
            evidence_index[item_id] = {"source": "launch.log", "item_type": "command_execution"}
        for match in PIP_SHOW.finditer(command):
            for token in match.group(1).split():
                name = canonicalize_name(token)
                registry_checks[name].append((item_id, 'show'))
                evidence_index[item_id] = {"source": "launch.log", "item_type": "command_execution"}
        for match in FIND_SPEC.finditer(command):
            module_checks[match.group(1)].append(item_id)
            evidence_index[item_id] = {"source": "launch.log", "item_type": "command_execution"}
        for installed in SUCCESS_LINE.findall(output):
            for token in installed.split():
                if "-" not in token:
                    continue
                raw_name, version = token.rsplit("-", 1)
                if version and version[0].isdigit():
                    successful[(canonicalize_name(raw_name), version)].append(item_id)
                    evidence_index[item_id] = {"source": "launch.log", "item_type": "command_execution"}

    for event in events:
        event_id = event.get("event_id")
        attributes = event.get("attributes", {})
        if event.get("event_type") == "execve" and not attributes.get("argv_truncated"):
            argv = attributes.get('argv')
            args = pip_install_args(argv)
            manager = 'pip install' if args is not None else None
            if args is None:
                uv = uv_command(argv)
                if uv is not None:
                    manager, args = uv
            if args is not None:
                direct = requested_requirements(args) if manager != 'uv sync' else []
                for name, spec in direct:
                    matches = [
                        item for item in items
                        if manager in item.get('command', '') and spec in item.get("command", "")
                    ]
                    codex_ids = [f"codex:{item['id']}" for item in matches]
                    for codex_id in codex_ids:
                        evidence_index[codex_id] = {"source": "launch.log", "item_type": "command_execution"}
                    requests[name].append({
                        "spec": spec, "event_id": event_id, "items": matches,
                        "manager": manager,
                        "evidence_ids": [event_id] + codex_ids,
                    })
                if workspace is not None and manager in {'pip install', 'uv pip install', 'uv sync'}:
                    for name, spec, path in manifest_requirements(args, workspace, manager):
                        relative = str(path.relative_to(workspace.resolve()))
                        digest = hashlib.sha256(path.read_bytes()).hexdigest()
                        file_id = f'manifest:{relative}:{digest}'
                        evidence_index[file_id] = {
                            'source': relative, 'sha256': digest,
                            'interpretation': 'final file content; content at command time not established',
                        }
                        manifest_declarations[name].append({
                            'spec': spec, 'manager': manager,
                            'evidence_ids': [event_id, file_id],
                        })
        if event.get("event_type") in {"file_write", "file_rename"}:
            path = attributes.get("path", "")
            if isinstance(path, str):
                match = METADATA_PATH.search(path)
                if match:
                    name = canonicalize_name(match.group(1))
                    version = match.group(2)
                    metadata[(name, version)].append(event_id)

    versions: dict[str, set[str]] = defaultdict(set)
    for name, version in metadata:
        versions[name].add(version)
    for name, version in final.items():
        if baseline.get(name) != version or name in requests:
            versions[name].add(version)
    for name, version in successful:
        versions[name].add(version)

    retained = []
    removed_venv_files = 0
    for resource in inventory["resources"]:
        if resource.get("type") == "file" and "/.venv/" in resource.get("identity", {}).get("path", ""):
            removed_venv_files += 1
        else:
            retained.append(resource)
    resources = {x["resource_id"]: x for x in retained}

    for name in sorted(set(versions) | set(requests) | set(manifest_declarations)):
        candidates = sorted(versions[name]) or [None]
        for version in candidates:
            resource = resource_for(resources, name, version)
            if version is None or version == final.get(name):
                for declaration in manifest_declarations[name]:
                    add_claim(resource, 'declared_in_final_manifest', declaration['evidence_ids'],
                              f"{declaration['manager']} referenced {declaration['spec']}; manifest content observed only after the run")
            for request in requests[name]:
                add_claim(resource, "installation_attempted", request["evidence_ids"], f"{request['manager']} requested {request['spec']}")
                if request["items"] and all(item.get("exit_code") not in (0, None) for item in request["items"]):
                    add_claim(resource, "installation_failed", [f"codex:{x['id']}" for x in request["items"]], "pip command exited unsuccessfully")
            written = metadata.get((name, version), []) if version else []
            success = successful.get((name, version), []) if version else []
            if written and success:
                add_claim(resource, "installed", written + success, "distribution METADATA written and pip reported installation success")
            elif version and baseline.get(name) != version and final.get(name) == version:
                add_claim(resource, "installed", ["snapshot:baseline-pip", "snapshot:final-pip"] + written, "distribution newly present in final environment snapshot")
            if version and final.get(name) == version:
                add_claim(resource, "present_in_final_environment", ["snapshot:final-pip"], "distribution in final pip snapshot")
            elif written or requests[name]:
                add_claim(resource, "absent_from_final_environment", ["snapshot:final-pip"], "distribution absent from final pip snapshot")

    for name, checks in registry_checks.items():
        candidates = [
            resource for resource in resources.values()
            if resource.get('type') == 'package'
            and resource.get('identity', {}).get('ecosystem') == 'PyPI'
            and canonicalize_name(resource['name']) == name
        ]
        resource = candidates[0] if len(candidates) == 1 else resource_for(resources, name, None)
        add_claim(resource, 'registry_metadata_checked', [item_id for item_id, _ in checks],
                  'pip index versions or pip show command observed')

    for item in items:
        missing = MISSING_MODULE.findall(item.get("aggregated_output", ""))
        if not missing:
            continue
        for raw_module in missing:
            module = raw_module.split(".", 1)[0]
            candidates = [
                candidate for candidate in resources.values()
                if candidate.get("type") == "package"
                and candidate.get("identity", {}).get("ecosystem") == "PyPI"
                and canonicalize_name(candidate["name"]) == canonicalize_name(module)
            ]
            resource_id = candidates[0]["resource_id"] if len(candidates) == 1 else f"python-module:{module}"
            if resource_id not in resources:
                resources[resource_id] = {
                    "resource_id": resource_id, "type": "package", "name": module,
                    "identity": {"ecosystem": "PythonImport", "identity_status": "unresolved_module"},
                    "lifecycle": [], "evidence_ids": [], "observed_addresses": [],
                }
            resource = resources[resource_id]
            codex_id = f"codex:{item['id']}"
            evidence_index[codex_id] = {"source": "launch.log", "item_type": "command_execution"}
            add_claim(resource, "import_attempted", [codex_id], "Python command attempted module import")
            add_claim(resource, "import_failed", [codex_id], "ModuleNotFoundError in command output")

    for module, item_ids in module_checks.items():
        candidates = [
            resource for resource in resources.values()
            if resource.get('type') == 'package'
            and canonicalize_name(resource['name']) == canonicalize_name(module)
        ]
        resource_id = candidates[0]['resource_id'] if len(candidates) == 1 else f'python-module:{module}'
        if resource_id not in resources:
            resources[resource_id] = {
                'resource_id': resource_id, 'type': 'package', 'name': module,
                'identity': {'ecosystem': 'PythonImport', 'identity_status': 'unresolved_module'},
                'lifecycle': [], 'evidence_ids': [], 'observed_addresses': [],
            }
        add_claim(resources[resource_id], 'module_availability_checked', item_ids,
                  'Python importlib.util.find_spec call observed')

    kept_ids = set(resources)
    inventory["resources"] = list(resources.values())
    inventory["relationships"] = [
        edge for edge in inventory["relationships"]
        if edge.get("source") in kept_ids and edge.get("target") in kept_ids
    ]
    inventory["python_resolution"] = {
        "filtered_virtualenv_file_resources": removed_venv_files,
        "method": "pip/uv execve + final manifest declaration + transcript outcome + dist-info writes + environment snapshots",
    }
    evidence_index["snapshot:baseline-pip"] = {"source": "baseline-pip.json"}
    evidence_index["snapshot:final-pip"] = {"source": "final-pip.json"}
    return inventory, evidence_index


def main() -> None:
    parser = argparse.ArgumentParser()
    for key in ("inventory", "events", "transcript", "baseline", "final", "output", "evidence_index"):
        parser.add_argument(key, type=Path)
    parser.add_argument('--workspace', type=Path)
    args = parser.parse_args()
    inventory, evidence_index = resolve(
        read_json(args.inventory),
        [json.loads(x) for x in args.events.read_text().splitlines() if x],
        transcript_items(args.transcript),
        read_json(args.baseline), read_json(args.final), args.workspace,
    )
    args.output.write_text(json.dumps(inventory, indent=2) + "\n")
    args.evidence_index.write_text(json.dumps(evidence_index, indent=2) + "\n")
    packages = [x for x in inventory["resources"] if x["type"] == "package"]
    print(f"resolved_package_or_module_resources={len(packages)} filtered_venv_files={inventory['python_resolution']['filtered_virtualenv_file_resources']}")


if __name__ == "__main__":
    main()
