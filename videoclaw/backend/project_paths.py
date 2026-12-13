"""Resolve paths from the source file, including when launched through an old symlink."""
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
REPO_ROOT = BACKEND.parent.parent
