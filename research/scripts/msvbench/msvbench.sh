#!/usr/bin/env bash
set -euo pipefail
export PYTHONUTF8=1
ROOT="$(cd "$(dirname "$(realpath "${BASH_SOURCE[0]}")")/../../.." && pwd)"
cd "$ROOT"
export HF_HOME="$ROOT/.cache/msvbench/huggingface"
export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
export CUDA_VISIBLE_DEVICES="${CUDA_VISIBLE_DEVICES:-4}"
export DEEPFACE_HOME="$ROOT/.cache/msvbench/deepface"
export MSVBENCH_DREAMSIM_CACHE="$ROOT/.cache/msvbench/dreamsim"
entry="$ROOT/research/scripts/msvbench/run_msvbench.py"
vimax_dir="$ROOT/experiments/vimax_msvbench20_20261129"
for ((i=1;i<=$#;i++)); do
  if [[ "${!i}" == "--output-root" ]]; then
    j=$((i+1))
    if [[ $(realpath -m "${!j}") == "$(realpath "$vimax_dir")/scores" ]]; then
      entry="$vimax_dir/score_entry.py"
    fi
    break
  fi
done
exec "$ROOT/.venvs/msvbench/bin/python" "$entry" "$@"
