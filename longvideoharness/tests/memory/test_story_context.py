"""Shot participants, temporal cutoffs, source versions and context budgets."""
from tempfile import TemporaryDirectory
from unittest import TestCase

from longvideoharness import Harness, StageBlocked
from longvideoharness.adapters.videoclaw import VideoClaw
from longvideoharness.memory.l3_representations.spatial import record_segment
from longvideoharness.memory.l4_transcripts.store import encode


class StoryContext(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.h = Harness(tmp.name)
        self.host = VideoClaw(self.h, tmp.name)
        self.assets = self.host.assets({"characters": [
            dict(id=x, entity_id=x, description="rabbit " + x, selected=x + ".png")
            for x in ("big", "small")]})
        self.seg = dict(episode_number=1, segment_number=1, segment_id="s1", scene_id="room",
                        visual_plan=dict(sources=[dict(look_id=x) for x in self.assets]),
                        shots=[dict(unit_id="u1", visible_cast=[dict(entity_id="small")],
                                    content="Small raises paws"),
                               dict(unit_id="u2", visible_cast=[dict(entity_id="big")],
                                    performance_beats=[dict(actor_look_id="big", action="raises paws")],
                                    content="Big raises paws"),
                               dict(unit_id="u3", visible_cast=[dict(entity_id=x) for x in self.assets],
                                    content="They look at each other")])

    def test_two_views_same_events_and_removed_shot(self):
        _, shots = self.host.segment(self.seg, self.assets, "reviewed")
        second = self.h.get(shots[1])["data"]
        self.assertEqual([self.assets["big"]], second["asset_refs"])
        self.assertEqual("big", second["actions"][0]["entity_id"])
        result = self.h.retrieve(task="entity_timeline", entities=["big"], position=[1, 1, 2])
        self.assertEqual([shots[1]], [i["seq"] for i in result["items"]])
        query = dict(task="story_events", entities=["big", "small"])
        self.assertEqual([shots[2]], [i["seq"] for i in self.h.retrieve(**query)["items"]])
        self.host.segment(dict(self.seg, shots=self.seg["shots"][:2]), self.assets, "reviewed")
        self.assertFalse(self.h.retrieve(**query)["items"])
        self.assertEqual(shots[2], self.h.retrieve(**query, as_of=shots[2])["items"][0]["seq"])

    def test_unknown_cast_does_not_assert_participation(self):
        self.host.segment(dict(self.seg, shots=[dict(unit_id="u1", content="reaction")]),
                          self.assets, "reviewed")
        self.assertFalse(self.h.retrieve(task="entity_timeline", entities=["big"])["items"])

    def test_compiled_context_uses_only_the_past_and_pins_assets(self):
        self.host.segment(self.seg, self.assets, "reviewed")
        ctx = self.h.before_step(key="q", task="continuity_review", entities=["big"],
                                 scene="room", position=[1, 1, 3], references=list(self.assets.values()),
                                 media_slots=1, budget=1800)
        self.assertEqual([self.assets["small"]], [g["seq"] for g in ctx["gaps"]])
        self.assertEqual(["Big raises paws"], [i["text"] for i in ctx["items"] if i["kind"] == "story_event"])
        self.assertLessEqual(len(encode(ctx["items"])), 1800)
        self.assertEqual([i["seq"] for i in ctx["items"]], self.h.get(ctx["seq"])["inputs"])

    def test_observation_invalidated_by_reselection(self):
        v = self.h.record("clip_selection", "s1", {"media": "a"})
        obs = record_segment(self.h, position=[1, 1], scene="room", participants={"big": "Big"},
            facts=[dict(subject="big", roles={"big": "actor"}, need="blocking",
                        evidence="frame", text="by window", state="observed")],
            evidence=dict(frame=dict(role="frame", media="a", seq=v, seconds=2)), parents=[v])
        query = dict(task="entity_timeline", entities=["big"])
        self.assertEqual("observed", self.h.retrieve(**query)["items"][0]["state"])
        self.h.record("clip_selection", "s1", {"media": "b"})
        self.assertFalse(self.h.retrieve(**query)["items"])
        self.assertEqual(obs, self.h.retrieve(**query, as_of=obs)["items"][0]["seq"])

    def test_invalid_actor_blocked_on_reviewed_board_only(self):
        self.seg["shots"][1]["performance_beats"][0]["actor_look_id"] = "small"
        self.host.segment(self.seg, self.assets, "draft")
        with self.assertRaises(StageBlocked) as err:
            self.host.segment(self.seg, self.assets, "reviewed")
        plan, = err.exception.decision["repairs"]
        self.assertEqual(("patch_shot", "u2"), (plan["action"], plan["unit"]))
