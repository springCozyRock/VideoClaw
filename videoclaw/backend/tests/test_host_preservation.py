"""Reproducer for a host dropping an already-satisfied target from adoption checks."""
from tempfile import TemporaryDirectory
from unittest import TestCase
from longvideoharness import Harness
from longvideoharness.adapters.videoclaw import VideoClaw
from pathlib import Path
from unittest import mock


class HostPreservation(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Harness(tmp.name)
        self.memory=VideoClaw(self.store,Path(tmp.name))
        path=str(Path(tmp.name)/"original.mp4")
        Path(path).write_bytes(b"original")
        self.clip=dict(selected=path,records={path:dict(submitted_prompt="base",params={"model":"wan-test"})})
        self.version=self.store.record("clip_version",path,dict(media=path))

    def test_existing_match_reaches_ranker(self):
        from longvideoharness.diagnostics.repair.video_choices import schedule_video_choices
        from longvideoharness.cue_ahead import cue
        targets=[dict(id="color",requirement="green"),dict(id="action",requirement="turns back")]
        review=self.store.record("cue_output_review","r",dict(targets=targets,results=[
            dict(id="color",status="conflict",observation="red"),dict(id="action",status="match",observation="turns")]))
        ticket=cue(self.store,"review",[],lambda _:dict(review=review))
        ticket[1].result(timeout=5)
        def render(**kw):
            Path(kw["save_path"]).write_bytes(b"video")
        with mock.patch("longvideoharness.diagnostics.repair.video_choices.live_strategy",return_value=(review,dict(action="repair",impact="high",
                target={"field":"prompt"},change="green",fixed="turn"))), mock.patch("core.production_media.usable_video",
                side_effect=lambda p:Path(p).is_file()), mock.patch("models.video_client.VideoClient.generate_video",
                side_effect=render), mock.patch("longvideoharness.diagnostics.repair.video_choices.rank_videos",
                side_effect=lambda paths,criteria,store:dict(best="B",resolved=True,reason="ok",
                    comparison_status="verified",versions={label:{"R"+str(i+1):{} for i in range(len(criteria))}
                                                          for label in ("A","B")})) as rank:
            schedule_video_choices(self.memory,dict(segment_id="s"),self.clip,self.version,ticket,dict(video_model="wan-test"))
            key=self.clip["best3_video"]["key"]
            cue(self.store,"video-choices",[key],lambda _: self.fail("missing job"))[1].result(timeout=8)
        self.assertEqual(["color","action"],[x["id"] for x in rank.call_args.args[1]])
