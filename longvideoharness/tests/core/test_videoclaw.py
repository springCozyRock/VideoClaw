import copy
import tempfile
import unittest
from pathlib import Path
from longvideoharness import Harness
from longvideoharness.adapters.videoclaw import VideoClaw


class VideoClawContract(unittest.TestCase):
    def test_original_inputs_and_prepared_context(self):
        with tempfile.TemporaryDirectory() as root:
            h = Harness(root)
            adapter = VideoClaw(h,root)
            look = dict(id="hero1",entity_id="hero",description="青绿色古装",selected="v1.png")
            selected = adapter.assets({"characters":[look]})
            seg = dict(segment_id="s",episode_number=1,segment_number=1,generation_mode="multiref2v",
                       visual_plan={"sources":[{"look_id":"hero1"}]},
                       shots=[{"unit_id":"u","content":"她穿深红色宫装。","source_text":"登车。"}])
            ctx, refs = adapter.context([seg],selected)
            self.assertTrue(any(x.get("check",{}).get("status")=="needs_review" for x in ctx["segments"]))
            frozen = h.record("review_request","r",ctx,inputs=refs)
            materials = [dict(id="m",selected="v1.png",brief={"look_id":"hero1"})]
            before = adapter.video_context(seg,materials)
            h.dream()
            self.assertEqual(before,adapter.video_context(seg,materials))
            self.assertEqual(before[1],[selected["hero1"]])
            adapter.assets({"characters":[dict(look,selected="v2.png")]})
            self.assertEqual(([],[]),adapter.video_context(seg,materials))
            self.assertEqual(h.get(frozen)["data"],ctx)
            self.assertEqual(h.get(selected["hero1"])["data"]["media"],str(Path(root).resolve()/"v1.png"))
