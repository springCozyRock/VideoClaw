import tempfile
import unittest
from pathlib import Path

from longvideoharness import Harness
from longvideoharness.spatial import export_memory, record_segment
from longvideoharness.adapters.spatial_videoclaw import opening


class SpatialTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=Harness(self.tmp.name)
        self.people={"A":"Actor A","B":"Actor B"}

    def add(self, n, rows, location="room"):
        source=self.store.record("script",str(n),{"line":"A approaches B"})
        selection=self.store.record("clip_selection",str(n),{"version":1})
        media=Path(self.tmp.name)/"frame.jpg"
        media.touch()
        refs=dict(S=dict(role="source",seq=source,text="A approaches B"),
                  F=dict(role="frame",seq=selection,media=str(media),seconds=1),
                  G=dict(role="frame",seq=selection,media=str(media),seconds=2))
        facts=[dict(subject="A",roles={"A":"actor","B":"partner"},need="blocking",state=state,
                    evidence=ref,text=text,quote="approaches" if state=="planned" else "") for state,ref,text in rows]
        return record_segment(self.store,scene=location,position=[1,n],participants=self.people,
                              facts=facts,evidence=refs,parents=[source,selection])

    def query(self,n,**opts):
        return self.store.retrieve(task="segment_opening",scene="room",entities=["A"],
                                   position=[1,n],need=["blocking"],**opts)["items"][0]

    def test_move_and_knowledge_cutoff(self):
        first=self.add(1,[("observed","F","A by door")])
        self.add(2,[("planned","S","A approaches B"),("observed","G","A by table")])
        self.assertEqual(self.query(3)["observed"]["text"],"A by table")
        self.assertEqual(self.query(2,as_of=first)["observed"]["text"],"A by door")
        self.assertEqual(self.query(2)["observed"]["text"],"A by door")
        self.store.record("clip_selection","2",{"version":2})
        self.assertEqual(self.query(3)["status"],"unknown")

    def test_reverse_and_omission(self):
        self.add(1,[("observed","F","A by door")])
        self.add(2,[("observed","G","A by door")])
        seg=dict(scene_id="room",segment_id="3",episode_number=1,segment_number=3,characters=["A"])
        constraints,_=opening(self.store,seg,"reverse angle",lambda *_:{"use":["R0"]})
        self.assertEqual(constraints,["A by door"])
        self.assertEqual(opening(self.store,seg,"A already by door",lambda *_:{"use":[]})[0],[])

    def test_closeup_plan_and_projection(self):
        self.add(1,[("observed","F","A by door"),("unclear","G","close-up hides location"),
                    ("planned","S","A approaches B")])
        r=self.query(2)
        self.assertEqual(r["status"],"unknown")
        self.assertEqual(r["observed"]["text"],"A by door")
        self.assertEqual(len(r["plans"]),1)
        folder=export_memory(self.store)
        self.assertEqual(len(list((folder/"entities").rglob("*.md"))),2)
        self.assertTrue((folder/"episodes/Ep1.md").exists())
        self.assertTrue(next((folder/"evidence").iterdir()).is_file())

    def test_scene_scope_and_budget(self):
        self.add(1,[("observed","F","A by door")],"other")
        self.assertIsNone(self.query(2)["observed"])
        result=self.store.retrieve(task="segment_opening",scene="room",entities=["A"],position=[1,2],budget=0)
        self.assertEqual(result["items"],[])
        self.assertTrue(result["gaps"])
