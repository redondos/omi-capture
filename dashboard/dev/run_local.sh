#!/usr/bin/env bash
# Run the dashboard locally against the SYNTHETIC tree (make_synthetic.py),
# serving the built web app: http://localhost:8088. Never point it at real data.
#   dashboard/dev/run_local.sh [/tmp/omi-synth/data]
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA="${1:-/tmp/omi-synth/data}"
case "$DATA" in /tmp/omi-synth*) ;; *) echo "synthetic trees under /tmp/omi-synth only" >&2; exit 2 ;; esac
cd "$HERE/api"
exec env OMI_DATA="$DATA" OMI_DASH_STATIC="$HERE/web/dist" OMI_DASH_PORT=8088 \
  OMI_DASH_ORIGINS=http://localhost:8088 OMI_DASH_RP_ID=localhost OMI_DASH_INSECURE_COOKIE=1 \
  OMI_DASH_SESSION_KEY="$(printf 'de%.0s' {1..32})" OMI_DASH_ENROLL_TOKEN=dev-token \
  .venv/bin/python server.py
