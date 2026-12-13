import json
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from longvideoharness import Harness
from longvideoharness.diagnostics.detection.scanner import job, jobs, present, run_job, timed_job


def segment(*, has_audio=False):
    source = dict(id="source", role="source", seq=1, text="A rabbit says goodbye.")
    board = dict(id="board", role="storyboard", seq=1, text=[
        dict(unit_id="one", duration=4, content="The rabbit speaks.",
             speech=[dict(kind="dialogue", speaker="rabbit", text="Goodbye.")])
    ])
    track = dict(seq=1, sha256="movie-version", path="film.mp4", cache="/tmp",
                 has_audio=has_audio, duration=4)
    return dict(id="segment", scene="room", entities=["rabbit"], episode=1,
                start=0, end=4, clip=1, timeline=track, source=[source], board=board,
                request=dict(id="request", role="submitted_prompt", seq=1, text="Speak."),
                frames=[], images=[], cuts=[])


class DiagnosticRouting(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store = Harness(self.folder.name)
        self.store.record("episode", "one", {})

    def test_all_inapplicable_keeps_coverage_without_media_work(self):
        frame = dict(id="frame", role="output_frame", segment="segment", seq=1,
                     image="unreadable-frame.jpg")
        task = job("MV1", "text-only-check", [frame], na=["MV-C6"])
        task["cards"] = {"MV-C6": task["cards"]["MV-C6"]}
        task["na_reasons"] = {"MV-C6": "已确认两侧均无可读文字"}
        judge = Mock()
        with patch("longvideoharness.diagnostics.detection.scanner.present") as presentation, \
                patch("longvideoharness.diagnostics.detection.scanner.contact_sheet") as sheets:
            event = run_job(self.store, task, judge)
        judge.assert_not_called()
        presentation.assert_not_called()
        sheets.assert_not_called()
        result = event["data"]["results"]
        self.assertEqual([dict(dimension="MV-C6", status="not_applicable",
                               reason="已确认两侧均无可读文字", findings=[])], result)
        self.assertEqual([frame], event["data"]["items"])

    def test_existing_single_episode_and_keyframe_routes_remain_visible(self):
        generated = list(jobs([[segment()]]))
        v1 = next(task for task in generated if task["group"] == "V2")
        self.assertIn("V-B3", v1["na"])
        self.assertFalse(any(task["group"].startswith(("I", "MI")) for task in generated))

    def test_two_episodes_schedule_only_per_episode_checks(self):
        first = segment()
        second = dict(segment(), id="segment-two", episode=2)
        first["cuts"] = second["cuts"] = [2]
        tasks = list(jobs([[first], [second]]))
        self.assertEqual(tasks, list(jobs([[first]])) + list(jobs([[second]])))
        self.assertTrue(any(task["group"] == "MV2" for task in tasks))
        self.assertFalse(any(code.startswith("O-") for task in tasks for code in task["cards"]))

    def test_out_of_scope_history_cannot_reenter_attribution(self):
        from longvideoharness.diagnostics.detection.registry import register_findings
        from longvideoharness.diagnostics.diagnosis.investigation import inspect_finding
        for dimension in ("O-A1","V-E2","V-E3","MV-E3"):
            with self.subTest(dimension=dimension):
                finding = dict(dimension=dimension, findings=[{}])
                event = dict(data=dict(items=[], results=[finding]))
                self.assertEqual([], register_findings(self.store, event))
                seq = self.store.record("diagnostic_finding", "archived", finding)
                with self.assertRaisesRegex(ValueError, "episode evaluation scope"):
                    inspect_finding(self.store, seq, [], Mock())

    def test_audio_routing_only_schedules_speech(self):
        for has_audio in (True,False):
            current = segment(has_audio=has_audio)
            current["cuts"] = [2]
            tasks = list(jobs([[current]]))
            codes = {code for task in tasks for code in task["cards"]}
            self.assertTrue({"V-E1","MV-E1"} <= codes)
            self.assertTrue({"V-E2","V-E3","MV-E3"}.isdisjoint(codes))
            self.assertFalse(any(row.get("window",{}).get("mode")=="av"
                                 for task in tasks if task["group"] not in ("V3","MV2") for row in task["items"]))

    def test_missing_audio_keeps_speech_omission(self):
        judge = Mock()
        current = segment()
        speech = timed_job("V3", [current], "video", 0, 4, [current["board"]])
        speech["cards"] = {"V-E1": speech["cards"]["V-E1"]}
        speech["segment_probe"] = current
        speech_result = run_job(self.store, speech, judge)["data"]["results"][0]
        self.assertEqual("detected", speech_result["status"])
        self.assertEqual("Goodbye.", speech_result["findings"][0]["expected_quote"])
        judge.assert_not_called()

    def test_reference_scope_survives_presentation(self):
        scope = dict(purpose="environment", attributes=["layout", "lighting"])
        row = dict(id="room", role="reference_image", seq=1, image="room.jpg",
                   reference_scope=scope, brief=dict(purpose="background"))
        meta, paths = present([row])
        self.assertEqual(scope, json.loads(meta)[0]["reference_scope"])
        self.assertEqual(["room.jpg"], paths)


if __name__ == "__main__":
    unittest.main()
