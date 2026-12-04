import copy
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from build_inventory import build_inventory
from evaluation_checks import export_check, normalization_check, reconcile
from evaluation_report import metrics, summarize
from evaluate import GROUP_FIELDS, ROOT, measure_cgroup
from import_agentprov import filtered_context
from normalize_agentprov import normalize_context
from model_trial import usage_from_events
from setupbench_codex import model_history


class ModelTrialTest(unittest.TestCase):
    def test_large_command_output_is_bounded_without_modifying_original(self):
        text = "A" * 20000 + "Z" * 20000
        source = [{"command": "example", "stdout": text, "stderr": "failure"}]
        result = model_history(source)
        self.assertEqual(source[0]["stdout"], text)
        self.assertLess(len(result[0]["stdout"]), len(text))
        self.assertTrue(result[0]["stdout"].startswith("A" * 100))
        self.assertTrue(result[0]["stdout"].endswith("Z" * 100))
        self.assertEqual(result[0]["stderr"], "failure")
    def test_provider_usage_adds_per_turn_counters_without_adding_cached_input_twice(self):
        turn = {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 80,
                                                    "output_tokens": 10}}
        usage = usage_from_events([turn, turn])
        self.assertEqual(usage["input_tokens"], 200)
        self.assertEqual(usage["cached_input_tokens"], 160)
        self.assertEqual(usage["output_tokens"], 20)
        self.assertIsNone(usage_from_events([turn, {"type": "turn.failed"}])["input_tokens"])

    def test_model_tokens_and_generation_time_count_once(self):
        stages = {s: {"wall_seconds": 2, "status": "success"} for s in ("import","normalization","inventory","export")}
        result = {"condition": "echo", "agent": {"wall_seconds": 5}, "usage": {"input_tokens": 10, "output_tokens": 2},
                  "storage_bytes": {}, "stages": stages, "requested_bom_model": "test",
                  "model_bom": {"usage": {"input_tokens": 20, "output_tokens": 3}, "measurement": {"wall_seconds": 4}}}
        values = metrics(result)
        self.assertEqual(values["total_tokens"], 35)
        self.assertEqual(values["total_seconds"], 17)
        del result["model_bom"]
        self.assertIsNone(metrics(result)["total_tokens"])
        self.assertIsNone(metrics(result)["total_seconds"])


EXAMPLES = ROOT / "examples" / "evaluation"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def cli(*args):
    return subprocess.run([sys.executable, str(ROOT / "evaluate.py"), *map(str, args)],
                          capture_output=True, text=True)


class EvaluationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)

    def test_replay_record_and_review_from_cli(self):
        baseline = read(EXAMPLES / "baseline.json")
        echo = read(EXAMPLES / "echo.json")
        dirs = []
        for manifest in (baseline, echo):
            name = manifest["condition"]
            run_id = manifest["run_id"]
            measurement = self.temp / f"{name}-metrics.json"
            command = cli("record", "--run-id", run_id, "--output", measurement,
                          "--", sys.executable, "-c", "print('fixture workload')")
            self.assertEqual(command.returncode, 0, command.stderr)
            manifest.update(task_status="success", monitoring_status="on" if name == "echo" else "off",
                            agent_metrics=measurement.name, usage={"input_tokens": 10, "output_tokens": 0})
            if name == "echo":
                manifest.update(context=str(EXAMPLES / "context.json"), final_lock=str(EXAMPLES / "Cargo.lock"),
                                capture_run_id="fixture-echo")
            path = self.temp / f"{name}.json"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            out = self.temp / name
            dirs.append(out)
            p = cli("run", path, "--output", out)
            self.assertEqual(p.returncode, 0, p.stderr + str(read(out / "result.json")["checks"]))

        result = read(dirs[1] / "result.json")
        self.assertEqual(result["visibility"]["observed_versions"], 2)
        self.assertEqual(result["visibility"]["final_external_versions"], 2)
        self.assertEqual(result["visibility"]["observed_absent_packages"], [["demo-lib", "1.0.0"]])
        self.assertEqual(result["capture_run_id"], "fixture-echo")
        self.assertEqual(set(result["stages"]), {"import", "normalization", "inventory", "export"})
        self.assertGreater(result["storage_bytes"]["bom.cdx.json"], 0)
        self.assertIn(result["agent"]["resource_method"], ("linux_wait4", "unavailable"))
        if sys.platform.startswith("linux"):
            self.assertGreater(result["agent"]["peak_rss_bytes"], 0)
            self.assertIsNotNone(result["stages"]["export"]["cpu_seconds"])
        review = dirs[1] / "review.csv"
        with review.open(encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream)
            fields, rows = reader.fieldnames, list(reader)
        for row in rows:
            if row["claim"] == "observed_absent_from_final_lockfile":
                self.assertIn("old-archive", json.loads(row["evidence_ids"]))
                row["reviewer_decision"] = "supported"
        with review.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        report = self.temp / "report"
        p = cli("report", *dirs, "--output", report)
        self.assertEqual(p.returncode, 0, p.stderr)
        data = read(report / "comparison.json")
        group = data["groups"][0]
        self.assertEqual(len(group["eligible_run_ids"]), 2)
        self.assertEqual(group["runs_with_supported_development_only_versions"], 1)
        self.assertEqual(group["metrics"]["output_tokens"]["difference"], 0)
        self.assertIsNone(group["metrics"]["output_tokens"]["difference_percent"])
        self.assertEqual(group["metrics"]["total_seconds"]["echo"]["n"], 1)
        self.assertIsNone(group["metrics"]["tool_calls"]["difference"])
        self.assertTrue((report / "report.md").is_file())
        self.assertNotEqual(cli("run", path, "--output", dirs[1]).returncode, 0)
        self.assertNotEqual(cli("report", dirs[0], dirs[0], "--output", report).returncode, 0)

        bom = read(dirs[1] / "bom.cdx.json")
        bom["components"][0]["properties"] = []
        self.assertEqual(export_check(read(dirs[1] / "resource-inventory.json"), bom)["status"], "fail")

    def test_missing_lock_withholds_absence_and_preserves_file_changes(self):
        context = read(EXAMPLES / "context.json")
        context["file_changes"][0]["unified_diff"] = "fixture diff"
        events = normalize_context(context)
        self.assertEqual(events[-1]["event_type"], "file_change")
        self.assertNotIn("unified_diff", events[-1]["attributes"])
        inventory = build_inventory(events)
        states = {c["state"] for r in inventory["resources"] for c in r["lifecycle"]}
        self.assertNotIn("temporary_not_in_final_lockfile", states)
        visibility, check, _ = reconcile(inventory, None)
        self.assertIsNone(visibility["observed_absent_versions"])
        self.assertEqual(check["status"], "unavailable")
        context.update(cargo_lock_status="present", cargo_lock_packages=[])
        inventory = build_inventory(normalize_context(context))
        old = next(r for r in inventory["resources"] if r["resource_id"].endswith("@1.0.0"))
        absent = next(c for c in old["lifecycle"] if c["state"] == "temporary_not_in_final_lockfile")
        self.assertEqual(set(absent["evidence_ids"]), {"old-archive", "final-cargo-lock"})

    def test_malformed_duplicate_or_changed_normalized_events_fail(self):
        context = read(EXAMPLES / "context.json")
        events = normalize_context(context)
        self.assertEqual(normalization_check(context, events)["status"], "pass")
        events[1]["attributes"] = {}
        self.assertEqual(normalization_check(context, events)["status"], "fail")
        context["runtime_events"].append(None)
        events[2]["event_id"] = events[1]["event_id"]
        self.assertEqual(normalization_check(context, events)["status"], "fail")

    def test_wrong_run_is_reported_even_if_stage_fails(self):
        manifest = read(EXAMPLES / "echo.json")
        manifest.update(context=str(EXAMPLES / "context.json"), run_id="other-run", task_status="interrupted")
        manifest.pop("final_lock")
        path = self.temp / "manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        out = self.temp / "failed"
        self.assertEqual(cli("run", path, "--output", out).returncode, 1)
        result = read(out / "result.json")
        self.assertEqual(result["task_status"], "interrupted")
        self.assertEqual(result["stages"]["import"]["status"], "failed")
        self.assertIsNone(metrics(result)["processing_seconds"])
        self.assertEqual(cli("report", out, "--output", self.temp).returncode, 0)
        self.assertEqual(read(self.temp / "comparison.json")["groups"][0]["eligible_run_ids"], [])

    def test_conflicting_embedded_lock_is_identified(self):
        manifest = read(EXAMPLES / "echo.json")
        context = read(EXAMPLES / "context.json")
        context["cargo_lock_packages"] = [{"name": "different", "version": "1.0.0", "source": "registry+test"}]
        (self.temp / "context.json").write_text(json.dumps(context), encoding="utf-8")
        manifest.update(final_lock=str(EXAMPLES / "Cargo.lock"))
        path = self.temp / "manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        out = self.temp / "conflict"
        self.assertEqual(cli("run", path, "--output", out).returncode, 1)
        result = read(out / "result.json")
        self.assertEqual(next(c for c in result["checks"] if c["stage"] == "reconciliation")["status"], "fail")

    def test_interrupted_echo_without_evidence_still_produces_result(self):
        manifest = read(EXAMPLES / "echo.json")
        del manifest["context"]
        manifest.update(task_status="interrupted")
        path = self.temp / "manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        out = self.temp / "interrupted"
        self.assertEqual(cli("run", path, "--output", out).returncode, 1)
        result = read(out / "result.json")
        self.assertEqual(result["task_status"], "interrupted")
        self.assertEqual(result["stages"], {})

    def test_median_excludes_failed_tasks_and_counts_available_tokens(self):
        template = read(EXAMPLES / "baseline.json")
        template.update(agent={"status": "success"}, visibility=None, monitoring_status="off",
                        task_status="success", status="completed", metrics=metrics({
                            "condition": "baseline", "stages": {}, "agent": {}, "usage": {
                                "input_tokens": None, "output_tokens": None, "tool_calls": None},
                            "storage_bytes": {}}))
        runs = []
        for i, wall in enumerate([2, 8, 3, 100]):
            run = copy.deepcopy(template)
            run["run_id"] = str(i)
            run["metrics"]["agent_seconds"] = wall
            runs.append(run)
        runs[-1]["task_status"] = "failed"
        group = summarize(tuple(template[k] for k in GROUP_FIELDS), None, runs)
        self.assertEqual(group["metrics"]["agent_seconds"]["baseline"], {"n": 3, "median": 3})
        self.assertEqual(group["metrics"]["input_tokens"]["baseline"]["n"], 0)
        self.assertEqual(group["task_outcomes"]["baseline"]["failed"], 1)

    def test_recorder_keeps_failure_and_samples_selected_group(self):
        path = self.temp / "measurement.json"
        p = cli("record", "--run-id", "failed", "--output", path, "--", sys.executable, "-c", "raise SystemExit(3)")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(read(path)["exit_code"], 3)
        (self.temp / "memory.current").write_text("4096")
        (self.temp / "cpu.stat").write_text("usage_usec 1000\n")
        measured = measure_cgroup([sys.executable, "-c", "pass"], self.temp, self.temp)
        self.assertEqual(measured["cgroup"]["cpu_seconds"], 0)
        self.assertEqual(measured["cgroup"]["sampled_peak_memory_bytes"], 4096)


class PaginationTest(unittest.TestCase):
    def test_page_accounting_and_repeated_cursor(self):
        def page(command):
            kind = command[command.index("--type") + 1]
            if kind == "execve" and "--cursor" not in command:
                return {"events": [None], "has_more": True, "next_cursor": "next"}
            events = [{"id": "e", "event_type": kind}] if kind in ("execve", "file_open") else []
            return {"events": events, "has_more": False}

        with patch("import_agentprov.run_json", side_effect=page):
            context = filtered_context("agentprov", "store", "run", None, None)
        counts = context["export"]["counts_by_type"]
        self.assertEqual(counts["execve"], dict(pages=2, received=2, malformed=1, filtered=0, imported=1))
        self.assertEqual(counts["file_open"]["filtered"], 1)
        with patch("import_agentprov.run_json", return_value={"events": [], "has_more": True, "next_cursor": "a"}):
            with self.assertRaisesRegex(ValueError, "Repeated"):
                filtered_context("agentprov", "store", "run", None, None)


if __name__ == "__main__":
    unittest.main()
