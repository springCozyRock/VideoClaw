import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest import TestCase, mock
from uuid import uuid4

from core.agents.character_agent import CharacterDesignerAgent
from core.agents.editor_agent import VideoEditorAgent
from core.agents.reference_agent import ReferenceGeneratorAgent
from core.agents.script_agent import ScriptWriterAgent
from core.agents.storyboard_agent import StoryboardAgent
from core.agents.video_agent import VideoDirectorAgent
from core.production import MODES, bind_scenes, catalog
from core.production_media import make_image, review_json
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
        from PIL import Image
        Image.new("RGB", (64, 64), "ivory").save(image)
        return [str(image)]

    def stage(self,name,agent,intervention=None):
        result=asyncio.run(agent.process(self.data,intervention))
        self.assertTrue(result["stage_completed"])
        self.data["_session_artifacts"][name]=result["payload"]
        return result["payload"]

    def test_four_modes_through_agents_and_cut(self):
        self.run_modes(False)

    def test_four_modes_with_adaptive_spatial_harness(self):
        from longvideoharness.adapters import spatial_videoclaw
        root = str(Path("memory").resolve())
        from longvideoharness.diagnostics.detection.references import schedule
        pending_checks = []
        def queue(*args,**kwargs):
            pending_checks.extend(schedule(*args,**kwargs))
        def judge(prompt, images):
            if "# Evaluation Dimensions & Attribution Tags\n" in prompt:
                checks = prompt.split("# Evaluation Dimensions & Attribution Tags\n", 1)[1].split("\n# Detection Rules", 1)[0]
                names = [line[3:] for line in checks.splitlines() if line.startswith("## ")]
                return {"results":[dict(dimension=name,status="not_detected",reason="fixture",findings=[]) for name in names]}

            if '"edits"' in prompt:
                return {"edits":[]}
            if '"facts"' in prompt:
                return {"facts":[]}
            if '"use"' in prompt:
                return {"use":[]}
            return {"unit":None,"quote":None,"visible_units":[]}
        original = spatial_videoclaw.observation_ticket
        jobs=[]
        def observe(*args, **kwargs):
            ticket=original(*args,call=judge,**kwargs)
            jobs.append(ticket)
            return ticket
        with mock.patch.dict(os.environ,{"LONGVIDEOHARNESS_ROOT":root,"LONGVIDEOHARNESS_POLICY":"adaptive",
                                         "LONGVIDEOHARNESS_SPATIAL":"1"}), mock.patch(
                "longvideoharness.diagnostics.detection.references.schedule",side_effect=queue), mock.patch(
                "longvideoharness.diagnostics.diagnosis.provider.judge",side_effect=judge), mock.patch(
                "longvideoharness.diagnostics.repair.cues.judge",side_effect=judge), mock.patch.object(
                spatial_videoclaw,"observation_ticket",side_effect=observe), mock.patch(
                "config.project_dashscope_key",return_value="offline"):
            self.run_modes(False)
            # The stage may return before the workers. Wait only on the test side.
            from longvideoharness import Harness
            from longvideoharness.cue_ahead import cue
            for job in jobs: job[1].result(timeout=5)
            for check in pending_checks: check.result(timeout=10)
            store=Harness(Path(root)/self.data["session_id"])
            with store.connect() as db:
                groups={r[0] for r in db.execute("SELECT json_extract(data,'$.group') FROM events WHERE kind='diagnostic_scan'")}
            self.assertTrue({"REF_ASSET","REF_USE"} <= groups)
            cue(store,"spatial-export",[j[0] for j in jobs],lambda _:self.fail("missing export"))[1].result(timeout=5)
        video = self.data["_session_artifacts"]["video_generation"]
        self.assertIn(video["harness_checks"]["status"],("complete","pending"))
        self.assertEqual(video["harness_checks"]["observations"],4)
        self.assertTrue(all(c["spatial_observation"]["status"] in ("complete","pending") for c in video["clips"]))
        views = Path(root)/self.data["session_id"]/"spatial_views"
        self.assertTrue((views/"current"/"profile.md").is_file())
        self.assertEqual(len([p for p in views.iterdir() if p.is_dir() and not p.is_symlink()]),1)

    def test_non_graphic_handoff(self):
        self.data.update(non_graphic=True)
        self.run_modes(True)

    def run_modes(self, restricted):
        meta=dict(characters=[dict(name="乙",description="黑发",looks=[dict(name="红外套",description="红外套")])],
                  settings=[dict(name="钟表店",description="柜台在左")],props=[dict(name="信",description="密封")])
        assets=catalog(meta)
        text="\n".join("<action>乙看向信封。</action>" for _ in MODES)
        scene=dict(start_line=1,end_line=4,assets=list(assets),setting_id="setting_001")
        meta.update(title="信",visual_style="低饱和二维平涂，阴影边缘清晰。",episodes=bind_scenes(text,[dict(episode_number=1,act_title="信",start_line=1,end_line=4,scenes=[scene])],assets,1),asset_catalog=assets)
        self.stage("script_generation",ScriptWriterAgent(),dict(modified_script=meta))
        # Two labeled user images condition one new four-view asset.
        import hashlib
        sources = []
        for name in ("portrait", "profile"):
            file = self.image(save_dir=".")[0]
            sources.append(dict(path=file, sha256=hashlib.sha256(Path(file).read_bytes()).hexdigest(), purpose=name))
        assets["character_001_00"]["source_refs"] = sources
        source=dict(look_id="character_001_01",purpose="乙的红外套")
        def ask(agent,data,cat,template,**v):
            if template=="segment_plan":
                scene, = v["scenes"]
                # Exercise each renderer on a separate, explicitly protected setup.
                return dict(episode_target_duration_s=None,segments=[
                    dict(scene_id=scene["scene_id"],unit_ids=[u["unit_id"]],target_duration_s=2,
                         break_before=dict(kind="incompatible_setup",source_quote=u["text"]) if i else None)
                    for i,u in enumerate(scene["units"])])
            if template=="staging_continuity":
                return dict(issues=[],patches=[])
            u=v["units"][0]
            index=int(u["unit_id"][1:])-1
            plan=dict(sources=[source],first_frame="看到信",last_frame="持信",
                      keyframes=[dict(unit_id=u["unit_id"],moment="交接后",visible_state="乙持信")],
                      panels=[dict(unit_id=u["unit_id"],visual_beat="乙在左侧")],reading_order="从左到右")
            shot = dict(unit_id=u["unit_id"], shot_type="近景", duration=2,
                        content="人物转向窗边" if restricted else u["text"])
            if MODES[index] == "multiref2v":
                shot["performance_beats"] = [
                    dict(phase="opening", actor="乙", action="抬眼", visible_result="目光离开桌面"),
                    dict(phase="closing", actor="乙", action="缓缓转头", visible_result="正脸朝向窗边"),
                ]
            # Fresh alternate plans need a source-bound constraint. The reference
            # path still exercises the original array response.
            if MODES[index] == "multiref2v":
                return dict(generation_mode=MODES[index], visual_plan=plan, shots=[shot])
            plan["panels"].append(dict(unit_id=u["unit_id"], visual_beat="从手边看信封"))
            proof = dict(unit_id=u["unit_id"], source_quote=u["text"],
                         constraint={"fflf2v": "both_endpoints", "grid2v": "loose_sequence",
                                     "keyframe2v": "precise_moment"}[MODES[index]],
                         reference_gap="The coat view does not locate the letter.",
                         tradeoff="The envelope must read even if this limits framing.")
            return dict(generation_mode=MODES[index], visual_plan=plan, route_evidence=proof,
                        shot_slots={u["unit_id"]: shot})
        submitted=[]
        def generate(**params):
            submitted.append(params)
            if restricted:
                self.assertNotIn("乙看向信封",params["prompt"])
            shutil.copyfile(self.fake_source,params["save_path"])
        with mock.patch.object(ImageClient,"generate_image",side_effect=self.image),mock.patch.object(VLM,"query",return_value='{"is_acceptable":true,"observed_views":["portrait","front","profile","back"],"body_plans":["biped","biped"],"allowed":true,"issues":[]}'),mock.patch("core.production.ask",side_effect=ask),mock.patch.object(VideoClient,"generate_video",side_effect=generate):
            design = self.stage("character_design",CharacterDesignerAgent())
            base = design["characters"][0]
            self.assertNotIn(base["selected"], [r["path"] for r in sources])
            self.assertEqual(base["records"][base["selected"]]["sources"], [r["path"] for r in sources])
            self.assertIn(meta["visual_style"], base["visual_prompt"])
            self.stage("storyboard",StoryboardAgent())
            self.stage("reference_generation",ReferenceGeneratorAgent())
            clips=self.stage("video_generation",VideoDirectorAgent())["clips"]
            self.assertEqual(len(submitted),4)
            self.assertTrue(all(meta["visual_style"] in request["prompt"] for request in submitted))
            self.assertEqual([c["index"] for c in clips],[1,2,3,4])
            self.assertIsNotNone(submitted[0]["last_image_path"])
            prompt = submitted[1]["prompt"]
            self.assertIn("Performance:", prompt)
            self.assertLess(prompt.index("Opening of the shot"), prompt.index("Closing of the shot"))
            self.assertIn("目光离开桌面", prompt)
            self.assertTrue(all("Performance:" not in submitted[i]["prompt"] for i in (0, 2, 3)))
            self.assertIsNone(submitted[2]["image_path"])
            self.assertEqual(len(submitted[2]["reference_image_paths"]),1)
            cut=self.stage("post_production",VideoEditorAgent())["final_videos"][0]
            self.assertEqual(len(json.loads(Path(cut["manifest"]).read_text())["clips"]),4)
            second=self.stage("post_production",VideoEditorAgent())["final_videos"][0]
            self.assertNotEqual(cut["path"],second["path"])
            self.assertTrue(Path(cut["path"]).exists())

    def test_redraw_budget_survives_restart(self):
        with mock.patch.object(ImageClient,"generate_image",side_effect=self.image) as draw,mock.patch.object(VLM,"query",return_value='{"is_acceptable":false,"suggested_fix":"show seal","candidate":2,"usable":false,"remaining_issues":["seal"]}'):
            for _ in range(2):
                row=dict(id="frame_123",name="信")
                make_image(ReferenceGeneratorAgent(),self.data,ImageClient(),row,"reference","frame_visual",
                           "eval_frame","信封",[],force=True)
            self.assertEqual(draw.call_count,3)
            self.assertEqual(row["selected"], row["versions"][1])
            self.assertEqual(row["selection_reason"], "best_available_with_issues")
            self.assertEqual(row["selection_review"]["remaining_issues"], ["seal"])


    def test_asset_spec_controls_ranking_budget_and_downstream_approval(self):
        from core.production_media import approved_asset_versions
        from prompts.loader import load_prompt
        row = dict(id="bedroom", name="catalog title", user_visual_prompt="An empty loft with a skylight.")
        request = (CharacterDesignerAgent(), self.data, ImageClient(), row, "setting", "production_base",
                   "eval_asset", "Old description", [])
        def judge(prompt, images, data):
            self.assertIn(row["user_visual_prompt"], prompt)
            self.assertNotIn("Old description", prompt)
            if "Choose among" in prompt:
                self.assertEqual(len(images), 3)
                return dict(candidate=2, usable=True)
            return dict(is_acceptable=False, blocking=True, issues=["Caption at the top"], suggested_fix="Clear the caption")
        with mock.patch.object(ImageClient, "generate_image", side_effect=self.image) as draw:
            with mock.patch("core.production_media.review_json",side_effect=judge):
                make_image(*request)
                make_image(*request)
            self.assertEqual(draw.call_count, 3)
            self.assertFalse(row["selected"])
            self.assertEqual(row["recommended_candidate"],row["versions"][1])
            self.assertFalse(row["selection_review"]["usable"])
            self.assertEqual(approved_asset_versions(row), [])
            old_signature = row["signature"]
            updated = load_prompt("setting","production_base") + "\nRender edge to edge."
            with mock.patch("prompts.loader.load_prompt",return_value=updated), mock.patch(
                    "core.production_media.review_json", return_value=dict(is_acceptable=True)):
                make_image(*request)
                make_image(*request)
            self.assertNotEqual(row["signature"],old_signature)
            self.assertEqual(draw.call_count, 4)
            self.assertEqual(approved_asset_versions(row), [row["versions"][3]])
            self.assertNotIn("recommended_candidate",row)

    def test_candidate_review_error_keeps_asset_pending(self):
        row = dict(id="prop", name="Compass")
        with mock.patch.object(ImageClient, "generate_image", side_effect=self.image), mock.patch(
                "core.production_media.review_json", side_effect=RuntimeError("offline")):
            make_image(CharacterDesignerAgent(), self.data, ImageClient(), row, "prop", "prop", "eval_asset", "Compass", [])
        self.assertEqual(row["selection_reason"], "review_error")
        self.assertFalse(row["selected"])
        self.assertEqual(len(row["versions"]), 1)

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

    def test_imported_script_resolves_visual_style_and_keeps_source(self):
        script = dict(title="测试", asset_catalog={"existing": {}},
                      episodes=[dict(episode_number=1,content="海边的早晨",scenes=[dict(location="海边")])])
        style = "Soft pencil contours and lightly layered washes."
        with mock.patch("core.production.ask", return_value=dict(visual_style=style)) as ask:
            result = self.stage("script_generation", ScriptWriterAgent(), dict(modified_script=script))
        self.assertEqual(ask.call_args.args[2:4], ("script", "project_visual_style"))
        self.assertEqual(ask.call_args.kwargs["style"], "")
        self.assertIn("海边的早晨", ask.call_args.kwargs["story"]["screenplay_excerpt"])
        self.assertEqual(result["asset_catalog"], {"existing": {}})
        self.assertEqual(result["visual_style"], style)
        self.assertTrue(result["asset_planning_pending"])

    def test_msv_style_is_resolved_once_and_official_image_reaches_its_character(self):
        from core.benchmark_inputs import import_msv
        source = self.image(save_dir=".")[0]
        script = dict(characters=[dict(character_id="char_1", name="Rabbit", description="Long ears.")],
                      settings=[dict(setting_id="set_1", name="Bedroom", description="A low bed.")],
                      episodes=[dict(content="第1集-第1场 卧室\n人物：小兔")])
        reference = dict(character_id="char_1", path=source, sha256=hashlib.sha256(Path(source).read_bytes()).hexdigest())
        imported = import_msv(script, dict(references=[reference], original_script=dict(script=[dict(environment=1, clips=[])])))
        self.data["style"] = "Follow the official references."
        style = "Loose ink contours and translucent watercolor washes."

        def plan(agent, data, category, template, **values):
            self.assertEqual(template, "asset_plan")
            self.assertEqual(values["style"], style)
            self.assertTrue(values["images"][0]["binding_fixed"])
            self.assertEqual(values["observations"], [])
            scene, = values["source"]["items"]
            return dict(characters=script["characters"], settings=[dict(script["settings"][0], source_ids=["set_1"])], props=[],
                        bindings=[dict(image=1, look_id="set_1_00", purpose="Wrong model assignment")],
                        scenes=[dict(scene_id=scene["scene_id"], setting_id="set_1",
                                     assets=["set_1_00", "char_1_00"], time="Night", appearance="Soft light")])

        with mock.patch("core.project_visual_style.review_json", return_value=dict(visual_style=style)) as extract, mock.patch(
                "core.production.ask", side_effect=plan), mock.patch("core.production_media.review_json", wraps=review_json) as reviews, mock.patch.object(
                VLM, "query", return_value='{"is_acceptable":true,"observed_views":["portrait","front","profile","back"],"body_plans":["biped","biped"],"issues":[]}'), mock.patch.object(
                ImageClient, "generate_image", side_effect=self.image) as draw:
            stage_one = self.stage("script_generation", ScriptWriterAgent(), dict(modified_script=imported))
            stage_two = self.stage("character_design", CharacterDesignerAgent())
        extract.assert_called_once()
        self.assertEqual(extract.call_args.args[1], [source])
        self.assertFalse(any("Reference inventory:" in call.args[0] for call in reviews.call_args_list))
        self.assertEqual(stage_one["visual_style"], style)
        self.assertEqual(stage_two["asset_plan"]["visual_style"], style)
        character, setting = (call.kwargs for call in draw.call_args_list)
        self.assertEqual(character["image_paths"], [source])
        self.assertIsNone(setting["image_paths"])
        self.assertIn(style, character["prompt"])
        self.assertIn(style, setting["prompt"])

    def test_existing_image_binding_and_targeted_style_budget(self):
        from core.production_media import assets
        source = self.image(save_dir=".")[0]
        meta = dict(characters=[dict(name="母亲", description="灰发")],
                    settings=[dict(name="书房", description="木桌")], visual_style="钢笔线稿")
        meta["asset_catalog"] = catalog(meta)
        meta["asset_catalog"]["setting_001_00"]["source_refs"] = [
            dict(path=source, sha256=hashlib.sha256(Path(source).read_bytes()).hexdigest(), purpose="书房布局")
        ]
        self.data["_session_artifacts"]["script_generation"] = meta
        self.data["_session_meta"] = dict(reference_files=[source])
        grids = []
        def inspect(prompt, image_paths, **kwargs):
            if "Numbered thumbnails" in prompt:
                entries = json.loads(prompt.split("current version): ",1)[1].splitlines()[0])
                grids.append([entry["id"] for entry in entries])
                return json.dumps({"issues":[dict(id="setting_001_00", best=2, fix="阴影过于写实")]})
            self.assertIn('The final attached image is the candidate', prompt)
            return '{"is_acceptable":true,"observed_views":["portrait","front","profile","back"],"body_plans":["biped","biped"]}'
        with mock.patch.object(VLM, "query", side_effect=inspect), mock.patch.object(
                ImageClient, "generate_image", side_effect=self.image) as draw:
            for _ in range(2):
                result = assets(CharacterDesignerAgent(), self.data, ImageClient(), {})
                self.assertTrue(result["stage_completed"])
                self.assertEqual(draw.call_count, 4)
                self.assertEqual(grids[0], ["character_001_00", "setting_001_00"])
                self.assertIn(["character_001_00", "setting_001_00", "setting_001_00"], grids)
                location = result["payload"]["settings"][0]
                self.assertEqual(location["selected"], location["versions"][0])
                self.assertEqual(location["style_fix"], "阴影过于写实")
                self.assertEqual(len(location["versions"]), 3)
                self.assertEqual(location["source_refs"][0]["path"], source)
                self.data["_session_artifacts"]["character_design"] = result["payload"]

    def test_same_scene_entry_uses_one_multiref_segment_without_drawing_frames(self):
        from core.production import design_episode
        meta = dict(characters=[dict(name="阿明", description="短发")],
                    settings=[dict(name="书房", description="木桌")], visual_style="墨线平涂")
        meta["asset_catalog"] = catalog(meta)
        text = "<action>窗帘晃动。</action>\n<action>阿明推门进入书房。</action>"
        scene = dict(start_line=1, end_line=2, assets=list(meta["asset_catalog"]), setting_id="setting_001")
        episode = bind_scenes(text,[dict(episode_number=1, act_title="书房", start_line=1, end_line=2,
                                         scenes=[scene])], meta["asset_catalog"], 1)[0]
        def plan(agent, data, category, template, **v):
            if template == "segment_plan":
                scene, = v["scenes"]
                self.assertTrue(scene["units"][1]["is_entry"])
                return dict(episode_target_duration_s=None, segments=[dict(scene_id=scene["scene_id"], unit_ids=[u["unit_id"] for u in scene["units"]], target_duration_s=6)])
            if template == "segment_design":
                self.assertEqual(v["style"], meta["visual_style"])
                return dict(generation_mode="multiref2v", mode_reason="复用外观",
                            shots=[
                                dict(unit_id=v["units"][0]["unit_id"], content=v["units"][0]["text"],
                                     duration=3, performance_hold="交代室内空间"),
                                dict(unit_id=v["units"][1]["unit_id"], content=v["units"][1]["text"], duration=3,
                                     performance_beats=[dict(phase="middle", actor="阿明", action="推门进入",
                                                             visible_result="阿明跨过门槛")]),
                            ],
                            visual_plan=dict(sources=[dict(look_id="character_001_00", purpose="人物")]))
            return dict(issues=[], patches=[])
        with mock.patch("core.production.ask", side_effect=plan):
            storyboard = design_episode(StoryboardAgent(), self.data, episode, meta, [])
        self.assertEqual(len(storyboard["segments"]), 1)
        self.assertEqual(len(storyboard["segments"][0]["shots"]), 2)
        source = self.image(save_dir=".")[0]
        self.data["_session_artifacts"].update(storyboard=dict(episodes=[storyboard]),
            character_design=dict(characters=[dict(id="character_001_00", selected=source, name="阿明")]))
        with mock.patch.object(ImageClient, "generate_image") as draw:
            art = self.stage("reference_generation", ReferenceGeneratorAgent())
            draw.assert_not_called()
        self.assertEqual(art["scenes"][0]["selected"], source)

    def test_ordinary_script_defers_visual_assets_to_stage_two(self):
        text = "## 第1集\n**第1集-第1场 日 内 书房**\n人物：阿明\n<action>阿明打开窗。</action>"
        self.data.update(idea="阿明在书房遇到一只小鸟。", style="温暖的木刻", episodes=1)
        def extract(agent, data, category, template, **v):
            if template == "production_meta":
                return dict(title="书房", genre=["日常"], mood="宁静", logline="阿明打开窗。")
            if template == "project_visual_style":
                self.assertEqual(v["style"], "温暖的木刻")
                return dict(visual_style="Warm woodcut with crisp carved contours.")
            self.assertEqual(template, "production_acts")
            return [dict(episode_number=1, act_title="书房", start_line=1, end_line=4,
                         scenes=[dict(start_line=1,end_line=4,location="书房",time="日",space="内")])]
        agent = ScriptWriterAgent()
        with mock.patch.object(agent, "_cancellable_query", return_value=text), mock.patch.object(agent, "_save_result"), mock.patch(
                "core.production.ask", side_effect=extract) as calls:
            result = self.stage("script_generation", agent)
        self.assertEqual(calls.call_count, 3)
        self.assertEqual(result["visual_style"], "Warm woodcut with crisp carved contours.")
        self.assertTrue(result["asset_planning_pending"])
        self.assertNotIn("asset_catalog", result)

    def test_story_catalog_and_storyboard_scene_bindings(self):
        from core.story_episodes import adapt_story, plan_story
        source = "One night. At dawn. Childhood."
        def adapt(template, validate, **values):
            return validate([dict(end=1,entities=[dict(kind="location",name="plane")],content="<action>He repairs the wing."),
                             dict(end=3,entities=[dict(kind="location",name="garden")],content="Child: Hello.\n<action>In his childhood garden the trees bloom.")])
        ep, = adapt_story(source, plan_story(source, 1, {}, lambda *a,**k: [dict(end=3,title="Wing",summary="Repair")]),
                          {}, adapt, lambda *_: None)
        a,b = [row["paragraph_id"] for row in ep["paragraphs"]]
        script = dict(episodes=[ep],asset_planning_pending=True,visual_style="ink")
        self.stage("script_generation", ScriptWriterAgent(), dict(modified_script=script))
        def ask(agent, data, category, template, **values):
            if template == "asset_plan":
                self.assertEqual(values["source"]["entities"][-1]["paragraphs"],[b])
                if "requested_excerpts" not in values["source"]:
                    return {"read_paragraphs":[b]}
                self.assertEqual(set(values["source"]["requested_excerpts"]),{b})
                self.assertNotIn("screenplay",values)
                self.assertNotIn("scenes", values)
                return dict(characters=[],props=[],bindings=[],
                            settings=[dict(setting_id=k,name=k,description=k) for k in ("plane","garden")])
            if template == "story_scenes":
                return [dict(end=2,setting_id="plane", assets=["plane_00"]), dict(end=3,setting_id="garden", assets=["garden_00"])]
            if template == "segment_plan":
                return dict(episode_target_duration_s=None,segments=[
                    dict(scene_id=sc["scene_id"],unit_ids=[u["unit_id"]],target_duration_s=4)
                    for sc in values["scenes"] for u in sc["units"]])
            if template == "segment_design":
                units = values["units"]
                if units[0]["paragraph_id"] == a:
                    self.assertNotIn("garden_00",values["assets"])
                look = "garden_00" if "garden" in units[0]["text"] else "plane_00"
                return dict(generation_mode="multiref2v",shots=[dict(unit_id=unit["unit_id"], content="The light shifts.", duration=4,
                                        performance_hold="Hold long enough to see the light shift.") for unit in units],
                            visual_plan=dict(sources=[dict(look_id=look,purpose="location")]))
            self.assertEqual(template,"staging_continuity")
            return dict(issues=[],patches=[])
        with mock.patch.object(ImageClient,"generate_image",side_effect=self.image), mock.patch.object(
                VLM,"query",return_value='{"is_acceptable":true,"observed_views":["portrait","front","profile","back"],"body_plans":["biped","biped"],"issues":[]}'), mock.patch("core.production.ask",side_effect=ask):
            plan = self.stage("character_design",CharacterDesignerAgent())["asset_plan"]
            self.assertNotIn("paragraphs",plan)
            self.assertEqual(set(plan["asset_catalog"]),{"plane_00","garden_00"})
            self.assertNotIn("scenes",plan)
            board, = self.stage("storyboard",StoryboardAgent())["episodes"]
        self.assertEqual(board["segments"][-1]["location"], "garden")
        self.assertEqual([s["paragraph_ids"] for s in board["scenes"]],[[a,b],[b]])
        self.assertEqual([s["scene_id"] for s in board["segments"]], ["sc_01_01","sc_01_02"])
        self.assertEqual([shot["paragraph_id"] for s in board["segments"] for shot in s["shots"]],[a,b,b])
        self.assertIn("Hello.", board["segments"][0]["shots"][1]["spoken_line"])

    def test_msv_asset_input_excludes_camera_and_storyboard_keeps_full_shot(self):
        from core.asset_plan import plan_assets, planned_script

        description = 'Rabbit reads "Camera: ready". Setting: A bedside lamp. Camera: Medium shot.'
        shot = dict(script=dict(id=1, characters=["1"], description=description),
                    prompt="Original visual prompt", camera="Hold at eye level.")
        line = "<action>[MSVBench shot 001] " + json.dumps(shot) + "</action>"
        scene = dict(scene_id="sc_01_01", source_setting_id="set_1", cast_ids=["char_1"], content=line)
        script = dict(episodes=[dict(scenes=[scene])])
        answer = dict(visual_style="ink", bindings=[], props=[],
                      characters=[dict(character_id="char_1", name="Rabbit", description="Brown fur")],
                      settings=[dict(setting_id="set_1", source_ids=["set_1"], name="Bedroom", description="Bedside lamp")],
                      scenes=[dict(scene_id="sc_01_01", setting_id="set_1", assets=["set_1","char_1"],
                                   time="Night", appearance="Dim light")])
        with mock.patch("core.production.ask", return_value=answer) as ask:
            plan = plan_assets(CharacterDesignerAgent(), self.data, script, Path(self.tmp.name))
        row, = ask.call_args.kwargs["source"]["items"]
        self.assertEqual(row["content"], 'Rabbit reads "Camera: ready". Setting: A bedside lamp.')
        self.assertEqual(row["cast_ids"], ["char_1"])
        self.assertEqual(planned_script(script,plan)["episodes"][0]["scenes"][0]["content"], line)

    def test_msv_location_states_keep_geography_and_source_ids(self):
        from core.benchmark_inputs import import_msv
        from copy import deepcopy
        locations = [
            ("night palace bedchamber", "Evening, the palace bedchamber. Candlelight."),
            ("daylight palace bedchamber", "Afternoon, the palace bedchamber. Sunlight."),
            ("daylight palace bedchamber", "Afternoon, the prince's private room. Sunlight."),
        ]
        text = "\n".join(f"第1集-第{n}场 {name}\n人物：无" for n,(name,_) in enumerate(locations,1))
        script = dict(episodes=[dict(content=text)],settings=[dict(setting_id=f"set_{n}",name=name,description=desc)
                      for n,(name,desc) in enumerate(locations,1)])
        original = deepcopy(script)
        canonical = dict(references=[],original_script=dict(script=[
            dict(environment=n,clips=[]) for n in range(1,4)]))
        imported = import_msv(script, canonical)
        self.assertEqual(script, original)
        scenes = imported["episodes"][0]["scenes"]
        self.assertEqual([s["source_environment_id"] for s in scenes], [1,2,3])
        self.assertEqual([s["source_setting_id"] for s in scenes], ["set_1","set_2","set_3"])
        from core.asset_plan import plan_assets, planned_script
        planned = dict(visual_style="墨线",characters=[],props=[],bindings=[],
                       settings=[dict(setting_id="set_1",source_ids=["set_1","set_2"],name="寝殿",description="圆窗。",looks=[]),
                                 dict(setting_id="set_3",source_ids=["set_3"],name="王子卧室",description="方窗。",looks=[])],
                       scenes=[dict(scene_id=s["scene_id"],setting_id=place,assets=[place+"_00"],time=t,appearance=t)
                               for s,place,t in zip(scenes,["set_1","set_1","set_3"],["夜","日","日"])])
        with mock.patch("core.production.ask",return_value=planned) as ask:
            plan=plan_assets(CharacterDesignerAgent(), self.data, imported, Path(self.tmp.name))
        ask.assert_called_once()
        self.assertEqual(ask.call_args.args[3], "asset_plan")
        duplicate = deepcopy(planned)
        duplicate["settings"] = [dict(setting_id=sid,source_ids=[sid],name=name,description=name)
                                 for sid,name in (("set_1","Palace bedchamber (night)"),
                                                  ("set_2","Palace bedchamber (day)"),("set_3","Prince's room"))]
        with tempfile.TemporaryDirectory() as cache, mock.patch("core.production.ask",side_effect=[duplicate, planned]) as retry:
            plan_assets(CharacterDesignerAgent(), self.data, imported, Path(cache))
        self.assertEqual([call.args[3] for call in retry.call_args_list], ["asset_plan", "asset_plan"])
        self.assertIn("same place name", retry.call_args.kwargs["validation_feedback"])
        resolved=planned_script(imported,plan)["episodes"][0]["scenes"]
        self.assertEqual([s["assets"] for s in resolved], [["set_1_00"],["set_1_00"],["set_3_00"]])
        self.assertEqual([s["time"] for s in resolved], ["夜","日","日"])
        self.assertEqual(len(plan["asset_catalog"]),2)

    def test_scene_keeps_visible_secondary_location_after_filming_location(self):
        from core.asset_plan import plan_assets
        story = dict(episodes=[dict(scenes=[dict(scene_id="a", content="从车内可见站台。")])])
        plan = dict(characters=[], props=[], visual_style="木刻", bindings=[],
                    settings=[dict(setting_id=k, name=k, description=k) for k in ("train", "platform")],
                    scenes=[dict(scene_id="a", setting_id="train", assets=["platform", "train"],
                                 appearance="透窗看见站台。", time="日")])
        with mock.patch("core.production.ask", return_value=plan) as ask:
            out = plan_assets(CharacterDesignerAgent(), self.data, story, Path(self.tmp.name))
        self.assertEqual(ask.call_args.kwargs["source"]["required_scene_ids"], ["a"])
        self.assertEqual(out["scenes"]["a"]["assets"], ["train_00", "platform_00"])

    def test_user_costume_reference_and_explicit_base_number(self):
        from core.asset_plan import plan_assets
        photo = self.image(save_dir=".")[0]
        self.data["_session_meta"] = dict(reference_files=[photo])
        scenes = [dict(scene_id="sc_01_01", content="技师戴上绝缘头罩。")]
        script = dict(episodes=[dict(scenes=scenes)])
        faces = [dict(look_id="tech_00",name="工作服",description="蓝色工装。"),
                 dict(look_id="tech_01",name="防护装",description="加戴绝缘头罩。",evidence=scenes[0]["content"])]
        response = dict(visual_style="以纸本木刻处理明暗。",
                        characters=[dict(character_id="tech",name="技师",description="瘦高，短发。",looks=faces)],
                        settings=[dict(setting_id="room",name="配电室",description="墙上有电表。",looks=[])],
                        props=[],scenes=[dict(scene_id="sc_01_01",setting_id="room",assets=["room_00","tech_00","tech_01"],
                                              time="日",appearance="窗外日光。")],
                        bindings=[dict(image=1,look_id="tech_01",purpose="只参考头罩的形状和扣带。")])
        with mock.patch("core.production_media.review_json",return_value=response) as planner, mock.patch("core.production.ask") as text_model:
            plan = plan_assets(CharacterDesignerAgent(),self.data,script,Path(self.tmp.name))
        planner.assert_called_once()
        self.assertEqual(planner.call_args.args[1], [photo])
        self.assertIn('"attachment": 1',planner.call_args.args[0])
        text_model.assert_not_called()
        assets = plan["asset_catalog"]
        self.assertEqual(set(assets), {"room_00","tech_00","tech_01"})
        self.assertIn("蓝色工装",assets["tech_00"]["description"])
        self.assertNotIn("source_refs",assets["tech_00"])
        self.assertEqual(assets["tech_01"]["source_refs"][0]["path"],photo)
        self.assertEqual(assets["tech_01"]["base"],"tech_00")

