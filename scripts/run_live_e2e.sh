#!/usr/bin/env bash
# Offline gate, then the live end-to-end run on Studionet.
#
#   scripts/run_live_e2e.sh --deploy              # deploy contracts/vow.py, then run everything
#   scripts/run_live_e2e.sh --address 0x...       # run against a contract you already deployed
#
# Arguments are forwarded to scripts/live_e2e.py. SKIP_PREFLIGHT=1 skips the offline gate.
set -euo pipefail
cd "$(dirname "$0")/.."

[ "$#" -ge 1 ] || { echo "pass --deploy or --address 0x... (see the header)" >&2; exit 1; }

PYTHON="${PYTHON:-python3}"
command -v "$PYTHON" >/dev/null 2>&1 || PYTHON=python

"$PYTHON" -m pip install --quiet -r requirements.txt
export GENVM_VERSION="${GENVM_VERSION:-v0.6.0-rc16}"

if [ "${SKIP_PREFLIGHT:-0}" != "1" ]; then
  "$PYTHON" scripts/preflight.py
fi
exec "$PYTHON" scripts/live_e2e.py "$@"
