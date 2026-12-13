import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock

from longvideoharness.diagnostics.repair.cues import SegmentChecks, submission_guard
from longvideoharness import Harness
from longvideoharness.cue_ahead import cue


class ChecksTest(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.memory = SimpleNamespace(store=Harness(folder.name))

    def test_scope_text_patch_to_affected_shot(self):
        seg = dict(shots=[dict(unit_id="a",shot_number=1),dict(unit_id="b",shot_number=2)])
        verify = submission_guard(self.memory,dict(choices=[]),[dict(unit="a",before="red coat",after="blue coat")],seg)
        def request(colour):
            return {"prompt":f"<timeline>\nShot 1 [0–1s] A in a {colour} coat\nShot 2 [1–2s] B in a red coat\n</timeline>"}
        verify(request("blue"))
        with self.assertRaises(ValueError):
            verify(request("red"))

    def test_worker_failure_visible_to_stage(self):
        checks = SegmentChecks(self.memory,{},False)
        ticket = cue(self.memory.store,"review",["v"],mock.Mock(side_effect=ValueError("missing frame")))
        clip = {"id":"a"}
        checks.review(clip,ticket)
        self.assertEqual(clip["output_review"]["status"],"pending")
        with self.assertRaises(ValueError):
            ticket[1].result(timeout=3)
        summary = checks.finish()
        self.assertEqual(clip["output_review"]["status"],"failed")
        self.assertEqual(summary["status"],"needs_review")
