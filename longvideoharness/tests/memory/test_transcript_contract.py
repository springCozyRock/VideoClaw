import tempfile
import unittest
from longvideoharness import Harness
from longvideoharness.dreaming import prepare


class Contract(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.h = Harness(tmp.name)

    def test_version_and_historical_note(self):
        h = self.h
        def asset(summary):
            return h.record("asset","look",dict(summary=summary),entities=["hero"])
        a = asset("green")
        n = h.record("note","review",dict(summary="use green",task="review"),inputs=[a],entities=["hero"])
        b = asset("red")
        self.assertEqual(b,asset("red"))
        self.assertNotEqual(a,asset("green"))
        def items(cutoff):
            return {r["seq"] for r in h.retrieve(task="review",entities=["hero"],as_of=cutoff)["items"]}
        self.assertEqual({a,n},items(n))
        self.assertEqual({b},items(b))

    def test_story_order_scope_and_background_cursor(self):
        h = self.h
        for i in (2,1):
            h.record("story_event",str(i),dict(summary=f"event {i}"),entities=["a","b"],position=[1,i])
        for entity in ("a","b"):
            result = h.retrieve(task="plot",entities=[entity],position=[1,1])
            self.assertEqual(["event 1"],[x["text"] for x in result["items"]])
        self.assertEqual(1,h.dream(1)["prepared"])
        self.assertEqual(1,h.dream()["prepared"])
        self.assertEqual(0,h.dream()["processed"])

    def test_conflict_with_and_without_costume_change(self):
        d = dict(character_bindings=[dict(seq=1,description="wearing a cyan-green cross-collar ancient costume")],
                 summary="她身穿深红色宫装。")
        event = dict(kind="story_event",seq=2,entities=["hero"],data=d)
        self.assertEqual("needs_review",prepare(event)["checks"][0]["status"])
        d["source_text"] = "她换上了深红色宫装。"
        self.assertEqual([],prepare(event)["checks"])
