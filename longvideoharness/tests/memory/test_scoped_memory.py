import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from longvideoharness import Harness
from longvideoharness.adaptive import applies_to_segment, prepare_scene
from longvideoharness.adapters.spatial_videoclaw import observe, opening
from longvideoharness.diagnostics.detection.scanner import check
from longvideoharness.spatial import export_memory


class ScopedMemoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Harness(tmp.name)

    def test_source_anchor_is_distinct_from_visible_shots(self):
        sources = {"a/u":"The cup is glass.","b/u":"She inspects it.","c/u":"Eyes close."}
        visuals = {"a/u":"face close-up","b/u":"the clear cup fills frame","c/u":"eyes"}
        answer = dict(unit="a/u",quote="cup is glass",visible_units=[dict(unit="b/u",evidence="cup fills frame")])
        note = prepare_scene(self.store,"sc","k",sources,lambda _:answer,"mock",visuals=visuals)
        data = self.store.get(note)["data"]
        for sid in "abc":
            seg = dict(segment_id=sid,shots=[dict(unit_id="u")])
            self.assertEqual(applies_to_segment(data,seg),sid=="b")
            self.assertEqual(applies_to_segment(dict(unit="a/u"),seg),sid=="a")

    def test_room_only_observation_and_opening(self):
        seg = dict(segment_id="one",episode_number=1,segment_number=1,scene_id="room",
                   characters=[],shots=[],visual_plan={"sources":[dict(look_id="setting_001_00")]})
        clip = self.store.record("clip_selection","one",{"media":"fake"})
        frame = self.store.path.parent/"1.jpg"
        frame.write_bytes(b"fixture")
        fact = dict(subject="setting_001_00",roles={"setting_001_00":"landmark"},need="blocking",
                    text="The desk is beside the window.",evidence="F0",state="observed")
        with patch("longvideoharness.adapters.spatial_videoclaw.frames",return_value=[(0,frame)]), patch(
                "longvideoharness.adapters.spatial_videoclaw.contact_sheet",return_value=frame):
            observe(self.store,seg,clip,lambda *_:{"facts":[fact]})
        next_seg = dict(seg,segment_id="two",segment_number=2)
        text,_ = opening(self.store,next_seg,"room",lambda *_:{"use":["R0"]})
        self.assertEqual(text,[fact["text"]])
        first = export_memory(self.store)
        self.store.record("unrelated","marker",{})
        self.assertEqual(export_memory(self.store),first)

    def test_join_requires_both_sides_with_within_segment_comparisons_allowed(self):
        items = [dict(id=k,segment=s,image="sample") for k,s in (("1","A"),("2","A"),("3","B"))]
        finding = dict(attribution_tags=['action discontinuity at the join'],expected="Continuous motion",severity="moderate",subject="actor",observation="motion",evidence=[
            dict(id="1",observed="first pose"),dict(id="2",observed="second pose")])
        result = dict(results=[dict(dimension="MV-C4",status="detected",reason="changed",findings=[finding])])
        with self.assertRaises(ValueError):
            check(result,["MV-C4"],items,cross_segment=True)
        check(result,["MV-C4"],items[:2])
        finding["evidence"][1]["id"] = "3"
        check(result,["MV-C4"],items,cross_segment=True)
