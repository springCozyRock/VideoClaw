import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from core.video_submission import Submission, SubmissionUncertain
from core import production_media
from models.video_dashscope import DashscopeVideoClient, VideoSynthesis
import production_batch


class SubmissionTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.marker = self.root / "clip.pending"
        self.movie = self.root / "clip.mp4"
        self.client = DashscopeVideoClient.__new__(DashscopeVideoClient)
        self.client.api_key = "offline"

    def journal(self):
        return Submission(self.marker, self.movie)

    def generate(self, destination):
        self.client.generate_video("test",None,destination,model="wan3.0-video")
        return "test", None, None

    def test_timeout_and_restart_never_submit_again(self):
        with mock.patch.object(VideoSynthesis,"async_call",side_effect=TimeoutError()) as submit:
            for _ in range(2):
                with self.assertRaises(SubmissionUncertain):
                    self.journal().run(None,self.generate,"wan3.0-video")
            self.assertEqual(submit.call_count,1)

    def test_resume_by_receipt_after_poll_failure(self):
        response = SimpleNamespace(status_code=200,output={"task_id":"known-task"})
        raw = mock.Mock()
        def download(task,path):
            self.assertEqual(task,"known-task")
            Path(path).write_bytes(b"download")
        raw.Dashscope_client.resume_video.side_effect = download
        with mock.patch.object(VideoSynthesis,"async_call",return_value=response) as submit, mock.patch.object(
                self.client,"resume_video",side_effect=TimeoutError()):
            with self.assertRaises(SubmissionUncertain):
                self.journal().run(raw,self.generate,"wan3.0-video")
            self.assertEqual(json.loads(self.marker.read_text())["task_id"],"known-task")
            self.assertEqual(self.journal().run(raw,self.generate,"wan3.0-video"),("test",None))
            self.assertTrue(self.movie.exists())
            self.assertEqual(submit.call_count,1)

    def test_other_providers_resume_the_recorded_task(self):
        for model, client_name in (("doubao-seedance-2","seedance_client"),("kling-v2","kling_client")):
            with self.subTest(model=model):
                raw = mock.Mock()
                journal = self.journal()
                journal.save(state="accepted",task_id="existing",prompt="p")
                generate = mock.Mock()
                journal.run(raw,generate,model)
                getattr(raw,client_name).resume_video.assert_called_once_with("existing",str(self.movie))
                generate.assert_not_called()

    def test_preflight_does_not_poison_restart(self):
        with self.assertRaises(ValueError):
            self.journal().run(None,mock.Mock(side_effect=ValueError()),"wan3.0-video")
        self.assertFalse(self.marker.exists())
        self.journal().run(None,mock.Mock(return_value=("ok",None,None)),"wan3.0-video")

    def test_plaintext_legacy_marker_requires_reconciliation(self):
        self.marker.write_text(str(self.movie))
        submit = mock.Mock()
        with self.assertRaises(SubmissionUncertain):
            self.journal().run(None,submit,"wan3.0-video")
        submit.assert_not_called()

    def test_corrupt_and_missing_cache_do_not_complete_or_submit(self):
        seg = dict(segment_id="s",scene_id="room",generation_mode="fflf2v",segment_number=1,total_duration=2,shots=[])
        inputs = {"storyboard":{"episodes":[{"episode_number":1,"segments":[seg]}]},
                  "reference_generation":{"scenes":[]}}
        signature = production_media.signature(["p",{"model":"x"},None])
        inputs["video_generation"] = {"clips":[dict(id="s",status="done",selected=str(self.movie),signature=signature)]}
        agent = mock.Mock()
        agent._video_base.return_value = self.root
        agent._session_artifacts.return_value = inputs
        with mock.patch("core.harness_hooks.adapter_for",return_value=None), mock.patch.object(
                production_media,"video_request",return_value=("p",{"model":"x"})):
            for corrupt in (False, True):
                if corrupt:
                    self.movie.write_bytes(b"partial download")
                result = production_media.videos(agent,{"session_id":"test"}, {})
                self.assertFalse(result["stage_completed"])
                self.assertEqual(result["payload"]["clips"][0]["missing_video"],str(self.movie))
            agent._generate_video_with_doctor.assert_not_called()


class SupervisorTest(TestCase):
    def test_manual_review_stops_and_recovery_keeps_case_scope(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root/"msvbench"/"one"
            folder.mkdir(parents=True)
            status = folder/"status.json"
            status.write_text(json.dumps(dict(state="needs_review")))
            with mock.patch("subprocess.run") as launch:
                production_batch.supervise(root,"msvbench",selected=["one"])
                launch.assert_not_called()
                status.write_text(json.dumps(dict(state="blocked",error="timeout")))
                with mock.patch("time.sleep",side_effect=InterruptedError), self.assertRaises(InterruptedError):
                    production_batch.supervise(root,"msvbench",selected=["one"],workers=1)
                argv = launch.call_args.args[0]
                self.assertEqual(argv[argv.index("--case")+1],"one")
                self.assertEqual(argv[argv.index("--case-workers")+1],"1")
                self.assertIn("--recover-only",argv)
