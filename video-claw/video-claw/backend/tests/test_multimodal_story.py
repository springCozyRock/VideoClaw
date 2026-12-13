import asyncio
import tempfile
import unittest
import wave
import os
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from api.routers.workflow import start_project
from api.schemas.project import ProjectStartRequest
from config import settings
from core.production_media import slots, video_request
from core.story_episodes import source_path


class MultimodalStoryTests(unittest.TestCase):
    def test_image_story_is_observed_once_and_reused_for_design(self):
        from core.story_materials import register_materials
        from core.asset_plan import plan_assets
        from core.agents.character_agent import CharacterDesignerAgent
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            self.addCleanup(os.chdir,cwd)
            uploads = Path(tmp)/"uploads"
            uploads.mkdir()
            Image.new("RGB",(8,8),"red").save(uploads/"child.png")
            req = ProjectStartRequest(input_kind="story",video_generation_mode="segment",video_model="wan3.0-video",
                                      llm_model="text",vlm_model="vision",image_t2i_model="t2i",image_it2i_model="it2i",
                                      reference_files=["child.png"],material_uses={"child.png":{"role":"both","purpose":"The child"}})
            with patch.object(settings,"TEMP_DIR",str(uploads)), patch.object(settings,"RESULT_DIR",tmp), patch(
                    "api.routers.workflow.workflow_engine.create_session",return_value={"status":"created"}) as create:
                sid = asyncio.run(start_project(req))["session_id"]
            meta = create.call_args.args[1]
            self.assertTrue(meta["media_story"])
            data = dict(meta,session_id=sid,_session_meta=meta)
            with patch("core.story_materials.review_json",return_value=dict(events="The child arrives.",visual="Red coat.")) as vision:
                register = register_materials(meta,data)
                self.assertEqual(register,register_materials(meta,data))
                vision.assert_called_once()
            script = dict(material_register=register,episodes=[dict(episode_number=1,content="The child arrives.",
                          paragraphs=[dict(paragraph_id="p_01_01",content="The child arrives.",entities=[])])])
            answer = dict(visual_style="ink",characters=[],props=[],bindings=[],
                          settings=[dict(setting_id="garden",name="Garden",description="A garden")])
            with patch("core.production.ask",return_value=answer) as model, patch("core.production_media.review_json") as second:
                plan_assets(CharacterDesignerAgent(),data,script,Path(tmp))
                second.assert_not_called()
                self.assertEqual(model.call_args.kwargs["observations"],[dict(image=1,evidence="Red coat.")])

    def test_uploaded_references_preserve_story_and_reach_video_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = os.getcwd()
            os.chdir(tmp)
            self.addCleanup(os.chdir, previous)
            uploads = Path(tmp) / "uploads"
            uploads.mkdir()
            Image.new("RGB", (4, 4)).save(uploads / "desert.jpg")
            with wave.open(str(uploads / "prince.wav"), "wb") as audio:
                audio.setparams((1, 2, 16000, 0, "NONE", ""))
                audio.writeframes(bytes(32000))
            # ffprobe is isolated here. Real decoding is exercised by the production upload smoke check.
            (uploads / "style.mp4").write_bytes(b"clip")
            story = "## Chapter I\nThe narrator draws.\n## Chapter II\nThe prince asks for a sheep."
            req = ProjectStartRequest(input_kind="story", source_text=story, idea="我也想要这种定格动画效果",
                    video_generation_mode="segment", video_model="wan3.0-video", llm_model="text",
                    vlm_model="vision", image_t2i_model="image", image_it2i_model="image",
                    reference_files=["desert.jpg"], voice_references={"Prince":"prince.wav"},
                    video_references={"style.mp4":""})
            with (patch.object(settings, "TEMP_DIR", str(uploads)), patch.object(settings, "RESULT_DIR", tmp),
                  patch("subprocess.run") as probe, patch("api.routers.workflow.workflow_engine.create_session") as create):
                probe.return_value.stdout = b'{"streams":[{"codec_type":"video"}],"format":{"duration":"2.0"}}'
                create.return_value = {"status":"created"}
                sid = asyncio.run(start_project(req))["session_id"]
                self.assertEqual(source_path(sid).read_text(), story)
                meta = create.call_args.args[1]
            ref, = meta["video_references"]
            self.assertTrue(Path(ref["path"]).is_file())
            self.assertIn("visual style", ref["purpose"])
            self.assertTrue(Path(meta["voice_references"]["Prince"]).is_file())
            image, = meta["reference_files"]
            self.assertTrue(Path(image).is_file())
            shot = dict(shot_number=1, unit_id="u1", content="A paper figure opens the box.", duration=4, speech=[])
            seg = dict(generation_mode="multiref2v", total_duration=4, shots=[shot],
                       visual_plan={"sources":[{"look_id":"prince","purpose":"costume"}]})
            role, brief = slots(seg)[0]
            rows = [dict(mode="multiref2v", role=role, brief=brief, selected=image)]
            _, silent = video_request(seg, rows, meta)
            self.assertNotIn("reference_audio_paths", silent)
            self.assertEqual(silent["reference_video_paths"], [ref["path"]])
            shot["speech"] = [dict(kind="dialogue", speaker="Prince", text="A sheep.", direction="")]
            prompt, speaking = video_request(seg, rows, meta)
            self.assertIn("Audio 1", prompt)
            self.assertEqual(speaking["reference_audio_paths"], [meta["voice_references"]["Prince"]])
