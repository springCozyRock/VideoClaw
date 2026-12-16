import asyncio
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from api.routers.workflow import start_project
from api.schemas.project import ProjectStartRequest
from core.harness_hooks import adaptive_enabled
from core.orchestrator import WorkflowEngine
from core.workflow.assistance import apply
from integrations.longvideoharness.submission import mode, runtime


def start(engine, **options):
    args = dict(idea="test", video_generation_mode="segment", video_model="wan3.0-video",
                llm_model="text", vlm_model="vision", image_t2i_model="t2i", image_it2i_model="i2i")
    with patch("api.routers.workflow.workflow_engine", engine):
        return asyncio.run(start_project(ProjectStartRequest(**{**args, **options})))["session_id"]


@pytest.mark.parametrize("preset,memory,adaptive,repair", [
    ("basic", "off", False, "off"), ("memory", "on", False, "off"), ("repair", "on", True, "on"),
])
def test_resume_preset(tmp_path, monkeypatch, preset, memory, adaptive, repair):
    monkeypatch.setenv("LONGVIDEOHARNESS_ROOT", str(tmp_path / "events"))
    monkeypatch.setenv("LONGVIDEOHARNESS_POLICY", "adaptive")
    monkeypatch.setenv("LONGVIDEOHARNESS_REPAIR", "on")
    sid = start(WorkflowEngine(tmp_path), assistance=preset)
    engine = WorkflowEngine(tmp_path)
    state, data = engine.prepare_intervention_execution(sid, "video_generation", dict(
        memory_policy="shadow", repair_policy="shadow", video_model="other"))
    apply(state.meta, data)
    assert data["memory_policy"] == memory
    assert adaptive_enabled(data) is adaptive
    assert mode(data) == repair
    assert runtime(data) is not None
    assert data["video_model"] == "wan3.0-video"
    with pytest.raises(ValueError):
        engine.update_session_meta(sid, dict(video_generation_mode="reference"), ("video_generation_mode",))
    if adaptive:
        with pytest.raises(ValueError):
            engine.update_session_meta(sid, dict(video_model="seedance"), ("video_model",))


def test_legacy_and_unavailable(tmp_path, monkeypatch):
    monkeypatch.delenv("LONGVIDEOHARNESS_ROOT", raising=False)
    engine = WorkflowEngine(tmp_path)
    sid = start(engine)
    data = {}
    apply(engine.get_state(sid).meta, data)
    assert not data
    for options in (dict(assistance="memory"), dict(assistance="basic", video_generation_mode="reference"),
                    dict(assistance="repair", video_model="seedance")):
        with pytest.raises(HTTPException) as error:
            start(engine, **options)
        assert error.value.status_code == 400
