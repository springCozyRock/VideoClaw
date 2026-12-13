import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from longvideoharness.diagnostics.repair.video_choices import rank_videos


class VideoRankRegressionTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = SimpleNamespace(path=Path(temporary.name) / "events.sqlite")
        self.paths = ["original.mp4", "candidate.mp4"]
        self.criteria = [{"requirement": "cyan-green costume"}, {"requirement": "look back toward gate"}]

    def assessment(self, *, labels="AB", baseline="A", preferred="B", regression="none"):
        def evidence(label):
            return dict(id=f"{label}-{labels.index(label)+1}", start_s=0, end_s=2,
                        observed=f"Visible action and appearance of version {label}")
        versions = {
            label: {
                "R1": dict(verdict="conflict" if label == baseline else "match", reason="Visible clothing",
                           evidence=[evidence(label)]),
                "R2": dict(verdict="match", reason="Visible turn", evidence=[evidence(label)]),
            }
            for label in labels
        }
        comparisons = {
            f"{left}>{right}": dict(
                reference_version=left, candidate_version=right,
                regression=regression if left == baseline and right == preferred else "none",
                reason="Action and other visible properties compared independently of clothing",
                evidence=[evidence(left), evidence(right)],
            )
            for left in labels for right in labels if left != right
        }
        return dict(versions=versions, comparisons=comparisons, best=preferred, reason="Overall preference")

    def run_rank(self, result, *, order=None, paths=None, duration=11, has_audio=True):
        def shuffle(values):
            values[:] = order or list(range(len(values)))

        def timeline(path, cache, seq):
            return dict(path=str(path), cache=str(cache), seq=seq, sha256="media-hash",
                        duration=duration, has_audio=has_audio)

        with mock.patch("longvideoharness.diagnostics.repair.video_choices.secrets.SystemRandom") as random, mock.patch(
            "longvideoharness.diagnostics.detection.media.timeline", side_effect=timeline
        ), mock.patch("longvideoharness.diagnostics.detection.media.render", return_value="rendered-window.mp4") as render, mock.patch(
            "longvideoharness.diagnostics.repair.video_choices.judge", side_effect=result if isinstance(result, Exception) else None,
            return_value=None if isinstance(result, Exception) else result
        ) as judge:
            random.return_value.shuffle.side_effect = shuffle
            ranked = rank_videos(paths or self.paths, self.criteria, self.store)
        return ranked, judge, render

    def test_corrected_costume_with_new_action_regression_keeps_original(self):
        result, _, _ = self.run_rank(self.assessment(regression="major"))
        self.assertEqual("A", result["best"])
        self.assertFalse(result["resolved"])
        self.assertEqual("major", result["comparisons"]["A>B"]["regression"])

    def test_caller_ids_do_not_conflict_with_comparison_requirement_keys(self):
        self.criteria[0].update(id="costume", interval=[0, 11], scope="Consort Jiang")
        self.criteria[1]["id"] = "action"
        result, judge, _ = self.run_rank(self.assessment())
        payload = json.loads(judge.call_args.args[0].rsplit("\n", 1)[-1])
        self.assertEqual({"R1", "R2"}, set(payload["requirements"]))
        self.assertNotIn("id", payload["requirements"]["R1"])
        self.assertEqual([0, 11], payload["requirements"]["R1"]["interval"])
        self.assertEqual("Consort Jiang", payload["requirements"]["R1"]["scope"])
        self.assertEqual("costume", self.criteria[0]["id"])
        self.assertEqual("B", result["best"])

    def test_new_subject_duplication_rejects_otherwise_matching_candidate(self):
        assessment = self.assessment(regression="major")
        assessment["comparisons"]["A>B"]["reason"] = "The candidate introduces a duplicate main woman during the turn"
        result, _, _ = self.run_rank(assessment)
        self.assertEqual("A", result["best"])
        self.assertFalse(result["resolved"])

    def test_target_improvement_with_preserved_context_selects_candidate(self):
        result, judge, render = self.run_rank(self.assessment())
        self.assertEqual("B", result["best"])
        self.assertTrue(result["resolved"])
        self.assertEqual("verified", result["comparison_status"])
        self.assertIn("look back toward gate", judge.call_args.args[0])
        self.assertEqual(2, render.call_count)
        self.assertEqual("av", render.call_args.args[0]["mode"])

    def test_unknown_preservation_keeps_original(self):
        result, _, _ = self.run_rank(self.assessment(regression="unclear"))
        self.assertEqual("A", result["best"])
        self.assertFalse(result["resolved"])

    def test_unobservable_target_keeps_original(self):
        assessment = self.assessment()
        assessment["versions"]["B"]["R2"]["verdict"] = "unclear"
        result, _, _ = self.run_rank(assessment)
        self.assertEqual("A", result["best"])
        self.assertFalse(result["resolved"])

    def test_missing_requirement_or_comparison_never_counts_as_success(self):
        for missing in ("requirement", "comparison"):
            with self.subTest(missing=missing):
                assessment = self.assessment()
                if missing == "requirement":
                    del assessment["versions"]["B"]["R2"]
                else:
                    del assessment["comparisons"]["A>B"]
                result, judge, _ = self.run_rank(assessment)
                self.assertEqual("A", result["best"])
                self.assertEqual("unverified", result["comparison_status"])
                self.assertEqual(2, judge.call_count)

    def test_pair_comparison_requires_evidence_from_both_versions(self):
        assessment = self.assessment()
        assessment["comparisons"]["A>B"]["evidence"].pop()
        result, _, _ = self.run_rank(assessment)
        self.assertEqual("A", result["best"])
        self.assertEqual("unverified", result["comparison_status"])

    def test_reversed_pair_direction_is_rejected(self):
        assessment = self.assessment()
        assessment["comparisons"]["A>B"].update(reference_version="B", candidate_version="A")
        result, judge, _ = self.run_rank(assessment)
        self.assertEqual("A", result["best"])
        self.assertEqual("unverified", result["comparison_status"])
        self.assertEqual(2, judge.call_count)

    def test_reverse_direction_regression_does_not_reject_improved_candidate(self):
        assessment = self.assessment(labels="ABC", baseline="C", preferred="tie")
        assessment["comparisons"]["A>C"]["regression"] = "major"
        assessment["comparisons"]["B>C"]["regression"] = "major"
        result, _, _ = self.run_rank(assessment, order=[1, 2, 0], paths=["red.mp4", "green1.mp4", "green2.mp4"])
        self.assertEqual("B", result["best"])
        self.assertEqual("A", result["blind_label"])
        self.assertTrue(result["resolved"])

    def test_evidence_times_must_belong_to_supplied_media_window(self):
        assessment = self.assessment()
        assessment["versions"]["B"]["R1"]["evidence"][0]["end_s"] = 12
        result, _, _ = self.run_rank(assessment)
        self.assertEqual("A", result["best"])
        self.assertEqual("unverified", result["comparison_status"])

    def test_malformed_evidence_id_keeps_original(self):
        assessment = self.assessment()
        assessment["versions"]["B"]["R1"]["evidence"][0]["id"] = ["B-2"]
        result, _, _ = self.run_rank(assessment)
        self.assertEqual("A", result["best"])
        self.assertEqual("unverified", result["comparison_status"])

    def test_shuffled_labels_map_back_to_the_input_paths(self):
        assessment = self.assessment(baseline="B", preferred="A")
        result, _, _ = self.run_rank(assessment, order=[1, 0])
        self.assertEqual("B", result["best"])
        self.assertEqual("A", result["blind_label"])
        self.assertEqual([1, 0], result["presentation_order"])

    def test_three_versions_preserve_anonymous_mapping(self):
        assessment = self.assessment(labels="ABC", baseline="B", preferred="C")
        result, _, _ = self.run_rank(assessment, order=[2, 0, 1], paths=["a.mp4", "b.mp4", "c.mp4"])
        self.assertEqual("B", result["best"])
        self.assertEqual("C", result["blind_label"])

    def test_tie_keeps_original_after_shuffling(self):
        assessment = self.assessment(baseline="B", preferred="tie")
        assessment["versions"]["B"]["R1"]["verdict"] = "match"
        result, _, _ = self.run_rank(assessment, order=[1, 0])
        self.assertEqual("A", result["best"])
        self.assertEqual("B", result["blind_label"])

    def test_tied_safe_candidates_improve_a_conflicting_original_in_stable_order(self):
        assessment = self.assessment(labels="ABC", baseline="B", preferred="tie")
        result, _, _ = self.run_rank(assessment, order=[2, 0, 1], paths=["red.mp4", "green1.mp4", "green2.mp4"])
        self.assertEqual("B", result["best"])
        self.assertEqual("C", result["blind_label"])
        self.assertEqual(["C", "A"], result["eligible_blind_labels"])

    def test_tie_with_unknown_preservation_keeps_original(self):
        assessment = self.assessment(preferred="tie")
        assessment["comparisons"]["A>B"]["regression"] = "unclear"
        result, _, _ = self.run_rank(assessment)
        self.assertEqual("A", result["best"])
        self.assertFalse(result["resolved"])

    def test_long_video_is_checked_as_continuous_windows(self):
        _, _, render = self.run_rank({}, duration=30, has_audio=False)
        windows = [call.args[0] for call in render.call_args_list]
        self.assertEqual([(0, 15), (15, 30)] * 2, [(window["start"], window["end"]) for window in windows])
        self.assertTrue(all(window["mode"] == "video" for window in windows))

    def test_judge_failure_keeps_original(self):
        result, judge, _ = self.run_rank(RuntimeError("provider unavailable"))
        self.assertEqual("A", result["best"])
        self.assertEqual("unverified", result["comparison_status"])
        self.assertEqual(2, judge.call_count)
