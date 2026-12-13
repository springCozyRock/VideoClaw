from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from models.video_dashscope import DashscopeVideoClient, VideoSynthesis


class Wan3ParametersTests(TestCase):
    def test_explicit_controls_reach_the_provider(self):
        client = DashscopeVideoClient.__new__(DashscopeVideoClient)
        client.api_key = "offline"
        response = SimpleNamespace(status_code=200, output={"video_url": "https://example.invalid/video.mp4"})
        with TemporaryDirectory() as folder, mock.patch.object(VideoSynthesis, "async_call", return_value=response) as submit, mock.patch.object(
            client, "_download_video", return_value=str(Path(folder) / "clip.mp4")
        ):
            client.generate_video("scene", None, str(Path(folder) / "clip.mp4"),
                                  model="wan3.0-video", seed=0, audio=False, prompt_extend=False)
        self.assertEqual(0, submit.call_args.kwargs["seed"])
        self.assertIs(False, submit.call_args.kwargs["audio"])
        self.assertIs(False, submit.call_args.kwargs["prompt_extend"])

    def test_unspecified_controls_keep_provider_defaults(self):
        client = DashscopeVideoClient.__new__(DashscopeVideoClient)
        client.api_key = "offline"
        response = SimpleNamespace(status_code=200, output={"video_url": "https://example.invalid/video.mp4"})
        with TemporaryDirectory() as folder, mock.patch.object(VideoSynthesis, "async_call", return_value=response) as submit, mock.patch.object(
            client, "_download_video", return_value=str(Path(folder) / "clip.mp4")
        ):
            client.generate_video("scene", None, str(Path(folder) / "clip.mp4"), model="wan3.0-video")
        self.assertTrue({"seed", "audio", "prompt_extend"}.isdisjoint(submit.call_args.kwargs))
