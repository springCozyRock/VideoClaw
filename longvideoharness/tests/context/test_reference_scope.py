import json
import tempfile
import unittest
from pathlib import Path

from longvideoharness import Harness
from longvideoharness.diagnostics.detection.native import ancestors
from longvideoharness.diagnostics.detection.references import material_job, request_inputs, selected_job, source_rows, use_job
from longvideoharness.diagnostics.detection.scanner import present


class ReferenceScopeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name).resolve()
        self.store = Harness(self.root / "session")
        self.image = self.root / "reference.jpg"
        self.image.write_bytes(b"reference image version")

    def request(self, group=None, *, role="entity", brief=None, scope=None, look="bound-look"):
        asset = None
        if group:
            asset = self.store.record("asset", look, dict(
                group=group, entity="subject", summary="Recorded stable design.", media=str(self.image)))
        board = self.store.record("storyboard_saved", "seg", dict(
            segment_id="seg", scene_id="room", characters=["rabbit", "parent"],
            shots=[dict(unit_id="U1", content="Parent holds the child during a handstand.",
                        source_text="The child turns upside down.")]))
        material = dict(id="material", segment_id="seg", role=role, selected=str(self.image),
                        brief=brief if brief is not None else dict(look_id=look, purpose="Use the recorded design."))
        if scope is not None:
            material["reference_scope"] = scope
        mid = self.store.record("material", "material", dict(media=str(self.image), native=material),
                                inputs=[asset] if asset else [])
        request = self.store.record("video_attempt", "seg", dict(
            prompt="Render the parent and child doing the action.", seed=12,
            reference_image_paths=[str(self.image)]), inputs=[board, mid])
        return request_inputs(list(ancestors(self.store, request)), self.root), mid, board

    def test_environment_reference_keeps_its_role_in_a_populated_shot(self):
        segment, _, _ = self.request("settings", brief=dict(look_id="bound-look", purpose="Fix the empty bedroom layout."))
        reference = segment["images"][0]
        self.assertEqual("environment", reference["reference_scope"]["kind"])
        self.assertEqual("Fix the empty bedroom layout.", reference["reference_scope"]["purpose"])
        self.assertEqual("settings", reference["reference_scope"]["asset_group"])
        self.assertNotIn("handstand", reference["reference_scope"]["purpose"])
        task_reference = next(row for row in segment["uses"][0]["items"] if row["id"]==reference["id"])
        self.assertEqual(reference["reference_scope"], task_reference["reference_scope"])

    def test_identity_sheet_does_not_inherit_the_shot_action(self):
        segment, _, _ = self.request("characters")
        reference = segment["images"][0]
        self.assertEqual("character_identity", reference["reference_scope"]["kind"])
        self.assertEqual("Use the recorded design.", reference["reference_scope"]["purpose"])
        meta, images = present(segment["uses"][0]["items"])
        presented = next(row for row in json.loads(meta) if row["id"]==reference["id"])
        self.assertEqual(reference["reference_scope"], presented["reference_scope"])
        self.assertIn(str(self.image), images)

    def test_shot_reference_can_carry_action_and_composition(self):
        segment, _, _ = self.request(role="keyframe", brief="Show the inverted pose with both characters.")
        scope = segment["images"][0]["reference_scope"]
        self.assertEqual("shot_composition", scope["kind"])
        self.assertEqual("Show the inverted pose with both characters.", scope["purpose"])

    def test_explicit_action_reference_overrides_identity_default(self):
        original = dict(kind="action_pose", purpose="Ground the inverted handstand pose.")
        segment, _, _ = self.request("characters", scope=original)
        scope = segment["images"][0]["reference_scope"]
        self.assertEqual("action_pose", scope["kind"])
        self.assertEqual(original["purpose"], scope["purpose"])
        self.assertEqual("explicit_reference_scope", scope["basis"])
        self.assertNotIn("basis", original)

    def test_legacy_asset_names_do_not_establish_reference_responsibility(self):
        segment, _, _ = self.request(brief=dict(look_id="char_looks_like_identity", purpose="Reference for this shot."))
        self.assertEqual("unknown", segment["images"][0]["reference_scope"]["kind"])
        self.assertEqual("unrecorded", segment["images"][0]["reference_scope"]["basis"])

    def test_unrelated_ancestor_asset_does_not_classify_attachment(self):
        segment, _, _ = self.request("settings", brief=dict(look_id="different-look", purpose="Use this view."))
        self.assertEqual("unknown", segment["images"][0]["reference_scope"]["kind"])

    def test_selected_assets_and_material_jobs_expose_recorded_group(self):
        for group, expected in (("characters", "character_identity"), ("settings", "environment"), ("props", "prop")):
            with self.subTest(group=group):
                seq = self.store.record("asset", group, dict(group=group, summary="Stable description.",
                    media=str(self.image), native={}))
                task = selected_job(self.store.get(seq), self.root)
                self.assertTrue(all(row["reference_scope"]["kind"]==expected for row in task["items"]))
        _, mid, board = self.request("settings")
        task = material_job(self.store, mid, self.root, board)
        target = next(row for row in task["items"] if row["role"]=="entity")
        self.assertEqual("environment", target["reference_scope"]["kind"])

    def test_unrecorded_source_scope_is_not_copied_from_finished_keyframe(self):
        source = self.root / "source.jpg"
        source.write_bytes(b"an identity or style source")
        target = dict(id="frame", role="keyframe", seq=1, image=str(self.image), segment="seg", brief="Full action shot")
        origins = source_rows(dict(sources=[str(source)]), self.root, target)
        task = use_job(target, origins, [])
        self.assertNotIn("reference_scope", target)
        target_row = next(row for row in task["items"] if row["id"]=="frame")
        self.assertEqual("shot_composition", target_row["reference_scope"]["kind"])
        self.assertEqual("unknown", origins[0]["reference_scope"]["kind"])
        self.assertEqual("frame", origins[0]["source_for"])

    def test_legacy_first_frame_request_retains_its_product_role(self):
        board = self.store.record("storyboard_saved", "seg", dict(segment_id="seg", shots=[]))
        seq = self.store.record("video_attempt", "seg", dict(
            prompt="Animate this first frame.", image_path=str(self.image)), inputs=[board])
        segment = request_inputs(list(ancestors(self.store, seq)), self.root)
        reference = segment["images"][0]
        self.assertEqual("first_frame", reference["role"])
        self.assertEqual("shot_composition", reference["reference_scope"]["kind"])


if __name__=="__main__":
    unittest.main()
