#!/bin/sh
# Belief Shadow (phantom) add-on entrypoint.
# Maps the add-on options (/data/options.json) onto BELIEF_* environment
# variables, then execs the Python inference app, which spawns the Node
# consumer shim (BELIEF_SHIM_PATH) as a child process.
# Option values are never logged.
set -eu

OPTIONS_FILE="${BELIEF_OPTIONS_FILE:-/data/options.json}"
export BELIEF_DATA_DIR="${BELIEF_DATA_DIR:-/data}"
export BELIEF_SHIM_PATH="${BELIEF_SHIM_PATH:-/app/consumer/dist/shim.mjs}"
export BELIEF_NODE_BIN="${BELIEF_NODE_BIN:-node}"
export BELIEF_SHIM_CMD="${BELIEF_SHIM_CMD:-node /app/consumer/dist/shim.mjs}"

if [ -f "$OPTIONS_FILE" ]; then
  # Emit shell-quoted export lines; values come from the options file only.
  eval "$(python3 - "$OPTIONS_FILE" <<'PY'
import json
import shlex
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        options = json.load(fh)
except Exception:
    options = {}
if not isinstance(options, dict):
    options = {}

mapping = {
    "authority_id": "BELIEF_AUTHORITY_ID",
    "bridge_url": "BELIEF_BRIDGE_URL",
    "ha_port": "BELIEF_HA_PORT",
    "log_level": "BELIEF_LOG_LEVEL",
}
for key, env_name in mapping.items():
    value = options.get(key)
    if value is None:
        continue
    print(f"export {env_name}={shlex.quote(str(value))}")
PY
)"
fi

cd /app
exec python3 -m belief.main
