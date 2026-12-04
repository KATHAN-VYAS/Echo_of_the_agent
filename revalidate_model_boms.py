"""Recheck saved model BOMs without rerunning model calls."""
import argparse
import json
from pathlib import Path

from evaluation_checks import schema_check
from model_bom import compare_components
from setupbench_batch import summary, write


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    parser.add_argument("cases", nargs="+")
    args = parser.parse_args()
    study = args.study.resolve()
    records = {r["instance_id"]: r for r in json.loads((study / "reports/summary.json").read_text())["cases"]}
    for case in args.cases:
        path = study / "runs" / case / "evaluation"
        result = json.loads((path / "result.json").read_text(encoding="utf-8"))
        inventory = json.loads((path / "resource-inventory.json").read_text(encoding="utf-8"))
        bom = json.loads((path / "model-bom.cdx.json").read_text(encoding="utf-8"))
        if result.get("model_package_scope"):
            raise ValueError("revalidation supports full inventories only")
        comparison = compare_components(bom, inventory["resources"])
        schema = schema_check(bom)
        passed = (schema["status"] == "pass" and not comparison["missing"]
                  and not comparison["incorrect"] and not comparison["duplicate_refs"])
        other_failures = [c for c in result["checks"] if c["status"] == "fail"
                          and c["stage"] != "model generation"]
        corrected = {"status": "pass" if passed else "fail", "schema": schema,
                     "comparison": comparison, "other_failed_checks": other_failures,
                     "reason": "Rechecked PyPI names using standard case and separator normalization."}
        write(study / "reports" / case / "revalidation.json", corrected)
        records[case]["model_bom_status"] = corrected["status"]
        records[case]["revalidated"] = True
        if passed and not other_failures:
            records[case]["evaluation_status"] = "completed"
            records[case]["status"] = "completed"
    summary(study, records)


if __name__ == "__main__":
    main()
