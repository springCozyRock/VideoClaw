"""Real comparison records, asynchronous consolidation, read-only lookup across sessions."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from longvideoharness import Harness
from longvideoharness.memory.l2_notes.experience import lookup
from longvideoharness.memory.l2_notes.notes import advice
from longvideoharness.repair.verification.outcome import record_comparison


class ExperienceLifecycle(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = mock.patch.dict(os.environ, LONGVIDEOHARNESS_ROOT=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.h = Harness(Path(temp.name) / "first")
        self.next = Harness(Path(temp.name) / "second")
        self.sig = dict(model="wan3", mode="multiref2v", stage="submitted_prompt", dimension="actor")
        self.strategy = dict(action="repair", change="bind the actor", fixed="room")
        self.version = self.h.record("clip_version", "a", {"media": "a"})
        self.review = self.h.record("cue_output_review", "review", {}, inputs=[self.version])
        self.plan = self.h.record("best3_strategy", "s", dict(decision=dict(
            strategy=self.strategy, experience=dict(signature=self.sig), hypothesis="swapped roles",
            earliest=dict(observation="actor not bound"))), inputs=[self.review])
        self.b = self.h.record("best3_video_candidate", "b", dict(path="b"), inputs=[self.plan])

    def compare(self, verdict, *, regression="none", candidate=None, verified=True):
        ranking = dict(presentation_order=[1, 0], comparison_status="verified" if verified else "unverified",
            versions={"A": {"R1": {"verdict": verdict}}, "B": {"R1": {"verdict": "conflict"}}},
            comparisons={"B>A": dict(regression=regression)}, resolved=verdict == "match")
        target = dict(id="roles")
        with mock.patch.object(self.h, "schedule_dream", wraps=self.h.schedule_dream) as schedule:
            seq = record_comparison(self.h, "s", review=self.review, candidate=candidate or self.b,
                plan=self.plan, version=self.version, strategy=self.strategy, paths=["a", "b"],
                winner="b" if ranking["resolved"] else "a", criteria=[target], target=target, ranking=ranking)
            schedule.assert_called_once()
        # Join the single worker only in this test; production never waits for it.
        from longvideoharness.dreaming.worker import _worker
        _worker.submit(lambda: None).result(timeout=8)
        return seq

    def test_supported_counterexample_and_withdrawal(self):
        source = self.compare("match")
        item, = lookup(self.next, self.sig)
        self.assertEqual("supported", item["outcome"])
        self.assertEqual("consider", advice([item])[0]["guidance"])
        seq = self.h.latest("repair_note", f"candidate/{self.b}")
        self.assertEqual([source], self.h.get(seq)["inputs"])
        self.h.dream()
        self.assertEqual(seq, self.h.latest("repair_note", f"candidate/{self.b}"))
        self.assertFalse(lookup(self.next, dict(self.sig, mode="grid2v")))
        self.compare("match", regression="major")
        item, = lookup(self.next, self.sig)
        self.assertEqual("counterexample", item["outcome"])
        self.assertEqual("avoid_repeating", advice([item])[0]["guidance"])
        self.compare("unclear", verified=False)
        self.assertFalse(lookup(self.next, self.sig))
        self.assertEqual("supported", self.h.get(seq)["data"]["experience"]["outcome"])

    def test_wrong_version_never_promoted(self):
        wrong = self.h.record("best3_video_candidate", "c", dict(path="c"), inputs=[self.plan])
        self.compare("match", candidate=wrong)
        self.assertEqual([], lookup(self.next, self.sig))

    def test_verified_failure_is_retrievable(self):
        self.compare("conflict")
        note, = lookup(self.next, self.sig)
        self.assertEqual("counterexample", note["outcome"])
