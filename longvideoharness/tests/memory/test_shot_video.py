from concurrent.futures import Future
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from longvideoharness import Harness
from longvideoharness.adapters.shot_video import index_designs, prepare
from longvideoharness.adapters.videoclaw import VideoClaw
from longvideoharness.memory.l1_context.reference_checks import SegmentChecks
from longvideoharness.memory.l3_representations.spatial import record_segment


class ShotVideoTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.h = Harness(temp.name)
        self.host = VideoClaw(self.h, self.root)
        for key in ("plain", "uniform", "rear", "front", "side"):
            (self.root / key).write_bytes(key.encode())
        self.cast = [dict(entity_id="a", id=k, name="Anna · " + k.title(), selected=k,
                          description=k + " clothing") for k in ("plain", "uniform")]
        self.scene = dict(id="rear", selected="rear", scene_view=dict(scene_id="room",
                          viewpoint="reverse", shot_scale="wide", landmarks=["lamp"], verified=True))
        self.ids = index_designs(self.host, dict(characters=self.cast, settings=[self.scene]))
        self.brief = dict(look_id="plain", character_id="a", purpose="identity")
        self.seg = dict(segment_id="s2", scene_id="room", episode_number=1, segment_number=2,
                        generation_mode="multiref2v", visual_plan=dict(sources=[self.brief]), characters=["Anna"],
                        shots=[dict(unit_id="U1", content="Wait.", visible_cast=[dict(entity_id="a", name="Anna")])])
        self.materials = [dict(id="ref", role="entity", brief=self.brief, selected="plain")]
        self.source = self.h.record("clip_selection", "s1", {"media": "first.mp4"})

    def run_context(self, **opts):
        return prepare(self.host, self.seg, self.materials, **dict({"media_slots": 3}, **opts))[2]

    def observe(self, **opts):
        params = dict(segment="s1", scene="room", source=self.source, position=[1, 1, 1],
                      action="wait", roles={"actor": "a"}, phase="completed", seconds=1,
                      changes=[dict(entity="a", field="blocking", value="Anna stands at the lamp."),
                               dict(entity="a", field="look_id", value="uniform")])
        return self.h.record_event(**dict(params, **opts))

    def test_order_owned_by_host_and_look_owned_by_shot(self):
        self.observe()
        self.seg["shots"].append(dict(unit_id="U2", content="Return.", visible_cast=[
            dict(entity_id="a", look_id="plain")]))
        before = deepcopy([self.seg, self.materials])
        seg, rows, ctx = prepare(self.host, self.seg, self.materials, media_slots=2)
        self.assertEqual(before, [self.seg, self.materials])
        self.assertEqual(["plain", str(self.root / "uniform")], [r["selected"] for r in rows])
        self.assertEqual(seg["visual_plan"]["sources"], [r["brief"] for r in rows])
        self.assertEqual([["U2"], ["U1"]], [s["units"] for s in ctx["role_slots"]])
        self.assertIn("at the lamp", ctx["constraints"][0])
        self.assertNotIn("at the lamp", str(self.run_context_with_break()["constraints"]))

    def run_context_with_break(self):
        self.seg["time_jump"] = True
        return self.run_context()

    def test_explicit_shot_change_and_no_backward_leak(self):
        self.seg["shots"][0]["world_events"] = [dict(action="change", phase="completed",
            roles={"actor": "a"}, changes=[dict(entity="a", field="look_id", value="uniform")])]
        self.seg["shots"].append(dict(unit_id="U2", content="Sit.", visible_cast=[dict(entity_id="a")]))
        ctx = self.run_context(media_slots=1)
        self.assertEqual({"U1": {"a": "plain"}, "U2": {"a": "uniform"}}, ctx["shots"])
        self.assertEqual(["U2"], ctx["text_only"][0]["units"])
        self.assertIn("media_slots", [g["reason"] for g in ctx["gaps"]])
        self.assertFalse(ctx["additions"])
        self.assertFalse(self.h.events(position=[1, 3, 1]))

    def test_rejected_supplement_never_attached_and_budget_is_enforced(self):
        self.observe()
        self.cast[1]["records"] = {"uniform": {"review": {"is_acceptable": False}}}
        self.host.assets(dict(characters=self.cast))
        ctx = self.run_context()
        self.assertFalse(ctx["additions"])
        self.assertEqual("uniform", ctx["text_only"][0]["look_id"])
        self.assertIn("unavailable_reference", [g["reason"] for g in ctx["gaps"]])
        brief = self.h.before_step(task="shot_video", segment=self.seg,
                                   materials=self.materials, budget=0)
        self.assertFalse(brief["constraints"])
        self.assertFalse(brief["role_slots"])
        self.assertFalse(brief["text_only"])
        self.assertIn("text_budget", [g["reason"] for g in brief["gaps"]])

    def test_reverse_angle_does_not_inherit_screen_coordinates(self):
        self.observe(changes=[dict(entity="a", field="blocking", value="Anna stands screen-left.")])
        self.seg["shots"][0].update(viewpoint="reverse", shot_scale="wide")
        ctx = self.run_context()
        self.assertNotIn("screen-left", str(ctx["constraints"]))
        self.assertIn("screen_relative", [g["reason"] for g in ctx["gaps"]])

    def test_view_scale_landmarks_and_approval(self):
        shot = self.seg["shots"][0]
        shot.update(viewpoint="reverse", shot_scale="wide", landmarks=["lamp"])
        self.seg["shots"].append(dict(shot, unit_id="U2"))
        ctx = self.run_context(media_slots=2)
        self.assertIn("Shot 2", ctx["additions"][0]["purpose"])
        self.assertFalse(ctx["gaps"])
        self.assertEqual([str(self.root / "rear")], [r["media"] for r in ctx["additions"]])
        for change in [dict(viewpoint="front"), dict(shot_scale="close-up"), dict(landmarks=["door"])]:
            self.seg["shots"] = [dict(shot, **change)]
            ctx = self.run_context()
            self.assertFalse(ctx["additions"])
            self.assertIn("missing_view", [g["reason"] for g in ctx["gaps"]])
        self.seg["shots"] = [shot]
        self.assertFalse(self.run_context(eligible=lambda p: False)["additions"])
        (self.root / "rear").write_bytes(b"swapped")
        self.assertFalse(self.run_context()["additions"])

    def test_frame_retrieval_requires_evidence_and_matching_look(self):
        info = dict(source=self.source, scene="room", media=self.root / "front", position=[1, 1, 1],
                    viewpoint="front", shot_scale="wide", looks=["uniform"], crop=[0, 0, .6, .6])
        with self.assertRaises(ValueError):
            self.h.register_view(**info, verified=True)
        query = dict(task="visual_memory", scene="room", position=[1, 2, 1], viewpoint="front",
                     shot_scale="close-up", looks=["uniform"])
        self.h.register_view(**info, verified=False, seconds=1)
        self.assertFalse(self.h.retrieve(**query)["items"])
        v = self.h.register_view(**info, verified=True, seconds=1)
        self.assertEqual(v, self.h.retrieve(**query)["items"][0]["seq"])
        self.assertFalse(self.h.retrieve(**dict(query, looks=["plain"]))["items"])
        self.assertFalse(self.h.retrieve(**dict(query, position=[1, 1, 1]))["items"])
        self.h.record("clip_selection", "s1", {"media": "other"})
        self.assertFalse(self.h.retrieve(**query)["items"])
        self.assertTrue(self.h.retrieve(**query, as_of=v)["items"])

    def test_follow_one_receiver_to_the_current_holder(self):
        self.h.record_event(segment="s1", scene="room", source=self.source, position=[1, 1, 1],
            action="transfer", roles=dict(giver="b", receiver="a", object="jade"), phase="completed", seconds=1)
        self.assertIn("jade is held by a", str(self.run_context()["constraints"]))
        self.h.record_event(segment="s1", scene="room", source=self.source, position=[1, 1, 2],
            action="transfer", roles=dict(giver="a", receiver="b", object="jade"), phase="completed", seconds=2)
        self.assertNotIn("jade", str(self.run_context()["constraints"]))

    def test_unlabelled_transformation_changes_only_its_subject_after_the_cut(self):
        designs = [
            dict(id="a0", entity_id="a", name="Iris · Iris", description="linen fishing hat and brown feathers"),
            dict(id="a1", entity_id="a", name="Iris · Silver Queen", description="silver gloves"),
            dict(id="b0", entity_id="b", name="Rex · Rex", description="a shaggy dog"),
            dict(id="b1", entity_id="b", name="Rex · Sparrow", description="small brown feathers")]
        self.host.assets(dict(characters=designs))
        self.seg["visual_plan"]["sources"] = [dict(look_id=k) for k in ("a0", "b1")]
        actions = ["Silver Queen runs beside Rex.",
                   "Rex shimmers, transforming from a dog into a small brown feathered bird with brown feathers.",
                   "A bell rings.", "She reverts to her original form with the linen fishing hat."]
        self.seg["shots"] = [dict(unit_id=str(i), content=text) for i, text in enumerate(actions)]
        ctx = self.run_context()
        self.assertEqual({"a": "a1", "b": "b0"}, ctx["shots"]["1"])
        self.assertEqual({"a": "a1", "b": "b1"}, ctx["shots"]["2"])
        self.assertEqual({"a": "a0", "b": "b1"}, ctx["shots"]["3"])

    def test_later_shots_in_current_take_never_see_its_own_old_frames(self):
        ref = self.h.record("clip_selection", "s2", {"media": "old.mp4"})
        self.h.register_view(source=ref, media=self.root / "side", scene="room", viewpoint="side",
                             position=[1, 2, 1], shot_scale="wide", seconds=1, verified=True)
        self.seg["shots"].append(dict(unit_id="U2", content="Reverse.", viewpoint="side", shot_scale="wide"))
        self.assertIn("missing_view", [g["reason"] for g in self.run_context()["gaps"]])

    def test_later_time_jump_and_plan_conflict(self):
        self.observe()
        self.h.record("storyboard_saved", "s2", dict(time_jump=True), position=[1, 2])
        before = self.h.state_at(entity="a", fields=["look_id"], position=[1, 3, 1])
        self.assertIsNone(before["fields"]["look_id"]["value"])
        self.h.record("storyboard_saved", "s2", {}, position=[1, 2])
        board = self.h.record("storyboard_saved", "s1", {}, position=[1, 1])
        self.observe(source=board, changes=[dict(entity="a", field="look_id", value="plain")])
        self.assertIn("plan_conflict", [g["reason"] for g in self.run_context()["gaps"]])

    def test_pending_observation_and_retry_pinning(self):
        checks = SegmentChecks(self.host, {}, True)
        checks.structured = True
        clip = dict(id="s1", scene_id="room", spatial_observation={"status": "pending"})
        checks.observations[1, 1] = (("task", Future()), clip, {"a"})
        self.assertEqual("observation_pending", checks.await_previous(self.seg, timeout=0))
        self.assertIsNone(checks.await_previous(dict(self.seg, scene_id="square"), timeout=0))
        insert = dict(self.seg, shots=[dict(unit_id="insert", content="Room.", visible_cast=[])])
        self.assertIsNone(checks.await_previous(insert, timeout=0))
        self.assertIsNone(checks.await_previous(dict(self.seg, segment_number=3), timeout=0))
        opts = dict(pin=True, prior=["s1"])
        first = self.run_context(**opts)
        self.observe()
        self.assertEqual(first, self.run_context(**opts))
        fresh = self.run_context(**opts, regenerate=True)
        self.assertIn("at the lamp", str(fresh["constraints"]))
        self.h.record("clip_selection", "s1", {"media": "different.mp4"})
        latest = self.run_context(**opts)
        self.assertNotIn("at the lamp", str(latest["constraints"]))
        self.assertNotEqual(first["seq"], latest["seq"])

    def test_pinned_supplement_cannot_be_overwritten_before_submission(self):
        self.observe()
        ctx = self.run_context(pin=True)
        media = ["plain", "uniform"]
        seq = self.h.record("video_context", "s2", dict(media=media, supplements=ctx["additions"]),
                            inputs=[ctx["seq"]])
        (self.root / "uniform").write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "Pinned reference"):
            self.host.before_submit(seq, dict(reference_image_paths=media))
        with self.assertRaisesRegex(ValueError, "Pinned reference"):
            self.run_context(pin=True)

    def test_spatial_handover_and_unclear_exit(self):
        people = {"a": "Anna", "b": "Bea", "jade": "jade"}
        roles = dict(giver="a", receiver="b", object="jade")
        evidence = {k: dict(role="frame", seq=self.source, seconds=i, media="frame")
                    for i, k in enumerate("FG")}
        first = dict(state="observed", need="interaction", text="Anna gives Bea the jade.",
                     event=dict(action="transfer", phase="completed", roles=roles),
                     subject="a", roles={v: k for k, v in roles.items()}, evidence="F")
        last = dict(first, event=None, state="unclear", evidence="G")
        record_segment(self.h, scene="room", position=[1, 1], participants=people,
                       parents=[self.source], evidence=evidence, facts=[last, first])
        self.assertEqual("b", self.h.state_at(entity="jade", fields=["holder"],
                         position=[1, 2, 1])["fields"]["holder"]["value"])
        self.assertNotIn("gives", str(self.run_context()["constraints"]))
