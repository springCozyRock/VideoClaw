from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, mock

from longvideoharness.diagnostics.repair.video_choices import schedule_video_choices
from longvideoharness import Harness
from longvideoharness.adapters.videoclaw import VideoClaw
from longvideoharness.cue_ahead import cue


class VideoChoicePriorityTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Harness(temporary.name)
        self.memory = VideoClaw(self.store, self.root)
        self.baseline = str(self.root / "original.mp4")
        Path(self.baseline).write_bytes(b"original")
        self.native = dict(submitted_prompt="original request", params={"model": "wan-test"})
        self.clip = dict(selected=self.baseline, records={self.baseline: self.native})
        self.version = self.store.record("clip_version", self.baseline, {"media": self.baseline})

    def test_higher_impact_plan_is_tried_first_and_all_known_requirements_are_compared(self):
        targets = [dict(id=name, requirement=name) for name in ("minor", "medium", "critical")]
        review = self.store.record("cue_output_review", "r", dict(
            targets=targets,
            results=[dict(id=target["id"], status="conflict", observation="visible") for target in targets],
        ))
        ticket = cue(self.store, "review", [], lambda _: dict(review=review))
        ticket[1].result(timeout=5)
        done = Event()

        def strategy(memory, segment, native, review, observed, target):
            importance = dict(minor="low", medium="medium", critical="high")[target["id"]]
            return review, dict(action="repair", impact=importance, target={"field": "prompt"},
                                change=target["id"], fixed="identity and other requirements")

        def render(**request):
            Path(request["save_path"]).write_bytes(b"candidate")

        def compare(paths, criteria, store):
            self.assertEqual(targets, criteria)
            done.set()
            return dict(best="B", resolved=True, reason="all requirements preserved")

        with mock.patch("longvideoharness.diagnostics.repair.video_choices.live_strategy", side_effect=strategy), mock.patch(
            "longvideoharness.diagnostics.repair.video_choices.rank_videos", side_effect=compare
        ), mock.patch("core.production_media.usable_video", side_effect=lambda path: Path(path).is_file()), mock.patch(
            "models.video_client.VideoClient.generate_video", side_effect=render
        ) as generate:
            schedule_video_choices(self.memory, dict(segment_id="s"), self.clip, self.version, ticket,
                                   dict(video_model="wan-test"))
            self.assertTrue(done.wait(5))
            key = self.clip["best3_video"]["key"]
            cue(self.store, "video-choices", [key], lambda _: self.fail("Unexpected second job"))[1].result(timeout=5)
            self.assertEqual(1, generate.call_count)
            self.assertIn("critical", generate.call_args.kwargs["prompt"])

    def test_low_impact_plan_is_recorded_without_automatic_video_submission(self):
        review = self.store.record("cue_output_review", "r", dict(
            targets=[dict(id="minor", requirement="minor detail")],
            results=[dict(id="minor", status="conflict", observation="minor detail")],
        ))
        ticket = cue(self.store, "review", [], lambda _: dict(review=review))
        ticket[1].result(timeout=5)
        examined = Event()

        def strategy(*args):
            examined.set()
            return review, dict(action="repair", impact="low", target={"field": "prompt"}, change="minor", fixed="rest")

        with mock.patch("longvideoharness.diagnostics.repair.video_choices.live_strategy", side_effect=strategy), mock.patch(
            "models.video_client.VideoClient.generate_video"
        ) as generate:
            schedule_video_choices(self.memory, dict(segment_id="s"), self.clip, self.version, ticket,
                                   dict(video_model="wan-test"))
            self.assertTrue(examined.wait(5))
            key = self.clip["best3_video"]["key"]
            cue(self.store, "video-choices", [key], lambda _: self.fail("Unexpected second job"))[1].result(timeout=5)
            generate.assert_not_called()
