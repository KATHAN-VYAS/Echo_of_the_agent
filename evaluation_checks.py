"""Stage checks and Cargo visibility measurements for an Echo evaluation run."""

import csv
import hashlib
import json
import tomllib
from collections import Counter, defaultdict
from pathlib import Path

from import_agentprov import FILTERED_EVENT_TYPES
from normalize_agentprov import SCHEMA_VERSION


def check(stage, name, passed, detail):
    status = "unavailable" if passed is None else ("pass" if passed else "fail")
    return {"stage": stage, "name": name, "status": status, "detail": detail}


def runtime_counts(context):
    rows = context.get("runtime_events", [])
    return dict(Counter(row.get("event_type") or "(missing)"
                        for row in rows if isinstance(row, dict)))


def import_checks(context, source_context):
    counts = runtime_counts(context)
    mixed = [e.get("id") for e in context.get("runtime_events", [])
             if isinstance(e, dict) and e.get("run_id") not in (None, context["run_id"])]
    results = [check("import", "event run identifiers agree with context", not mixed, mixed)]
    if source_context is not None:
        # Lock entries can be enriched at import. Raw telemetry and diffs must survive.
        same = all(context.get(key, []) == source_context.get(key, [])
                   for key in ("runtime_events", "file_changes"))
        results.append(check("import", "replay preserves supplied records", same, counts))
    audit = context.get("export", {}).get("counts_by_type")
    consistent = None
    if audit is not None:
        consistent = set(audit) == set(FILTERED_EVENT_TYPES) and all(
            row["pages"] >= 1 and row["malformed"] == 0
            and row["received"] == row["filtered"] + row["malformed"] + row["imported"]
            and row["imported"] == counts.get(kind, 0)
            for kind, row in audit.items()
        ) and not (counts.keys() - audit.keys())
    results.append(check("import", "upstream pagination and event accounting", consistent, audit))
    return results


def normalization_check(context, events):
    expected = []
    malformed = 0
    for key, id_prefix, kind in (
        ("runtime_events", None, None),
        ("file_changes", "file-change", "file_change"),
        ("cargo_lock_packages", "cargo-lock", "package_lock_entry"),
    ):
        for index, row in enumerate(context.get(key, []), 1):
            if not isinstance(row, dict):
                malformed += 1
                continue
            expected.append((f"{id_prefix}-{index}" if id_prefix else row.get("id"),
                             kind or row.get("event_type")))
    if context.get("cargo_lock_status") == "present":
        expected.append(("final-cargo-lock", "cargo_lock_snapshot"))
    actual = [(e.get("event_id"), e.get("event_type")) for e in events]
    required = {
        "execve": ("comm",), "dns_query": ("host",), "network_connect": ("host", "dst_ip"),
        "file_open": ("path",), "file_write": ("path",), "file_rename": ("path",),
        "file_change": ("path",), "package_lock_entry": ("name",),
    }
    incomplete = [
        e.get("event_id") for e in events if e.get("event_type") in required
        and not any(isinstance(e.get("attributes", {}).get(key), str) and e["attributes"][key]
                    for key in required[e["event_type"]])
    ]
    valid = all(
        e.get("schema_version") == SCHEMA_VERSION and e.get("run_id") == context["run_id"]
        and isinstance(e.get("attributes"), dict)
        and all(isinstance(e.get(k), str) and e[k] for k in ("event_id", "event_type"))
        for e in events
    )
    unique = len({event_id for event_id, _ in actual}) == len(actual)
    return check("normalization", "in-scope IDs, types and required fields",
                 valid and unique and not malformed and not incomplete and Counter(expected) == Counter(actual),
                 {"expected": len(expected), "normalized": len(actual), "malformed": malformed,
                  "unique_ids": unique, "missing_attributes": incomplete,
                  "by_type": dict(Counter(t for _, t in actual))})


def inventory_checks(inventory, events, expected_claims):
    ids = {e.get("event_id") for e in events}
    resources = {r["resource_id"]: r for r in inventory["resources"]}
    bad = set()
    claims = {}
    for ref, r in resources.items():
        evidence = set(r["evidence_ids"])
        if not evidence or evidence - ids:
            bad.add(ref)
        for c in r["lifecycle"]:
            claim_ids = set(c["evidence_ids"])
            claims[ref, c["state"]] = claim_ids
            if not claim_ids or claim_ids - evidence:
                bad.add(ref)
    for edge in inventory["relationships"]:
        if (edge["source"] not in resources or edge["target"] not in resources
                or set(edge["evidence_ids"]) - ids):
            bad.add(f"{edge['source']} -> {edge['target']}")
    misses = [c for c in expected_claims if c["evidence_id"] not in
              claims.get((c["resource_id"], c["state"]), set())]
    return [
        check("inventory", "resource, claim and relationship references",
              not bad and inventory["input_event_count"] == len(events), sorted(bad)),
        check("inventory", "controlled expected claims",
              not misses if expected_claims else None, misses),
    ]


def python_evidence_checks(events, command_path, snapshot_path, lock_path=None):
    from setupbench_evidence import observed

    commands = json.loads(command_path.read_text(encoding="utf-8"))
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    expected = observed(commands)
    if lock_path is not None:
        expected.extend(json.loads(lock_path.read_text(encoding='utf-8')).get('observations', []))
    if snapshot.get("status") == "available":
        for package in snapshot["packages"]:
            if isinstance(package, dict) and isinstance(package.get("name"), str) and isinstance(package.get("version"), str):
                expected.append({"kind": "package", "ecosystem": "PyPI", "name": package["name"],
                                 "version": package["version"], "state": "present_in_final_environment",
                                 "basis": "Post-run Python distribution metadata snapshot"})
    actual = [e["attributes"] for e in events if e.get("event_type") == "transcript_observation"]
    canonical = lambda items: Counter(json.dumps(x, sort_keys=True) for x in items)
    return [
        check("collection", "Python final environment snapshot",
              True if snapshot.get("status") == "available" else None,
              {"status": snapshot.get("status"), "method": snapshot.get("method"),
               "collected_at": snapshot.get("collected_at"), "error": snapshot.get("error")}),
        check("inventory", "Python observations match transcript and snapshot",
              canonical(expected) == canonical(actual),
              {"expected": len(expected), "actual": len(actual)}),
    ]


