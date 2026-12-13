import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from longvideoharness import Harness
from longvideoharness.diagnostics.detection.manifest import load_manifest
from longvideoharness.diagnostics.detection.storyboard_inputs import storyboard_job


class ReferenceScopeInputTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name).resolve()
        self.store = Harness(self.root / "session")
        self.image = self.root / "reference.jpg"
        self.image.write_bytes(b"selected reference version")
        self.movie = self.root / "episode.mp4"
        self.movie.write_bytes(b"episode version")

    def board(self, bindings, selected):
        data = dict(segment_id="segment", scene_id="room", visual_plan=dict(sources=bindings),
                    shots=[dict(unit_id="U1", content="Both characters embrace.",
                                source_text="The parent embraces the child.")])
        seq = self.store.record("storyboard_saved", "segment", data, inputs=list(selected.values()))
        return storyboard_job(self.store, seq, [seq], selected)

    def manifest(self, assets, attachments):
        document = dict(episodes=[dict(episode=1, media=self.movie.name, selected_assets=assets,
            segments=[dict(id="segment", start=0, end=4, source="The parent embraces the child.",
                           storyboard="Both characters embrace.", attachments=attachments)])])
        path = self.root / "manifest.json"
        path.write_text(json.dumps(document))
        timeline = dict(path=str(self.movie), cache=str(self.root / "cache"), sha256="media-version")
        with patch("longvideoharness.diagnostics.detection.manifest.duration", return_value=4), \
             patch("longvideoharness.diagnostics.detection.manifest.timeline", return_value=timeline), \
             patch("longvideoharness.diagnostics.detection.manifest.frames", return_value=[(0, self.image)]), \
             patch("longvideoharness.diagnostics.detection.alignment.observed_cuts", return_value=[]):
            return load_manifest(self.store, path)[0][0]

    def test_storyboard_binding_preserves_environment_and_identity_responsibilities(self):
        selected = {}
        for key, group in (("room-look", "settings"), ("parent-look", "characters")):
            selected[key] = self.store.record("asset", key, dict(
                group=group, summary="Recorded design", media=str(self.image), native={}))
        bindings = [dict(look_id="room-look", purpose="Fix the empty room layout."),
                    dict(look_id="parent-look", purpose="Preserve identity and costume.")]
        task = self.board(bindings, selected)
        plans = [row for row in task["items"] if row["role"]=="planned_binding"]
        designs = [row for row in task["items"] if row["role"]=="bound_design"]
        self.assertEqual(["environment", "character_identity"], [row["reference_scope"]["kind"] for row in designs])
        self.assertEqual(bindings, [row["text"] for row in plans])
        self.assertEqual([row["reference_scope"] for row in plans], [row["reference_scope"] for row in designs])
        self.assertEqual("Fix the empty room layout.", plans[0]["reference_scope"]["purpose"])

    def test_storyboard_use_scope_can_override_asset_default(self):
        asset = self.store.record("asset", "parent-look", dict(group="characters", summary="Design sheet",
            media=str(self.image), native=dict(reference_scope=dict(kind="character_identity", purpose="Identity"))))
        binding = dict(look_id="parent-look", purpose="Show the inverted pose.",
                       reference_scope=dict(kind="action_pose", purpose="Ground this pose.", unit_ids=["U1"]))
        task = self.board([binding], {"parent-look": asset})
        design = next(row for row in task["items"] if row["role"]=="bound_design")
        self.assertEqual("action_pose", design["reference_scope"]["kind"])
        self.assertEqual(["U1"], design["reference_scope"]["unit_ids"])
        self.assertNotIn("basis", binding["reference_scope"])

    def test_missing_storyboard_asset_keeps_unknown_scope(self):
        task = self.board([dict(look_id="char_looks_like_identity", purpose="Reference")], {})
        plan = next(row for row in task["items"] if row["role"]=="planned_binding")
        self.assertEqual("unknown", plan["reference_scope"]["kind"])
        self.assertFalse(any(row["role"]=="bound_design" for row in task["items"]))

    def test_manifest_preserves_explicit_asset_and_use_scope(self):
        asset = dict(id="room", media=self.image.name, group="settings", brief="Empty bedroom.")
        attachment = dict(role="reference_image", media=self.image.name, brief="Fix room layout.",
            reference_scope=dict(kind="environment", purpose="Keep this empty environment.", unit_ids=["U1"]),
            source_asset_ids=["room"])
        segment = self.manifest([asset], [attachment])
        selected = next(row for row in segment["selected_assets"][0]["items"] if row["role"]=="selected_asset")
        used = segment["images"][0]
        self.assertEqual("environment", selected["reference_scope"]["kind"])
        self.assertEqual("environment", used["reference_scope"]["kind"])
        self.assertEqual(["U1"], used["reference_scope"]["unit_ids"])
        self.assertEqual("Fix room layout.", used["brief"])
        task_target = next(row for row in segment["uses"][0]["items"] if row["id"]==used["id"])
        self.assertEqual(used["reference_scope"], task_target["reference_scope"])
        stored = self.store.get(used["seq"])["data"]
        self.assertEqual("reference_image", stored["role"])
        self.assertEqual(str(self.image), stored["media"])
        self.assertEqual(used["reference_scope"], stored["reference_scope"])
        self.assertNotIn("basis", attachment["reference_scope"])

    def test_manifest_keyframe_keeps_source_identity_distinct(self):
        segment = self.manifest(
            [dict(id="parent", media=self.image.name, group="characters", brief="Identity sheet")],
            [dict(role="keyframe", media=self.image.name, brief="Embrace pose", source_asset_ids=["parent"])])
        target = segment["images"][0]
        origin = segment["origins"][target["id"]][0]
        self.assertEqual("shot_composition", target["reference_scope"]["kind"])
        self.assertEqual("character_identity", origin["reference_scope"]["kind"])

    def test_legacy_manifest_scope_remains_unknown(self):
        segment = self.manifest(
            [dict(id="char_identity", media=self.image.name, brief="Character design")],
            [dict(role="reference_image", media=self.image.name, brief="Empty room reference",
                  source_asset_ids=["char_identity"])])
        selected = next(row for row in segment["selected_assets"][0]["items"] if row["role"]=="selected_asset")
        self.assertEqual("unknown", selected["reference_scope"]["kind"])
        self.assertEqual("unknown", segment["images"][0]["reference_scope"]["kind"])
        self.assertEqual("Empty room reference", segment["images"][0]["reference_scope"]["purpose"])


if __name__=="__main__":
    unittest.main()
