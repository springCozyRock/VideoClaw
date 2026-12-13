import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from longvideoharness import Harness
from longvideoharness.diagnostics.detection.scanner import job, run_job
from longvideoharness.diagnostics.detection.storyboard_text import media_evidence


class PlainMediaEvidenceTest(unittest.TestCase):
    def test_two_ranges_on_one_attachment(self):
        window = dict(mode="av", start=19, end=25)
        rows = [dict(id=f"hidden-{i}", role="output_av", segment="internal", window=window,
                     seconds=19+i, end_seconds=22+i, local_start=i, local_end=3+i) for i in (0,3)]
        text, paths, aliases = media_evidence("MV2", rows, lambda w: "clip.mp4")
        self.assertEqual(paths, ["clip.mp4"])
        self.assertEqual(set(aliases), {"Clip 1","Clip 2"})
        self.assertEqual(text.count("attachment 1"), 2)
        self.assertIn("Review 3-6 s", text)
        self.assertNotIn("hidden-", text)
        self.assertNotIn("internal", text)

    def test_dialogue_finding_round_trip(self):
        with TemporaryDirectory() as folder:
            store = Harness(folder)
            seq = store.record("storyboard","board",{})
            unit = dict(unit_id="internal-unit",duration=3,content="She opens the door.",
                        speech=[dict(speaker="Mei",text="Wait here.")])
            board = dict(seq=seq,id="internal-board",role="storyboard",text=[unit])
            clip = dict(seq=seq,id="internal-media",role="output_av",covers_segment=True,covers_unit=True,
                        window=dict(mode="av", start=10, end=13,source="clip.mp4"),
                        seconds=10,end_seconds=13,local_start=0,local_end=3)
            task = job("V3","internal-target",[board,clip])
            task["cards"] = {"V-E1":task["cards"]["V-E1"]}
            finding = dict(subject="Mei",expected="Wait here.",observation="Mei says Wait.",
                           attribution_tags=["line misread or words dropped"],severity="moderate",
                           source_id="Shot 1",expected_quote="Wait here.",evidence=[
                               dict(id="Shot 1",quote="Wait here.",observed="Scripted line."),
                               dict(id="Clip 1",observed="One word is missing.",start_s=1,end_s=2)])
            judge = Mock(return_value=dict(results=[dict(dimension="Dialogue Delivery",status="detected",
                                                         reason="Missing word.",findings=[finding])]))
            with patch("longvideoharness.diagnostics.detection.scanner.render",return_value="clip.mp4"), \
                 patch("longvideoharness.diagnostics.detection.scanner.digital_silence",return_value=False):
                data = run_job(store,task,judge)["data"]
            prompt, files = judge.call_args.args
            self.assertEqual(files, ["clip.mp4"])
            self.assertNotIn("internal-", prompt)
            self.assertIn("Shot 1 [3 seconds] She opens the door.", prompt)
            self.assertEqual(data["results"][0]["status"], "detected", data["results"][0])
            self.assertEqual(data["results"][0]["findings"][0]["source_id"], "internal-board")
            locs = data["problem_instances"][0]["localization"]
            self.assertEqual(locs[0]["shot_id"], "internal-unit")
            self.assertEqual(locs[1]["episode_start_s"], 11)