class EpisodePlanningTest(TestCase):
    def setUp(self):
        from core.production import capabilities
        self.data = dict(episode_target_duration_s=12, llm_model="offline", session_id="test")
        self.caps = capabilities(dict(video_model="wan3.0-video"))
        self.episode = dict(episode_number=1, scenes=[
            dict(scene_id="workshop", content='领航员：松开缆绳。'),
            dict(scene_id="bridge", content='<action>The pilot says, “We are clear.”</action>')])
        self.script = dict(characters=[],settings=[],episodes=[self.episode])
        self.plan = dict(episode_target_duration_s=12,segments=[
            dict(scene_id="workshop",unit_ids=["U001"],target_duration_s=4),
            dict(scene_id="bridge",unit_ids=["U001"],target_duration_s=8,
                 embedded_speech=[dict(unit_id="U001",speaker="领航员",text="We are clear.")])])

    def run_plan(self, responses):
        from core.production import plan_episode
        with mock.patch("core.production.ask", side_effect=responses) as planner:
            out = plan_episode(StoryboardAgent(),self.data,self.episode,self.script,self.caps)
            return planner, out

    def test_whole_episode_with_scene_local_unit_ids_and_speech(self):
        planner,(scenes,segments,target) = self.run_plan([self.plan])
        planner.assert_called_once()
        self.assertEqual(len(planner.call_args.kwargs["scenes"]),2)
        self.assertEqual(sum(p["target_duration_s"] for p in segments),target)
        self.assertEqual(scenes["workshop"][1]["U001"]["spoken_line"],"领航员：松开缆绳。")
        self.assertEqual(scenes["bridge"][1]["U001"]["spoken_line"],"领航员: We are clear.")

    def test_invalid_total_wrong_scene_and_missing_speech_are_replanned(self):
        from copy import deepcopy
        for kind in ("total","order","speech"):
            bad = deepcopy(self.plan)
            if kind=="total": bad["segments"][1]["target_duration_s"]=5
            elif kind=="order": bad["segments"].reverse()
            else: bad["segments"][1]["embedded_speech"]=[]
            with self.subTest(kind=kind):
                planner,_ = self.run_plan([bad,self.plan])
                self.assertEqual(planner.call_count,2)
                self.assertTrue(planner.call_args.kwargs["scene"]["validation_error"])

    def test_timing_conflict_keeps_script(self):
        from core.production import EpisodeTimingConflict
        self.data['episode_target_duration_s']=4
        self.episode['scenes'][0]['content']='领航员：'+'请大家依次核对舱单。'*12
        self.plan['episode_target_duration_s']=4
        for p in self.plan['segments']: p['target_duration_s']=2
        with self.assertRaisesRegex(EpisodeTimingConflict,'原声'):
            self.run_plan([self.plan])
        self.assertIn('核对舱单',self.episode['scenes'][0]['content'])

    def test_fixed_target_lends_spare_seconds_to_the_whole_line(self):
        self.plan["segments"][0]["target_duration_s"] = 10
        self.plan["segments"][1]["target_duration_s"] = 2
        _, (_, segments, target) = self.run_plan([self.plan])
        self.assertEqual([8, 4], [seg["target_duration_s"] for seg in segments])
        self.assertEqual(target, 12)

    def test_overloaded_group_splits_between_original_units(self):
        self.data.pop("episode_target_duration_s")
        self.plan["episode_target_duration_s"] = None
        self.episode["scenes"] = [dict(scene_id="a", content="甲：One two three four.\n乙：Five six seven eight.")]
        self.plan["segments"] = [dict(scene_id="a",unit_ids=["U001","U002"],target_duration_s=5)]
        self.caps["max_seconds"] = 6
        _, (scenes, segments, _) = self.run_plan([self.plan])
        self.assertEqual([["U001"],["U002"]], [s["unit_ids"] for s in segments])
        self.assertEqual([4,4], [s["target_duration_s"] for s in segments])
        self.assertEqual("Five six seven eight.", scenes["a"][1]["U002"]["speech"][0]["text"])

    def test_line_budget_counts_pauses_and_speaker_changes(self):
        from core.production_speech import speech_floor_ms, speech_item
        voice = speech_item("姜妃", "That night, the Emperor dined in my chambers and stayed over. "
                            "I braced for the worst, but he merely held me quietly as we slept.")
        self.assertEqual(speech_floor_ms([voice]), 14900)
        lines = [speech_item("甲","等等。"), speech_item("乙","Wait here.")]
        self.assertEqual(speech_floor_ms(lines), 3450)
        self.assertEqual(speech_floor_ms([]), 0)

    def test_unspecified_or_text_target(self):
        del self.data['episode_target_duration_s']
        self.plan['episode_target_duration_s']=None
        self.assertIsNone(self.run_plan([self.plan])[1][2])
        self.data['idea']='本集时长 12 秒。'
        self.plan.update(episode_target_duration_s=12,duration_evidence=self.data['idea'])
        self.assertEqual(self.run_plan([self.plan])[1][2],12)

    def test_design_reserves_spoken_time_and_retains_target_after_continuity_patch(self):
        from core.production import design_episode
        self.data["video_model"] = self.caps["model"]
        self.episode.update(content="",act_title="启航")
        self.episode["scenes"] = [dict(scene_id="a",assets=["dock"],content=
            '领航员（画外音）：Before the ferry leaves please check the ropes and read the manifest.\n'
            '<action>指示灯亮起。</action>')]
        self.script["asset_catalog"] = {"dock":dict(name="码头",group="settings")}
        self.plan["segments"] = [dict(scene_id="a",unit_ids=["U001","U002"],target_duration_s=12)]
        self.plan["episode_target_duration_s"] = 12
        def design(first):
            return dict(generation_mode="multiref2v",visual_plan=dict(sources=[dict(look_id="dock",purpose="空间")]),
                        shots=[dict(unit_id="U001", duration=first, content="领航员转身看向舷窗。"),
                               dict(unit_id="U002", duration=12-first, content="指示灯亮起。")])
        patch=dict(segment_id="seg_01_01",path=["shots",0,"content"],value="领航员转向舷窗。")
        with mock.patch("core.production.ask", side_effect=[
            self.plan,design(1),dict(issues=[],patches=[patch])]) as calls:
            result=design_episode(StoryboardAgent(),self.data,self.episode,self.script,[])
        self.assertEqual(calls.call_count,3)
        self.assertGreaterEqual(result["segments"][0]["shots"][0]["duration"],3)
        self.assertEqual(result["target_duration_s"],12)
        shot = result["segments"][0]["shots"][0]
        self.assertEqual(shot["content"],patch["value"])
        self.assertTrue(shot["spoken_line"].startswith("领航员（画外音）："))

    def test_repetition_in_source_is_preserved(self):
        unit=self.episode["scenes"][1]
        unit["content"]='<action>She says, “Go!” Then she shouts, “Go!”</action>'
        import copy
        bad=copy.deepcopy(self.plan)
        row=dict(unit_id="U001",speaker="她",text="Go!")
        bad["segments"][1]["embedded_speech"]=[row]
        self.plan["segments"][1]["embedded_speech"]=[row,row]
        planner,(scenes,_,_)=self.run_plan([bad,self.plan])
        self.assertEqual(planner.call_count,2)
        self.assertEqual(scenes["bridge"][1]["U001"]["spoken_line"],"她: Go!\n她: Go!")

    def test_mixed_voice_types_reach_the_same_shot_in_order(self):
        from core.production_media import timeline
        from core.production_speech import speech_item
        shot = dict(shot_number=1, duration=8, content="她走到窗边。",
                    speech=[speech_item("领航员", "Hold here.", kind="dialogue"),
                            speech_item("领航员", "Will it last?", kind="thought"),
                            speech_item("旁白", "The tide was turning.", kind="narration")])
        result = timeline(dict(shots=[shot]))
        self.assertEqual(result, "Shot 1 [0–8s] 她走到窗边。 领航员: “Hold here.” "
                         "领航员 (inner voice, off-screen): “Will it last?” Narrator (off-screen): “The tide was turning.”")

    def test_unquoted_voiceover_keeps_original_and_gets_time_without_a_deadline(self):
        del self.data["episode_target_duration_s"]
        self.plan["episode_target_duration_s"] = None
        line = "I knew the ship had sailed without the letter."
        self.episode["scenes"][1]["content"] = "<action>" + line + "</action>"
        plan = self.plan["segments"][1]
        plan.update(target_duration_s=2, embedded_speech=[
            dict(unit_id="U001", kind="narration", speaker="领航员", text=line)])
        _, (scenes, segments, _) = self.run_plan([self.plan])
        item = scenes["bridge"][1]["U001"]["speech"][0]
        self.assertEqual((item["kind"], item["text"]), ("narration", line))
        self.assertGreaterEqual(segments[1]["target_duration_s"], 3)

    def test_spoken_translation_removed_from_previous_default_not_custom_edits(self):
        from core.production_media import timeline
        from core.production_speech import visual_contains_speech
        source='[MSVBench shot 001] '+json.dumps(dict(script=dict(description="The pilot says, 'We are clear.' Setting: Dock.")))
        shot=dict(content='他抬手说：“已经通过。” 门牌写着“出口”。',duration=3,shot_number=1,source_text=source)
        seg=dict(shots=[shot])
        old= '镜头1 [0–3s] '+shot['content']+' 原声：“We are clear.”'
        result=timeline(seg,old)
        self.assertNotIn('已经通过',result)
        self.assertIn('门牌写着“出口”',result)
        self.assertEqual(result.count('We are clear.'),1)
        self.assertEqual(timeline(seg,'手动定稿'), '手动定稿')
        self.assertTrue(visual_contains_speech('他喊出“可以起航了”。','领航员：We are clear.'))
        self.assertFalse(visual_contains_speech('他看向“出口”标志。','领航员：We are clear.'))
        self.assertFalse(visual_contains_speech('门牌写着“OPEN”。','领航员：OPEN'))
        self.assertTrue(visual_contains_speech('他喊道：“停船！”',''))
