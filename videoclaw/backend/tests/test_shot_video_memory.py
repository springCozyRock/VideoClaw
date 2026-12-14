"""Real request building and tracing, with providers and background model jobs disabled."""
from contextlib import ExitStack
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from core import production_media
from longvideoharness import Harness
from longvideoharness.adapters.videoclaw import VideoClaw
from longvideoharness.memory.l1_context import reference_checks


class VideoMemoryTest(TestCase):
    def submit(self, mode, adaptive=False):
        with ExitStack() as stack:
            root = Path(stack.enter_context(TemporaryDirectory())).resolve()
            stack.enter_context(mock.patch.dict(os.environ, LONGVIDEOHARNESS_MEMORY=mode,
                                                 LONGVIDEOHARNESS_SPATIAL="0", LONGVIDEOHARNESS_POLICY=""))
            memory = VideoClaw(Harness(root / "memory"), root)
            cast = []
            for key in ("day", "night"):
                path = root / (key + ".png")
                path.write_bytes(key.encode())
                cast.append(dict(id=key, entity_id="actor", selected=str(path), description=key))
            designs = dict(characters=cast)
            memory.assets(designs)
            binding = dict(character_id="actor", look_id="day", purpose="Day costume")
            seg = dict(segment_number=1, episode_number=1, total_duration=6, scene_id="room",
                segment_id="s", generation_mode="multiref2v", visual_plan=dict(sources=[binding]),
                shots=[dict(unit_id="U" + str(i), shot_number=i, duration=3, content="Wait.", speech=[],
                            visible_cast=[dict(name="Ana", entity_id="actor", look_id=look)])
                       for i, look in enumerate(("night", "day"), 1)])
            row = dict(id="a", role="entity", segment_id="s", mode="multiref2v",
                       brief=binding, selected=cast[0]["selected"])
            art = dict(character_design=designs, storyboard=dict(episodes=[dict(episode_number=1, segments=[seg])]),
                       reference_generation=dict(scenes=[row]))
            agent = mock.Mock()
            agent._video_base.return_value = str(root / "video")
            agent._session_artifacts.return_value = art
            data = dict(video_model="doubao-seedance-2-5-260628", llm_model="offline", session_id="offline",
                        video_generation_mode="segment", harness_policy="adaptive" if adaptive else "")
            stack.enter_context(mock.patch("core.harness_hooks.adapter_for", return_value=memory))
            stack.enter_context(mock.patch.object(production_media, "usable_video", return_value=True))
            client = stack.enter_context(mock.patch("models.video_client.VideoClient")).return_value
            for name in ("forecast", "text_ticket", "warm_references", "scoped_notes",
                         "reference_tickets", "review_render"):
                stack.enter_context(mock.patch.object(reference_checks, name,
                                    return_value={} if name in ("scoped_notes", "reference_tickets") else None))

            def doctor(client, llm_model, context, **request):
                client.generate_video(**request)
                Path(request["save_path"]).write_bytes(b"mock")
                return request["prompt"], None, None

            agent._generate_video_with_doctor.side_effect = doctor
            for _ in range(2 if mode == "on" else 1):
                result = production_media._videos(agent, data, {})
                self.assertTrue(result["stage_completed"])
                art["video_generation"] = result["payload"]
            client.generate_video.assert_called_once()
            request = client.generate_video.call_args.kwargs
            context = memory.store.get(memory.store.latest("video_context", "s"))
            self.assertEqual(request["reference_image_paths"], context["data"]["media"])
            self.assertEqual(1, len(seg["visual_plan"]["sources"]))
            self.assertEqual(mode in ("shadow", "on"), bool(memory.store.latest("shot_context", "s")))
            self.assertEqual(mode == "on", any(memory.store.get(s)["kind"] == "shot_context"
                                               for s in context["inputs"]))
            return request["prompt"], [Path(p).name for p in request["reference_image_paths"]]

    def test_reviewed_crop_requires_enough_detail(self):
        from hashlib import sha256
        from PIL import Image
        from longvideoharness.memory.l3_representations.visual_memory.views import materialize

        with TemporaryDirectory() as folder:
            path = Path(folder) / "wide.png"
            Image.new("RGB", (1024, 640), "navy").save(path)
            match = dict(media=str(path), crop=[0.25, 0, 0.75, 1],
                         digest=sha256(path.read_bytes()).hexdigest())
            crop = materialize(match, folder)
            with Image.open(crop) as image:
                self.assertEqual((512, 640), image.size)
            self.assertEqual(crop, materialize(match, folder))
            with self.assertRaises(ValueError):
                materialize(dict(match, crop=[0, 0, 0.1, 0.1]), folder)

    def test_shadow_preserves_disabled_request(self):
        for adaptive in (False, True):
            with self.subTest(adaptive=adaptive):
                off = self.submit("", adaptive)
                self.assertEqual(off, self.submit("shadow", adaptive))
                self.assertEqual(["day.png"], off[1])

    def test_both_paths_bind_the_correct_image_per_shot(self):
        for adaptive in (False, True):
            with self.subTest(adaptive=adaptive):
                text, files = self.submit("on", adaptive)
                self.assertEqual(["day.png", "night.png"], files)
                self.assertIn("Shot 1: Ana (@图片2)", text)
                self.assertIn("Shot 2: Ana (@图片1)", text)
                self.assertNotIn("Shot 1: Ana (@图片1)", text)
                self.assertIn("@图片2: actor (night) only for Shot 1", text)