def export_check(inventory, bom):
    from packageurl import PackageURL

    items = bom.get("components", []) + bom.get("services", [])
    by_ref = {item["bom-ref"]: item for item in items}
    resources = {r["resource_id"]: r for r in inventory["resources"]}
    errors = set(by_ref) ^ set(resources)
    for ref in by_ref.keys() & resources.keys():
        r, item = resources[ref], by_ref[ref]
        props = {p["name"]: p["value"] for p in item.get("properties", [])}
        identity = r["identity"]
        purl = identity.get("purl")
        if r["type"] == "package" and identity.get("ecosystem") == "PyPI":
            purl = str(PackageURL(type="pypi", name=r["name"], version=identity.get("version")))
        if (item["name"] != r["name"]
                or item.get("type") != {"tool": "application", "package": "library", "file": "file"}.get(r["type"])
                or item.get("version") != identity.get("version")
                or (purl and item.get("purl") != str(PackageURL.from_string(purl)))
                or json.loads(props.get("echo:evidence_ids", "null")) != r["evidence_ids"]
                or json.loads(props.get("echo:lifecycle_claims", "null")) != r["lifecycle"]):
            errors.add(ref)
    props = {p["name"]: p["value"] for p in bom.get("properties", [])}
    matches = (bom.get("bomFormat") == "CycloneDX" and bom.get("specVersion") == "1.7"
               and len(items) == len(by_ref) and not errors
               and json.loads(props.get("echo:relationships", "null")) == inventory["relationships"])
    return check("export", "CycloneDX model validation and serialized inventory fidelity",
                 matches, {"resources": len(resources), "mismatched_refs": sorted(errors)})


def schema_check(bom):
    from cyclonedx.exception import MissingOptionalDependencyException
    from cyclonedx.schema import SchemaVersion
    from cyclonedx.validation.json import JsonValidator

    try:
        error = JsonValidator(SchemaVersion.V1_7).validate_str(json.dumps(bom))
    except MissingOptionalDependencyException:
        return check("export", "CycloneDX 1.7 JSON Schema", None, "json-validation extra unavailable")
    return check("export", "CycloneDX 1.7 JSON Schema", error is None, str(error) if error else None)


OBSERVED = {"downloaded", "extracted", "read_during_build", "written", "changed"}
REVIEW_FIELDS = ("run_id", "package", "version", "claim", "evidence_ids", "reviewer_decision", "notes")


def reconcile(inventory, final_lock: Path | None):
    # Parse the final artifact independently of Echo's import and normalized events.
    locked = None
    if final_lock is not None and final_lock.is_file():
        document = tomllib.loads(final_lock.read_text(encoding="utf-8"))
        packages = document.get("package")
        if not isinstance(packages, list):
            raise ValueError("final Cargo.lock has no package list")
        locked = {(p["name"].lower(), p["version"]) for p in packages if p.get("source")}
    observed, retained, temporary, archive_or_source = set(), set(), set(), set()
    candidates = defaultdict(list)
    for r in inventory["resources"]:
        if r["identity"].get("ecosystem") != "Cargo":
            continue
        key = (r["name"].lower(), r["identity"]["version"])
        claims = {c["state"]: c["evidence_ids"] for c in r["lifecycle"]}
        runtime = set(claims) & OBSERVED
        if runtime:
            observed.add(key)
        if {"downloaded", "extracted"} & claims.keys():
            archive_or_source.add(key)
        if "present_in_final_lockfile" in claims:
            retained.add(key)
        if "temporary_not_in_final_lockfile" in claims:
            temporary.add(key)
        if locked is None or not runtime:
            continue
        group = "observed_and_retained" if key in locked else "observed_absent_from_final_lockfile"
        evidence = set().union(*(claims[s] for s in runtime))
        evidence.update(claims.get("present_in_final_lockfile", []))
        evidence.update(claims.get("temporary_not_in_final_lockfile", []))
        candidates[group].append({
            "run_id": inventory["run_id"], "package": key[0], "version": key[1],
            "claim": group, "evidence_ids": json.dumps(sorted(evidence)),
            "reviewer_decision": "", "notes": "",
        })
    absent = observed - locked if locked is not None else None
    summary = {
        "observed_versions": len(observed),
        "final_external_versions": len(locked) if locked is not None else None,
        "observed_absent_versions": len(absent) if absent is not None else None,
        "observed_absent_packages": sorted(absent) if absent is not None else None,
    }
    mismatches = None if locked is None else {
        "retained_difference": sorted(retained ^ locked),
        "temporary_difference": sorted(temporary ^ (archive_or_source - locked)),
    }
    result = check("reconciliation", "retained and temporary versions vs final Cargo.lock",
                   None if mismatches is None else not any(mismatches.values()), mismatches)
    return summary, result, candidates


def write_review(path, candidates, sample_size):
    selected = []
    for group in sorted(candidates):
        def order(row):
            key = json.dumps([row[k] for k in ("run_id", "claim", "package", "version")])
            return hashlib.sha256(key.encode()).digest()

        selected.extend(sorted(candidates[group], key=order)[:sample_size])
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=REVIEW_FIELDS)
        writer.writeheader()
        writer.writerows(selected)
    return selected
