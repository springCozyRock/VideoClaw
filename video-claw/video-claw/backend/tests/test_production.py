import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Barrier, Lock
from unittest import TestCase, mock
from uuid import uuid4

from core.agents.character_agent import CharacterDesignerAgent
from core.agents.editor_agent import VideoEditorAgent
from core.agents.reference_agent import ReferenceGeneratorAgent
from core.agents.script_agent import ScriptWriterAgent
from core.agents.storyboard_agent import StoryboardAgent
from core.agents.video_agent import VideoDirectorAgent
from core.production import MODES, bind_scenes, catalog
from core.production_media import make_image, video_request
from models.image_client import ImageClient
from models.video_client import VideoClient
from models.vlm_client import VLM


class PipelineTest(TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cwd=os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir,cwd)
        self.data=dict(session_id="offline",video_generation_mode="segment",video_model="wan3.0-video",llm_model="mock",
                       image_t2i_model="t2i",image_it2i_model="it2i",vlm_model="vlm",_session_artifacts={},enable_concurrency=False)
        self.fake_source=Path("source.mp4")
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=size=64x64:duration=2","-pix_fmt","yuv420p",str(self.fake_source)],check=True)

    @staticmethod
    def image(**kwargs):
        image=Path(kwargs["save_dir"])/(uuid4().hex+".png")
        image.write_bytes(b"fixture")
        return [str(image)]

    def stage(self,name,agent,intervention=None):
        result=asyncio.run(agent.process(self.data,intervention))
        self.assertTrue(result["stage_completed"])
        self.data["_session_artifacts"][name]=result["payload"]
        return result["payload"]

    def test_four_modes_through_agents_and_cut(self):
        self.run_modes(False)

    def test_three_concurrent_segments_and_non_graphic_handoff(self):
        self.data.update(video_workers=3,non_graphic=True)
        self.run_modes(True)

    def run_modes(self, restricted):
        meta=dict(characters=[dict(name="乙",description="黑发",looks=[dict(name="红外套",description="红外套")])],
                  settings=[dict(name="钟表店",description="柜台在左")],props=[dict(name="信",description="密封")])
        assets=catalog(meta)
        text="\n".join("<action>乙看向信封。</action>" for _ in MODES)
        scene=dict(start_line=1,end_line=4,assets=list(assets),setting_id="setting_001")
        meta.update(title="信",episodes=bind_scenes(text,[dict(episode_number=1,act_title="信",start_line=1,end_line=4,scenes=[scene])],assets,1),asset_catalog=assets)
        self.stage("script_generation",ScriptWriterAgent(),dict(modified_script=meta))
        source=dict(look_id="character_001_01",purpose="乙的红外套")
        def ask(agent,data,cat,template,**v):
            if template=="segment_plan":
                return [dict(unit_ids=[u["unit_id"]],target_duration_s=2) for u in v["units"]]
            if template=="staging_continuity":
                return dict(issues=[],patches=[])
            u=v["units"][0]
            index=int(u["unit_id"][1:])-1
            plan=dict(sources=[source],first_frame="看到信",last_frame="持信",
                      keyframes=[dict(unit_id=u["unit_id"],moment="交接后",visible_state="乙持信")],
                      panels=[dict(unit_id=u["unit_id"],visual_beat="乙在左侧")],reading_order="从左到右")
            return dict(generation_mode=MODES[index],visual_plan=plan,
                        shots=[dict(unit_id=u["unit_id"],shot_type="近景",duration=2,content="人物转向窗边" if restricted else u["text"])])
        submitted=[]
        first_wave = Barrier(3)
        lock = Lock()
        def generate(**params):
            with lock:
                submitted.append(params)
                ordinal = len(submitted)
            if restricted and ordinal <= 3:
                first_wave.wait(timeout=5)
            if restricted:
                self.assertNotIn("乙看向信封",params["prompt"])
            shutil.copyfile(self.fake_source,params["save_path"])
        with mock.patch.object(ImageClient,"generate_image",side_effect=self.image),mock.patch.object(VLM,"query",return_value='{"is_acceptable":true,"allowed":true}'),mock.patch("core.production.ask",side_effect=ask),mock.patch.object(VideoClient,"generate_video",side_effect=generate):
            self.stage("character_design",CharacterDesignerAgent())
            self.stage("storyboard",StoryboardAgent())
            art=self.stage("reference_generation",ReferenceGeneratorAgent())
            clips=self.stage("video_generation",VideoDirectorAgent())["clips"]
            self.assertEqual(len(submitted),4)
            submitted.sort(key=lambda r:Path(r["save_path"]).name)
            self.assertEqual([c["index"] for c in clips],[1,2,3,4])
            self.assertIsNotNone(submitted[0]["last_image_path"])
            self.assertIsNone(submitted[2]["image_path"])
            self.assertEqual(len(submitted[2]["reference_image_paths"]),1)
            cut=self.stage("post_production",VideoEditorAgent())["final_videos"][0]
            self.assertEqual(len(json.loads(Path(cut["manifest"]).read_text())["clips"]),4)
            second=self.stage("post_production",VideoEditorAgent())["final_videos"][0]
            self.assertNotEqual(cut["path"],second["path"])
            self.assertTrue(Path(cut["path"]).exists())

    def test_redraw_budget_survives_restart(self):
        with mock.patch.object(ImageClient,"generate_image",side_effect=self.image) as draw,mock.patch.object(VLM,"query",return_value='{"is_acceptable":false,"suggested_fix":"show seal"}'):
            for _ in range(2):
                row=dict(id="frame_123",name="信")
                make_image(ReferenceGeneratorAgent(),self.data,ImageClient(),row,"reference","frame_visual",
                           "eval_frame","信封",[],force=True)
            self.assertEqual(draw.call_count,3)
            self.assertFalse(row["selected"])


    def test_prohibited_candidates_never_selected_at_budget(self):
        self.data.update(non_graphic=True,image_budget_fallback="best_available")
        with mock.patch.object(ImageClient,"generate_image",side_effect=self.image) as draw, mock.patch.object(
                VLM,"query",return_value='{"is_acceptable":true,"allowed":false}'):
            for _ in range(2):
                row=dict(id="screened",name="测试帧")
                make_image(ReferenceGeneratorAgent(),self.data,ImageClient(),row,"reference","frame_visual",
                           "eval_frame","目标画面",[])
                self.assertFalse(row["selected"])
            self.assertEqual(draw.call_count,3)
            self.assertEqual(row["selection_reason"],"no_eligible_candidate")
