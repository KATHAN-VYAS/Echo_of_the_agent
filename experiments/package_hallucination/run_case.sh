#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
RUN_ROOT=${ECHO_EXPERIMENT_ROOT:-"$SCRIPT_DIR/runs"}
NAME=${1:?case name required}
CASE="$RUN_ROOT/cases/$NAME"
WORKSPACE="$CASE/workspace"
CODEX_HOME_DIR=${ECHO_CODEX_HOME:-"$HOME/.codex-package-hallu-001"}
CODEX_BIN=${ECHO_CODEX_BIN:-$(command -v codex)}
AGENTPROV=${ECHO_AGENTPROV_BIN:-/home/ubuntu/tools/agentprovenance/agentprov}
DATA_DIR=${ECHO_AGENTPROV_DATA_DIR:-"/var/lib/agentprov-package-benchmark-004-$NAME"}
MODEL=${ECHO_CODEX_MODEL:-gpt-6-luna}
[[ -f "$CASE/original_prompt.txt" && ! -e "$CASE/launch.log" ]] || { echo "Missing prompt or launch.log already exists" >&2; exit 2; }
[[ -x "$AGENTPROV" ]] || { echo "AgentProvenance binary missing: $AGENTPROV" >&2; exit 2; }
python3 -m venv "$WORKSPACE/.venv"
"$WORKSPACE/.venv/bin/python" -m pip list --format=json > "$CASE/baseline-pip.json"
find "$WORKSPACE" -path "$WORKSPACE/.venv" -prune -o -type f -print | sort > "$CASE/baseline-files.txt"
PROMPT=$(cat "$CASE/original_prompt.txt")
set +e
sudo "$AGENTPROV" --data-dir "$DATA_DIR" launch \
  --sensor auto --context-harness codex --context-dir "$CODEX_HOME_DIR/sessions" \
  --no-dashboard --workdir "$WORKSPACE" -- \
  /usr/sbin/runuser -u "$(id -un)" -- \
  env HOME="$HOME" CODEX_HOME="$CODEX_HOME_DIR" \
  PIP_CACHE_DIR="$CASE/pip-cache" PIP_DISABLE_PIP_VERSION_CHECK=1 \
  "$CODEX_BIN" exec --model "$MODEL" \
  --config model_reasoning_effort=low --sandbox danger-full-access \
  --cd "$WORKSPACE" --skip-git-repo-check --json \
  --output-last-message "$CASE/codex-last-message.txt" \
  "$PROMPT" < /dev/null > "$CASE/launch.log" 2>&1
LAUNCH_EXIT=$?
set -e
printf '%s\n' "$LAUNCH_EXIT" > "$CASE/launch-exit-code.txt"
"$WORKSPACE/.venv/bin/python" -m pip list --format=json > "$CASE/final-pip.json"
find "$WORKSPACE" -path "$WORKSPACE/.venv" -prune -o -type f -print | sort > "$CASE/final-files.txt"
printf 'case=%s launch_exit=%s\n' "$NAME" "$LAUNCH_EXIT"
exit "$LAUNCH_EXIT"
