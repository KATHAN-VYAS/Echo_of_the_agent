#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
ECHO_REPO=$(cd -- "$SCRIPT_DIR/../.." && pwd)
RUN_ROOT=${ECHO_EXPERIMENT_ROOT:-"$SCRIPT_DIR/runs"}
NAME=${1:?case name required}
CASE="$RUN_ROOT/cases/$NAME"
WORKSPACE="$CASE/workspace"
PYTHON=${ECHO_PYTHON:-python3}
AGENTPROV=${ECHO_AGENTPROV_BIN:-/home/ubuntu/tools/agentprovenance/agentprov}
DATA_DIR=${ECHO_AGENTPROV_DATA_DIR:-"/var/lib/agentprov-package-benchmark-004-$NAME"}
[[ -d "$CASE" ]] || { echo "Missing case: $CASE" >&2; exit 2; }
if [[ ! -f "$CASE/agentprov-context.json" ]]; then
  [[ -f "$CASE/launch.log" ]] || { echo "Missing launch.log" >&2; exit 2; }
  RUN_ID=$(grep -om1 'run=run-[a-z0-9]*' "$CASE/launch.log" | cut -d= -f2)
  [[ -n "$RUN_ID" ]] || { echo "Missing AgentProvenance run ID" >&2; exit 2; }
  printf '%s\n' "$RUN_ID" > "$CASE/run-id.txt"
  sudo "$PYTHON" "$ECHO_REPO/import_agentprov.py" \
    --run-id "$RUN_ID" --data-dir "$DATA_DIR" \
    --agentprov-bin "$AGENTPROV" --mode filtered --workspace "$WORKSPACE" \
    > "$CASE/agentprov-context.json"
fi
"$PYTHON" "$ECHO_REPO/normalize_agentprov.py" \
  "$CASE/agentprov-context.json" "$CASE/normalized-events.jsonl" > "$CASE/normalization.log"
"$PYTHON" "$ECHO_REPO/build_inventory.py" \
  "$CASE/normalized-events.jsonl" "$CASE/inventory-original.json" > "$CASE/inventory-build.log"
"$PYTHON" "$ECHO_REPO/export_cyclonedx.py" \
  "$CASE/inventory-original.json" "$CASE/bom-original.cdx.json" > "$CASE/bom-export.log"
"$PYTHON" "$SCRIPT_DIR/python_package_resolver.py" \
  "$CASE/inventory-original.json" "$CASE/normalized-events.jsonl" \
  "$CASE/launch.log" "$CASE/baseline-pip.json" "$CASE/final-pip.json" \
  "$CASE/inventory-fixed.json" "$CASE/evidence-index.json" \
  --workspace "$WORKSPACE" > "$CASE/resolution.log"
"$PYTHON" "$SCRIPT_DIR/export_versioned_bom.py" \
  "$CASE/inventory-fixed.json" "$CASE/bom-fixed.cdx.json" > "$CASE/bom-fixed-export.log"
printf 'case=%s bom=%s\n' "$NAME" "$CASE/bom-fixed.cdx.json"
