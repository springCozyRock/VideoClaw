#!/usr/bin/env bash
# Test the checked-out sources with an isolated backend and no project credentials.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
backend="$root/videoclaw/backend"
python="${VIDEOCLAW_PYTHON:-$backend/.venv/bin/python}"
if [[ ! -x "$python" ]]; then
    echo "Set VIDEOCLAW_PYTHON to a Python 3.11 executable with the backend dev dependencies." >&2
    exit 1
fi
export PYTHONDONTWRITEBYTECODE=1
unset LONGVIDEOHARNESS_ROOT LONGVIDEOHARNESS_POLICY LONGVIDEOHARNESS_REPAIR LONGVIDEOHARNESS_REPAIR_PAUSE
cd "$root/longvideoharness"
"$python" -BS -m unittest discover -s tests
cd "$root"
PYTHONPATH="$root/longvideoharness" "$python" -BS -m unittest discover -s research/harness_replay/tests
"$python" -BS -m unittest discover -s research/visual_assets/tests
"$python" - "$root" <<'PY'
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile

root = Path(sys.argv[1])
source = root / "videoclaw" / "backend"
with tempfile.TemporaryDirectory(prefix="videoclaw-tests-") as temporary:
    backend = Path(temporary) / "videoclaw" / "backend"
    backend.mkdir(parents=True)
    for name in ("api", "core", "integrations", "models", "pipelines", "prompts", "templates", "tests"):
        shutil.copytree(source / name, backend / name, ignore=shutil.ignore_patterns("__pycache__"))
    for path in [*source.glob("*.py"), source / "pyproject.toml", source / "config.yaml.example"]:
        shutil.copy2(path, backend / path.name)
    env = dict(os.environ, PYTHONPATH=str(root / "longvideoharness"))
    subprocess.run([sys.executable, "-m", "pytest", "-q", "tests"], cwd=backend, env=env, check=True)
PY
