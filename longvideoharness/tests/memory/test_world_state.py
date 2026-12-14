from tempfile import TemporaryDirectory
from unittest import TestCase

from longvideoharness import Harness
from longvideoharness.adapters.videoclaw import VideoClaw


class WorldStateTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.h = Harness(tmp.name)
        self.roles = dict(giver="a", receiver="b", object="jade")
        self.source = self.h.record("clip_selection", "s1", {"media": "chosen.mp4"})
        self.query = dict(entity="jade", position=[1, 2, 1], fields=["holder"])

    def transfer(self, phase="completed", **options):
        details = dict(segment="s1", position=[1, 1, 2], scene="room", source=self.source,
                       action="transfer", roles=self.roles, phase=phase, seconds=2, event_id="gift")
        return self.h.record_event(**dict(details, **options))

    def holder(self, **opts):
        return self.h.state_at(**dict(self.query, **opts))["fields"]["holder"]["value"]

    def test_event_is_directional_and_requires_completion(self):
        start = self.transfer("started", position=[1, 1, 1], seconds=1)
        end = self.transfer()
        self.assertIsNone(self.holder(as_of=start))
        self.assertIsNone(self.holder(position=[1, 1, 2]))
        self.assertEqual("b", self.holder(position=[1, 1, 3]))
        result = self.h.events(position=[1, 3, 1], roles={"receiver": "b"}, action="transfer",
                               phase="completed", event_id="gift")
        self.assertEqual([end], [r["seq"] for r in result])
        self.assertFalse(self.h.events(position=[1, 2, 1], roles={"giver": "b"}))
        self.transfer("ongoing", position=[1, 1, 3], seconds=3)
        self.assertIsNone(self.holder())

    def test_reselection_replay_and_evidence(self):
        seq = self.transfer()
        self.h.record("clip_selection", "s1", {"media": "replacement.mp4"})
        self.assertIsNone(self.holder())
        self.assertEqual("b", self.holder(as_of=seq))
        with self.assertRaises(ValueError):
            self.transfer()
        candidate = self.h.record("clip_version", "s1", {})
        with self.assertRaises(ValueError):
            self.transfer(source=candidate)
        with self.assertRaises(ValueError):
            self.transfer(segment="s2")

    def test_plans_and_coappearance_are_not_observations(self):
        host = VideoClaw(self.h, self.h.path.parent)
        shot = dict(unit_id="U001", content="two people", visible_cast=[dict(entity_id=k) for k in "ab"])
        seg = dict(scene_id="bed", segment_id="s1", episode_number=1, segment_number=1, shots=[shot])
        host.segment(seg, {}, "saved")
        self.assertFalse(self.h.events(position=[1, 2, 1], action="transfer"))
        shot["world_events"] = [dict(action="transfer", roles=self.roles, phase="completed")]
        host.segment(seg, {}, "saved")
        self.assertEqual("b", self.h.state_at(**self.query)["plans"]["holder"]["value"])
        self.assertIsNone(self.holder())
        host.segment(dict(seg, shots=[]), {}, "saved")
        self.assertNotIn("holder", self.h.state_at(**self.query)["plans"])

    def test_scene_local_values_and_explicit_storyline(self):
        self.transfer(continuity_id="main")
        self.assertIsNone(self.holder(position=[2, 1, 1]))
        self.assertEqual("b", self.holder(position=[2, 1, 1], continuity_id="main"))
        self.assertIsNone(self.holder(continuity_id="flashback"))
        self.h.record_event(segment="s1", position=[1, 1, 1], source=self.source, scene="room",
            action="move", phase="completed", roles={"actor": "a"}, seconds=2,
            changes=[dict(entity="a", field="blocking", value="by window"),
                     dict(entity="a", field="look_id", value="green")])
        q = dict(entity="a", fields=["blocking", "look_id"], position=[1, 2, 1])
        self.assertEqual("by window", self.h.state_at(**q, scene="room")["fields"]["blocking"]["value"])
        changed = self.h.state_at(**q, scene="garden")["fields"]
        self.assertIsNone(changed["blocking"]["value"])
        self.assertEqual("green", changed["look_id"]["value"])
