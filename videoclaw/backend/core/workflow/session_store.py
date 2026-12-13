"""JSON storage shared by startup and on-demand session recovery."""
import json
import logging
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from .state import (
    SESSION_META_KEYS,
    WorkflowStage,
    WorkflowState,
    _extract_session_meta,
    _normalize_meta_value,
)

logger = logging.getLogger(__name__)


def _restore(data: dict, session_id: str) -> WorkflowState:
    state = WorkflowState(session_id)
    try:
        state.current_stage = WorkflowStage(data.get("current_stage", "init"))
    except ValueError:
        state.current_stage = WorkflowStage.INIT

    status = data.get("status", "pending")
    if isinstance(status, dict):
        state.status = status
    elif isinstance(status, str):
        # Older sessions recorded one status and a list of finished stages.
        completed = data.get("stages_completed", [])
        for stage in state.status:
            if stage in completed:
                state.status[stage] = "completed"
            elif stage == state.current_stage.value:
                state.status[stage] = "waiting" if status == "waiting_intervention" else status
    state.artifacts = data.get("artifacts", {})
    state.stage_progress = data.get("stage_progress", {})
    state.error = data.get("error")
    state.updated_at = data.get("updated_at", 0)
    state.meta = _extract_session_meta(data)
    return state


def _read_path(path: Path, session_id: Optional[str] = None) -> Optional[WorkflowState]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return _restore(data, session_id if session_id is not None else data["session_id"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("Ignoring invalid session %s: %s", path.name, exc)
        return None


def read(directory, session_id: str) -> Optional[WorkflowState]:
    return _read_path(Path(directory) / f"{session_id}.json", session_id)


def load_all(directory) -> dict:
    sessions = {}
    for path in Path(directory).glob("*.json"):
        state = _read_path(path)
        if state is not None:
            sessions[state.session_id] = state
    return sessions


def save(directory, session_id: str, state: Optional[WorkflowState], meta=None):
    path = Path(directory) / f"{session_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        data = {}

    data["session_id"] = session_id
    data.setdefault("created_at", time.time())
    for key in SESSION_META_KEYS:
        data.pop(key, None)
    if state is not None:
        if meta:
            state.meta.update({k: _normalize_meta_value(v) for k, v in meta.items() if v is not None})
        data.update(current_stage=state.current_stage.value, status=state.status,
                    artifacts=state.artifacts, stage_progress=state.stage_progress, error=state.error)
        if state.meta:
            data["meta"] = state.meta
        else:
            data.pop("meta", None)
    stamp = state.updated_at if state is not None else None
    data["updated_at"] = stamp.timestamp() if isinstance(stamp, datetime) else time.time()

    # Keep partial writes out of directory scans and preserve the old file on failure.
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
