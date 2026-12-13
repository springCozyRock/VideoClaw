#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$(realpath "${BASH_SOURCE[0]}")")/../../.." && pwd)"
cd "$ROOT"
export PYTHONNOUSERSITE=1
export PYTHONDONTWRITEBYTECODE=1
exec "$ROOT/.venvs/directorbench_public/bin/python" "$ROOT/research/scripts/directorbench/directorbench_public.py" "$@"
