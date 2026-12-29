#!/usr/bin/env bash
# Run the experiment one run at a time, each after the machine has become quiet. Continues where it
# stopped. Usage, from the repository root: experiments/payments-v1-speed-cost-01/run.sh [RUNS]
# RUNS: at most this many new runs now (default: all 20).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$here/../.."
file="$here/speed-cost.yaml"
log="runs/_machine/payments-v1-speed-cost-01.jsonl"

# Refuses here, before any waiting, if the experiment is not approved. Starts no run.
uv run weave-eval run "$file" --max-runs 0 >/dev/null

# Keeps the machine awake until this script ends.
caffeinate -ims -w $$ &
python3 "$here/machine.py" watch "$log" &
watcher=$!
trap 'kill "$watcher" 2>/dev/null || true' EXIT

stored() { find runs -maxdepth 1 -name 'payments-v1-speed-cost-01-*' | wc -l | tr -d ' '; }

for ((n = 0; n < ${1:-20}; n++)); do
  before="$(stored)"
  python3 "$here/machine.py" wait "$log"
  uv run weave-eval run "$file" --max-runs 1
  if [[ "$(stored)" == "$before" ]]; then
    echo "no run is left"
    break
  fi
done
