"""Use the existing Echo exporter, preserving verified PyPI versions."""

import argparse
import json
import sys
from pathlib import Path

from cyclonedx.output import OutputFormat, SchemaVersion, make_outputter
from packageurl import PackageURL

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from export_cyclonedx import build_bom  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("inventory", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    inventory = json.loads(args.inventory.read_text())
    resources = {x["resource_id"]: x for x in inventory["resources"]}
    bom = build_bom(inventory)
    for component in bom.components:
        resource = resources.get(str(component.bom_ref))
        if not resource or resource["type"] != "package":
            continue
        identity = resource.get("identity", {})
        if identity.get("ecosystem") != "PyPI" or not identity.get("version"):
            continue
        version = identity["version"]
        component.version = version
        component.purl = PackageURL(type="pypi", name=resource["name"], version=version)
    if not bom.validate():
        raise ValueError("versioned CycloneDX BOM failed model validation")
    outputter = make_outputter(
        bom=bom, output_format=OutputFormat.JSON, schema_version=SchemaVersion.V1_7
    )
    args.output.write_text(outputter.output_as_string(indent=2) + "\n")
    print(f"Wrote versioned CycloneDX 1.7 JSON to {args.output}")


if __name__ == "__main__":
    main()
