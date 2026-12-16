import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.orchestrator import WorkflowEngine, WorkflowStage


class SessionStoreTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.path = self.directory / "sample.json"

    def test_legacy_session_load_save_and_recover(self):
        self.path.write_text(json.dumps(dict(
            session_id="sample", current_stage="character_design",
            status="waiting_intervention", stages_completed=["script_generation"],
            idea="first", video_style="old", expand_idea="false", created_at=123,
            meta={"idea": "故事"}, artifacts={"script_generation": {"title": "故事"}},
            error="needs review", extra="preserve",
        )), encoding="utf-8")
        engine = WorkflowEngine(self.directory)
        state = engine.get_state("sample")
        self.assertEqual(state.status["script_generation"], "completed")
        self.assertEqual(state.status["character_design"], "waiting")
        self.assertEqual(state.meta, {"idea": "故事", "video_style": "old", "expand_idea": False})
        engine.sessions.clear()
        self.assertEqual(engine.get_state("sample").to_dict(), state.to_dict())
        engine.save_session_to_disk("sample", {"enable_concurrency": "true"})
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["created_at"], 123)
        self.assertEqual(data["extra"], "preserve")
        self.assertNotIn("idea", data)
        self.assertIs(data["meta"]["enable_concurrency"], True)
        restarted = WorkflowEngine(self.directory)
        self.assertEqual(restarted.list_saved_sessions()[0]["title"], "故事")
        self.assertEqual(restarted.get_state("sample").current_stage, WorkflowStage.CHARACTER_DESIGN)
        cache = self.directory / "results/production_steps/sample"
        (cache / "storyboard").mkdir(parents=True)
        (cache / "storyboard/slot.json").write_text("{}")
        batch = cache / "batch.json"
        batch.write_text("{}")
        with patch("config.settings.RESULT_DIR", str(self.directory / "results")):
            self.assertTrue(restarted.delete_session("sample"))
        self.assertFalse((cache / "storyboard").exists())
        self.assertTrue(batch.exists())
        self.assertFalse(self.path.exists())

    def test_unserializable_state_preserves_previous_snapshot(self):
        engine = WorkflowEngine(self.directory)
        engine.create_session("sample", {"idea": "opening"})
        previous = self.path.read_bytes()
        engine.get_state("sample").artifacts["bad"] = object()
        with self.assertRaises(TypeError):
            engine.save_session_to_disk("sample")
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(list(self.directory.iterdir()), [self.path])
