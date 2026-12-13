from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from core.harness_hooks import TracedClient
from longvideoharness import Harness, StageBlocked
from longvideoharness.adapters.videoclaw import VideoClaw


class SubmissionGateTest(TestCase):
    def test_swapped_attachments_block_before_paid_attempt(self):
        with TemporaryDirectory() as root:
            store = Harness(root)
            host = VideoClaw(store, root)
            api = mock.Mock()
            ctx = store.record("video_context", "shot", dict(text=["raise hands"], media=["1", "2"]))
            client = TracedClient(api, host, "shot", [ctx])
            with self.assertRaises(StageBlocked) as err:
                client.generate_video(prompt="raise hands", reference_image_paths=["2", "1"])
            api.generate_video.assert_not_called()
            plan, = err.exception.decision["repairs"]
            self.assertEqual(("recompile_context", ctx), (plan["action"], plan["target"]))
            with store.connect() as db:
                self.assertEqual(0, db.execute("SELECT count(*) FROM events WHERE kind='video_attempt'").fetchone()[0])
            client.generate_video(prompt="raise hands", reference_image_paths=["1", "2"])
            api.generate_video.assert_called_once()
            self.assertIn(ctx, [e["seq"] for e in store.lineage(client.success[0])])

    def test_rejected_keyframe_blocks_before_submission(self):
        with TemporaryDirectory() as root:
            host = VideoClaw(Harness(root), Path(root))
            row = dict(id="key", selected="a.png",
                       records={"a.png": dict(review=dict(is_acceptable=False))})
            with self.assertRaises(StageBlocked):
                host.video_inputs(dict(segment_id="s"), [row])
