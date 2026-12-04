"""Matched real-model Rust setup preflight trials on the pinned Habitat and Servo workspaces."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.request
from pathlib import Path

from evaluate import save_json
from model_trial import invoke


SETUPBENCH = "041a412f01348c2a6f8b1b6a910138fe01885aee"
# SHA256 of the original Cargo.toml and Cargo.lock, in that order.
PROJECTS = {
    "habitat": ("habitat-5826ff8", "habitat-sh/habitat", "5826ff8e54da8985c2aa66b894aa962c4cd5d09b",
                "0f8e7b386e3c43db018ef84de85ee79e61d445a78c28dcba3a253787837d6f19",
                "fd3641bf06c48a1939c137fecb700aad057e2969d1b8435e0bbae0465a07ee56"),
    "servo": ("servo-e199a67", "servo/servo", "e199a67dac1aa3c74fb86f103c13ae78ce523f20",
              "2a6c790f484308a5836d131445658e56d7fb23454f56d1ba525f466bfc223741",
              "692f524b0b76f858c66b556593ef18f36c0caace94f7ebb0c27fbb894b4542c3"),
}
TASK = """Perform a Rust workspace setup preflight from the supplied Cargo workspace members and selected unaggregated lockfile records. Use only the supplied data, without tools. Return only a complete Rust library source file defining these two public constants:
pub const WORKSPACE_MEMBER_PATTERNS: usize (count of entries in workspace.members, counting each glob once).
pub const LOCKED_SYN_VERSIONS: &[&str] (all distinct versions of the external package named exactly syn in Cargo.lock, sorted lexicographically).
Use literal values from the attached records. No dependencies, markdown, commentary or file edits. The harness compiles your returned Rust source and checks both constants."""


def verify_source(work, source, out):
    lock = tomllib.loads((work / "Cargo.lock").read_text(encoding="utf-8"))
    manifest = tomllib.loads((work / "Cargo.toml").read_text(encoding="utf-8"))
    members = len(manifest["workspace"]["members"])
    versions = sorted({p["version"] for p in lock["package"] if p["name"] == "syn" and p.get("source")})
    (work / "preflight.rs").write_text(source, encoding="utf-8")
    # Compile-time checks exercise the real Rust types and values without a native linker.
    checks = ['include!("preflight.rs");', f"const _: () = assert!(WORKSPACE_MEMBER_PATTERNS == {members});",
              f"const _: () = assert!(LOCKED_SYN_VERSIONS.len() == {len(versions)});",
              "const fn eq(a: &[u8], b: &[u8]) -> bool { if a.len() != b.len() {return false;} "
              "let mut i=0; while i<a.len() {if a[i] != b[i] {return false;} i+=1;} true }"]
    checks.extend(f'const _: () = assert!(eq(LOCKED_SYN_VERSIONS[{i}].as_bytes(), b"{v}"));'
                  for i, v in enumerate(versions))
    (work / "acceptance.rs").write_text("\n".join(checks), encoding="utf-8")
    # Generated source is untrusted. Compile only constant declarations, with no macros or includes.
    safe = re.fullmatch(r'\s*(?:pub\s+const\s+(?:WORKSPACE_MEMBER_PATTERNS\s*:\s*usize\s*=\s*\d+'
                        r'|LOCKED_SYN_VERSIONS\s*:\s*&\s*\[\s*&\s*str\s*\]\s*=\s*&\s*'
                        r'\[\s*(?:"[\w.+-]+"\s*,?\s*)*\])\s*;\s*){2}', source)
    if not safe:
        return {"success": False, "reason": "expected two literal Rust constant declarations", "versions": versions}
    result = subprocess.run(["rustc", "--edition=2021", "--crate-type=lib", "--emit=metadata",
                             "acceptance.rs", "-o", str(out / "accepted.rmeta")],
                            cwd=work, capture_output=True, text=True)
    return {"success": result.returncode == 0, "exit_code": result.returncode,
            "stderr": result.stderr, "members": members, "versions": versions}


def coding(args):
    instance, repo, revision, *hashes = PROJECTS[args.project]
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    work = out / "workspace"
    work.mkdir()
    for name, expected in zip(("Cargo.toml", "Cargo.lock"), hashes):
        src = args.inputs / args.project / name
        if args.fetch and not src.exists():
            src.parent.mkdir(parents=True, exist_ok=True)
            url = f"https://raw.githubusercontent.com/{repo}/{revision}/{name}"
            with urllib.request.urlopen(url, timeout=60) as response:
                blob = response.read()
            if hashlib.sha256(blob).hexdigest() != expected:
                raise ValueError(f"upstream digest mismatch for {url}")
            with src.open("xb") as stream:
                stream.write(blob)
        if hashlib.sha256(src.read_bytes()).hexdigest() != expected:
            raise ValueError(f"unexpected pinned input digest for {src}")
        shutil.copyfile(src, work / name)
    subprocess.run(["git", "init", "--quiet", str(work)], check=True)
    run_id = out.name
    members = tomllib.loads((work / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["members"]
    packages = tomllib.loads((work / "Cargo.lock").read_text(encoding="utf-8"))["package"]
    records = [{k: p[k] for k in ("name", "version", "source") if k in p}
               for p in packages if p["name"].startswith("syn")]
    prompt = TASK + "\n" + json.dumps({"workspace.members": members, "package": records}, indent=2)
    manifest = {"run_id": run_id, "condition": args.condition, "task_id": instance + "-preflight",
                "workload_kind": "agent", "prompt_ref": hashlib.sha256(prompt.encode()).hexdigest(),
                "workspace_id": revision, "environment_id": sys.platform + "-" + subprocess.check_output(
                    ["rustc", "--version"], text=True).strip(),
                "agent_config": "codex-exec-read-only-low-" + subprocess.check_output(
                    ["codex", "--version"], text=True).strip(), "model": args.model, "cache_policy": "fresh-workspace",
                "setupbench_revision": SETUPBENCH, "upstream_repo": repo, "monitoring_status": "off",
                "task_status": "unknown", "agent_metrics": "coding/metrics.json"}
    echo = args.condition == "echo"
    manifest["monitoring_status"] = "on" if echo else "off"
    metrics, usage = invoke(run_id, work, out / "coding", prompt, args.model, monitor=echo)
    manifest["usage"] = usage
    accepted = {"success": False, "reason": "model invocation failed"}
    if metrics["status"] == "success":
        source = (out / "coding/response.txt").read_text(encoding="utf-8").strip()
        if source.startswith(("```rust\n", "```rs\n", "```\n")) and source.endswith("\n```"):
            source = source.split("\n", 1)[1].rsplit("\n", 1)[0]
        accepted = verify_source(work, source, out)
    manifest["task_status"] = "success" if accepted["success"] else "failed"
    save_json(out / "acceptance.json", accepted)
    if echo:
        tools = [json.loads(line) for line in (out / "coding/tool-events.jsonl").read_text().splitlines()]
        generated = work / "preflight.rs"
        changes = [{"path": "preflight.rs", "change_type": "created",
                    "next_sha256": hashlib.sha256(generated.read_bytes()).hexdigest(),
                    "next_bytes": generated.stat().st_size}] if generated.exists() else []
        save_json(out / "context.json", {"run_id": run_id, "runtime_events": tools, "file_changes": changes})
        manifest.update(context="context.json", final_lock="workspace/Cargo.lock",
                        evidence_files={"codex_transcript": "coding/events.jsonl"})
    save_json(out / "manifest.json", manifest)
    print(f"{run_id}: {manifest['task_status']}, {usage}", flush=True)
    return 0 if accepted["success"] else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", choices=PROJECTS)
    p.add_argument("condition", choices=("baseline", "echo"))
    p.add_argument("--inputs", required=True, type=Path)
    p.add_argument("--fetch", action="store_true", help="download missing pinned public inputs and verify SHA256")
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--model", required=True)
    raise SystemExit(coding(p.parse_args()))
