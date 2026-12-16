from pathlib import Path
from threading import Event
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from core import harness_cues as hc
from longvideoharness.diagnostics.repair.video_choices import assembly_choice
from longvideoharness import Harness
from longvideoharness.adapters.videoclaw import VideoClaw
from longvideoharness.cue_ahead import cue,ready_version


class Best3Test(TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.store=Harness(temp.name)
        self.memory=VideoClaw(self.store,self.root)

    def test_pending_work_never_blocks_text_forecast_or_output(self):
        release=Event()
        ticket=cue(self.store,"slow",[],lambda _:{"ok":release.wait(5)})
        try:
            self.assertEqual(hc.apply_text(self.memory,{"segment_id":"s"},ticket),({"segment_id":"s"},[]))
            self.assertEqual(hc.scoped_notes(self.memory,ticket,1),{})
            checks=hc.SegmentChecks(self.memory,{},False)
            clip=dict(id="s")
            checks.review(clip,ticket)
            self.assertEqual(checks.finish()["status"],"pending")
            self.assertFalse(ticket[1].done())
        finally:
            release.set()
            ticket[1].result(timeout=5)

    def test_reference_budget_and_selection_while_c_is_running(self):
        a,b,c=[self.root/k for k in "ABC"]
        for path in (a,b,c): path.write_text(path.name)
        note=self.store.record("note","test",dict(summary="source material"))
        seg=dict(scene_id="x",generation_mode="multiref2v")
        rows=[dict(id="slot",brief=dict(look_id="x"),selected=str(a))]
        art=dict(character_design=dict(settings=[dict(id="x")]))
        data=dict(image_it2i_model="model")
        started,release=Event(),Event()
        def generate(job,edit,resume):
            if job["key"].endswith("-C"):
                started.set()
                release.wait(5)
                return str(c)
            return str(b)
        def judge(prompt,images):
            if prompt.startswith(hc.IMAGE): return dict(status="conflict",observation="wrong material")
            if prompt.startswith(hc.PAIR): return dict(construction="conflict",surrounding_layout="preserved",observation="revise support")
            return dict(best=2,reason="B preserves layout and improves the target")
        with mock.patch("longvideoharness.diagnostics.repair.cues.reference_image_ticket.applies_to_segment",return_value=True),mock.patch.object(hc,"judge",side_effect=judge),mock.patch(
                "longvideoharness.diagnostics.repair.executor.ProductionServices.generate_reference",side_effect=generate) as render:
            def schedule():
                return hc.reference_tickets(self.memory,seg,rows,art,{("x","x"):note},data)["slot"]
            ticket=schedule()
            try:
                self.assertTrue(started.wait(4))
                self.assertEqual(ready_version(self.store,ticket)["data"]["path"],str(b))
            finally:
                release.set()
            ticket[1].result(timeout=5)
            self.assertEqual(ready_version(self.store,ticket)["data"]["path"],str(b))
            schedule()[1].result(timeout=5)
            self.assertEqual(render.call_count,2)
            self.assertIn("revise support",render.call_args.args[1]["prompt"])

    def test_assembly_pins_ready_winner_and_respects_override(self):
        a,b,c=[str(self.root/k) for k in "ABC"]
        for p in (a,b,c): Path(p).touch()
        clip=dict(selected=a,records={a:"A",c:"manual"},best3_video=dict(key="k",baseline=a))
        for label,path in [("B",b),("C",c)]:
            self.store.record("best3_video_candidate","k-"+label,dict(path=path,record=label))
        self.store.record("best3_video_rank","k",dict(paths=[a,b],winner=b))
        self.assertEqual(assembly_choice(self.store,clip),(b,"B"))
        self.store.record("best3_video_rank","k",dict(paths=[a,b,c],winner=c))
        self.assertEqual(assembly_choice(self.store,clip),(b,"B"))
        self.assertEqual(assembly_choice(self.store,dict(clip,selected=c)),(c,"manual"))

    def test_no_repeat_of_failed_edit_and_no_unverified_replacement(self):
        from longvideoharness.diagnostics.repair.video_choices import schedule_video_choices
        from longvideoharness.adaptive import fingerprint
        baseline=str(self.root/"a.mp4")
        Path(baseline).write_bytes(b"baseline")
        native=dict(submitted_prompt="scene",params={"model":"wan-test"})
        clip=dict(id="s",selected=baseline,records={baseline:native})
        version=self.store.record("clip_version",baseline,{"media":baseline})
        review=self.store.record("cue_output_review","review",dict(
            targets=[dict(id="t",requirement="material")],
            results=[dict(id="t",status="conflict",observation="wrong material")]))
        ticket=cue(self.store,"review",[],lambda _:dict(review=review))
        ticket[1].result(timeout=5)
        done=Event()
        def rank(paths,criteria,store):
            if len(paths)==2: done.set()
            return dict(best="B",resolved=False,reason="preserve geometry")
        def render(**kwargs):
            Path(kwargs["save_path"]).write_bytes(b"alternative")
        with mock.patch("longvideoharness.diagnostics.repair.video_choices.live_strategy",return_value=(review,dict(action="repair",target={"field":"prompt"},change="fix",fixed="rest"))),mock.patch("longvideoharness.diagnostics.repair.video_choices.rank_videos",side_effect=rank),mock.patch(
            "core.production_media.usable_video",side_effect=lambda p:Path(p).is_file()),mock.patch(
            "models.video_client.VideoClient.generate_video",side_effect=render) as paid:
            schedule_video_choices(self.memory,dict(segment_id="s"),clip,version,ticket,dict(video_model="wan-test"))
            self.assertTrue(done.wait(5))
            key=fingerprint(["s",version])
            cue(self.store,"video-choices",[key],lambda _:self.fail("unexpected work"))[1].result(timeout=5)
            self.assertEqual(paid.call_count,1)
            self.assertEqual(assembly_choice(self.store,clip)[0],baseline)
            self.assertIsNone(self.store.latest("best3_video_render",key+"-C"))
            schedule_video_choices(self.memory,dict(segment_id="s"),clip,version,ticket,dict(video_model="wan-test"))
            self.assertEqual(paid.call_count,1)

    def test_one_stochastic_retry_keeps_actual_request_and_stops_when_cause_unknown(self):
        from longvideoharness.diagnostics.repair.video_choices import schedule_video_choices
        from longvideoharness.adaptive import fingerprint
        baseline=str(self.root/"a.mp4")
        Path(baseline).write_bytes(b"a")
        ref=self.root/"same.png"
        ref.write_bytes(b"reference")
        params={"model":"wan-test","reference_image_paths":[str(ref)]}
        native=dict(submitted_prompt="unchanged",params=params)
        clip=dict(selected=baseline,records={baseline:native})
        from core.harness_hooks import media_snapshot
        rid=self.store.record("video_attempt","s/initial",dict(params,prompt="unchanged",save_path=baseline))
        self.store.record("submitted_media_snapshot",str(rid),dict(hashes=media_snapshot(params)),inputs=[rid])
        ver=self.store.record("clip_version",baseline,dict(media=baseline),inputs=[rid])
        review=self.store.record("cue_output_review","r",dict(targets=[dict(id="t",requirement="same object")],
            results=[dict(id="t",status="conflict",observation="unexplained")]))
        ticket=cue(self.store,"review",[],lambda _:dict(review=review))
        ticket[1].result(timeout=5)
        done=Event()
        def decision(*args):
            done.set()
            return review,dict(action="retry_original_once")
        def render(**kw): Path(kw["save_path"]).touch()
        with mock.patch("longvideoharness.diagnostics.repair.video_choices.live_strategy",side_effect=decision),mock.patch(
            "longvideoharness.diagnostics.repair.video_choices.rank_videos",return_value=dict(best="A",resolved=False,reason="persists")),mock.patch(
            "core.production_media.usable_video",side_effect=lambda p:Path(p).is_file()),mock.patch(
            "longvideoharness.diagnostics.repair.video_choices.frames",return_value=[]),mock.patch(
            "models.video_client.VideoClient.generate_video",side_effect=render) as paid:
            schedule_video_choices(self.memory,dict(segment_id="s"),clip,ver,ticket,dict(video_model="wan-test"))
            self.assertTrue(done.wait(5))
            key=fingerprint(["s",ver])
            cue(self.store,"video-choices",[key],lambda _:self.fail("unexpected"))[1].result(timeout=5)
            self.assertEqual(1,paid.call_count)
            self.assertEqual({"prompt":"unchanged",**params},{k:v for k,v in paid.call_args.kwargs.items() if k!="save_path"})
            self.assertIsNone(self.store.latest("best3_video_render",key+"-C"))


    def test_changed_attachment_disqualifies_same_request_retry(self):
        from core.harness_hooks import media_snapshot
        from longvideoharness.diagnostics.repair.video_choices import original_request
        media=self.root/"ref.png"
        media.write_bytes(b"first")
        params=dict(model="test",prompt="p",image_path=str(media))
        rid=self.store.record("video_attempt","s",params)
        self.store.record("submitted_media_snapshot",str(rid),dict(hashes=media_snapshot(params)),inputs=[rid])
        version=self.store.record("clip_version","s",{},inputs=[rid])
        self.assertIsNotNone(original_request(self.store,version,{}))
        media.write_bytes(b"second")
        self.assertIsNone(original_request(self.store,version,{}))

    def test_joint_patch_keeps_baseline_and_combines_reference_slots(self):
        from longvideoharness.diagnostics.repair.video_choices import prepare_media, prepare_text
        seg=dict(segment_id="s",shots=[dict(unit_id="u",content="old state")])
        native=dict(submitted_prompt="Shot 1 old state. Keep light stable.",params=dict(reference_image_paths=["a","b"]))
        edit=dict(target=dict(segment="s",field="shots[unit_id=u].content"),before="old state",after="new state")
        refs=[dict(target=dict(segment="s",field=f"reference_image_paths[{i}]"),change="update") for i in range(2)]
        plan=dict(edits=[edit,*refs],fixed="lighting",action="repair")
        board,prompt=prepare_text(seg,native,plan)
        self.assertEqual("new state",board["shots"][0]["content"])
        self.assertEqual("old state",seg["shots"][0]["content"])
        self.assertEqual("Shot 1 new state. Keep light stable.",prompt)
        def revise(store,command,snapshot,step,data,path):
            images=list(snapshot["params"]["reference_image_paths"])
            index=int(step["target"]["field"][-2]);images[index]+="2"
            return dict(reference_image_paths=images)
        with mock.patch("longvideoharness.diagnostics.repair.video_choices.revised_reference",side_effect=revise):
            params=prepare_media(self.store,1,native,plan,{},"out")
        self.assertEqual(["a2","b2"],params["reference_image_paths"])
        self.assertEqual(["a","b"],native["params"]["reference_image_paths"])
