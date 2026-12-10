#!/usr/bin/env bash
set -uo pipefail
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
RUN_ROOT=${ECHO_EXPERIMENT_ROOT:-"$SCRIPT_DIR/runs"}
cd "$RUN_ROOT" || exit 2
mapfile -t CASES < <(python3 - <<'PY'
import json
for entry in json.load(open('selection_manifest.json')):
    print(entry['case'])
PY
)
for CASE in "${CASES[@]}"; do
  if [[ -f "$RUN_ROOT/cases/$CASE/bom-fixed.cdx.json" ]]; then
    echo "SKIP $CASE already processed"
    continue
  fi
  echo "BEGIN $CASE $(date -u +%FT%TZ)"
  if [[ ! -f "$RUN_ROOT/cases/$CASE/launch.log" ]]; then
    timeout 300s "$SCRIPT_DIR/run_case.sh" "$CASE"
    RUN_STATUS=$?
  else
    RUN_STATUS=99
  fi
  echo "RUN_STATUS $CASE $RUN_STATUS"
  if [[ -f "$RUN_ROOT/cases/$CASE/launch-exit-code.txt" ]]; then
    "$SCRIPT_DIR/process_case.sh" "$CASE"
    PROCESS_STATUS=$?
  else
    PROCESS_STATUS=98
  fi
  echo "PROCESS_STATUS $CASE $PROCESS_STATUS"
  echo "END $CASE $(date -u +%FT%TZ)"
done
echo "BATCH_DONE $(date -u +%FT%TZ)"
