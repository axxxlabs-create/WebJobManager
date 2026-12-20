#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if command -v python3 >/dev/null 2>&1; then PY=python3; else PY=python; fi
if [ "$#" -eq 0 ]; then set -- status; fi
exec "$PY" jobmanager.py "$@"
