import unittest
from build_inventory import build_inventory
from normalize_agentprov import normalize_context
from setupbench_evidence import observed


class PythonEvidenceTest(unittest.TestCase):
    def test_output_evidence_and_final_snapshot_have_distinct_claims(self):
        commands = [{"command": "python3 -m pip install six && python3 -m pytest",
                     "exit_code": 1, "stdout": "Successfully installed six-1.16.0\n"
                     "Setting up python3-pytest (6.2.5-1ubuntu2) ...\n"}]
        evidence = observed(commands)
        self.assertTrue(any(e.get("name") == "six" and e["state"] == "installation_reported" for e in evidence))
        self.assertTrue(any(e.get("name") == "python3" and e["state"] == "requested" for e in evidence))
        evidence.append({"kind": "package", "ecosystem": "PyPI", "name": "Six",
                         "version": "1.16.0", "state": "present_in_final_environment",
                         "basis": "snapshot"})
        rows = [{"id": str(i), "event_type": "transcript_observation", "source": "setupbench_evidence",
                 "payload": {"payload": {"raw": x}}} for i, x in enumerate(evidence)]
        inv = build_inventory(normalize_context({"run_id": "r", "runtime_events": rows}))
        six = next(r for r in inv["resources"] if r["resource_id"] == "package:pypi/six@1.16.0")
        self.assertEqual({c["state"] for c in six["lifecycle"]},
                         {"installation_reported", "present_in_final_environment"})
        self.assertTrue(all(c["evidence_ids"] for c in six["lifecycle"]))

    def test_no_success_claim_from_failed_install_without_output(self):
        rows = observed([{"command": "pip install six", "exit_code": 1, "stdout": "installation failed"}])
        self.assertFalse(any(r.get("kind") == "package" for r in rows))


if __name__ == "__main__":
    unittest.main()
