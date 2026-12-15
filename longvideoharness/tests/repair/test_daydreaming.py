"""Offline routing, controls and counterfactuals. Nothing in this file submits a job."""
from dataclasses import replace
from unittest import TestCase

from longvideoharness.repair.detection.protocol import TAGS
from longvideoharness.repair.detection.triage import lane, triage
from longvideoharness.repair.planning.daydreaming import Budget, Intervention, decide


class Triage(TestCase):
    def test_all_current_pairs_and_same_tag_in_two_stages(self):
        for code, tags in TAGS.items():
            for tag in tags:
                self.assertIn(lane(code, tag), ("priority", "conditional", "audit"))
        self.assertEqual("priority", lane("MV-C1", "garment colour change"))
        self.assertEqual("conditional", lane("V-C1", "garment colour change"))

    def test_multi_tag_and_legacy(self):
        self.assertEqual("audit", triage("S-A1", {"tag": "minor beat omitted"}))
        both = dict(attribution_tags=["minor beat omitted", "key event omitted"])
        self.assertEqual("priority", triage("S-A1", both))
        both["attribution_tags"].append("retired")
        self.assertEqual("unsupported", triage("S-A1", both, required=True))
        self.assertEqual("unsupported", triage("V-E2", {"tag": "wrong speaker"}))

    def test_overrides_do_not_change_vocabulary(self):
        observation = dict(tag="visible noise")
        self.assertEqual("audit", triage("I-A1", observation))
        self.assertEqual("priority", triage("I-A1", observation, required=True))
        self.assertEqual("priority", triage("I-A1", dict(observation, severity="major")))
        self.assertEqual("priority", triage("used_asset_alignment", {"tag": "binding conflict"}))


class Decisions(TestCase):
    def setUp(self):
        self.problem = dict(problem_id="p", artifact_version_id="versionA", dimension_id="V-D4",
                            attribution_tags=["events out of order"], severity="major",
                            localization=[{"segment_id": "s1"}], evidence=[{"event_seq": 1}])
        self.review = dict(problem_id="p", artifact_version_id="versionA", verdict="confirmed",
                           impact="high", new_evidence_seqs=[5])
        self.plan = Intervention("p", "versionA", 1, "repair_video", "too little time to complete",
                                 "extend the beat", "same actors", "complete action and check joins",
                                 upstream_checked=True, fingerprint="longer_beat")

    def advise(self, **overrides):
        args = dict(problem=self.problem, selected_version="versionA", review=self.review,
                    intervention=self.plan, applicable=True, lineage=(1, 3), budget=Budget(2, 1))
        return decide(**dict(args, **overrides))

    def test_detection_or_confirmation_alone_cannot_spend(self):
        self.assertEqual("recheck", self.advise(review=None)["action"])
        self.assertEqual("check_scope", self.advise(applicable=None)["action"])
        self.assertEqual("keep", self.advise(review=dict(self.review, impact="low"))["action"])
        self.assertEqual("investigate", self.advise(intervention=None)["action"])
        self.assertEqual("collect_evidence", self.advise(conflict=True)["action"])
        self.assertEqual("keep", self.advise(applicable=False)["action"])
        self.assertEqual("keep", self.advise(review=dict(self.review, verdict="false_positive"))["action"])
        inconsistent = dict(self.review, observation_status="observed", requirement_status="satisfied")
        self.assertEqual("collect_evidence", self.advise(review=inconsistent)["action"])

    def test_stale_and_foreign_evidence(self):
        for args in [dict(selected_version="new"), dict(lineage=(42,)),
                     dict(review=dict(self.review, problem_id="other")),
                     dict(intervention=replace(self.plan, version="old")),
                     dict(problem=dict(self.problem, evidence=[])),
                     dict(intervention=replace(self.plan, upstream_checked=False))]:
            self.assertEqual(0, self.advise(**args)["videos"])

    def test_image_cap_uses_the_original_too(self):
        plan = replace(self.plan, action="repair_image")
        self.assertEqual(1, self.advise(intervention=plan, budget=Budget(4, 0))["images"])
        last = self.advise(intervention=plan, budget=Budget(5, 0))
        self.assertEqual(("stop", 0, 0), (last["action"], last["images"], last["videos"]))
        existing = self.advise(intervention=replace(plan, action="reuse_material"), budget=Budget(5, 0))
        self.assertEqual("reuse_material", existing["action"])

    def test_third_draw_needs_both_new_evidence_and_different_change(self):
        plan = replace(self.plan, previous=("correction",), new_evidence=(5,))
        for rejected in (replace(plan, fingerprint="correction"), replace(plan, previous=()),
                         replace(plan, new_evidence=()), replace(plan, new_evidence=(7,))):
            self.assertEqual(0, self.advise(intervention=rejected, budget=Budget(2, 2))["videos"])
        self.assertEqual(1, self.advise(intervention=plan, budget=Budget(2, 2))["videos"])
        self.assertEqual(0, self.advise(intervention=plan, budget=Budget(2, 3))["videos"])

    def test_sampling_once_no_pending_or_missing_budget(self):
        plan = replace(self.plan, action="retry_original_once", retry_eligible=True)
        self.assertEqual(1, self.advise(intervention=plan)["videos"])
        self.assertEqual(0, self.advise(intervention=plan, budget=Budget(0, 2))["videos"])
        self.assertEqual(0, self.advise(intervention=plan, budget=None)["videos"])
        self.assertEqual("reconcile", self.advise(budget=Budget(1, 1, pending=True))["action"])
        with self.assertRaises(ValueError):
            Budget(0, -1)

    def test_planned_change_and_injection_mismatch(self):
        problem = dict(self.problem, dimension_id="MV-C1", attribution_tags=["garment style change"])
        self.assertEqual("keep", self.advise(problem=problem, applicable=False)["action"])
        plan = replace(self.plan, action="recompile_context")
        result = self.advise(problem=problem, applicable=True, intervention=plan)
        self.assertEqual(plan.preserve, result["intervention"]["preserve"])
        self.assertEqual(plan.verify, result["intervention"]["verify"])
        self.assertEqual(("recompile_context", 0, 0), (result["action"], result["images"], result["videos"]))

    def test_multiref_without_keyframe_and_unresolved_binding(self):
        # A reported rabbit swap conflicts with the actual attachment order.
        problem = dict(self.problem, dimension_id=None, check_id="used_asset_alignment",
                       check_tags=["binding conflict"])
        result = self.advise(problem=problem, conflict=True, budget=Budget(0, 1))
        self.assertEqual(("collect_evidence", 0, 0), (result["action"], result["images"], result["videos"]))
        # No independent keyframe is necessary once the actual inputs have been checked.
        self.assertEqual("repair_video", self.advise(budget=Budget(0, 1))["action"])

    def test_intended_transformation_versus_wrong_window(self):
        # Controlled DB_069 variant. The host resolves the intent for the current window.
        change = dict(self.problem, dimension_id="MV-C1", attribution_tags=["identity drift"])
        self.assertEqual("keep", self.advise(problem=change, applicable=False)["action"])
        wrong_window = replace(self.plan, action="recompile_context", change="bind look for U006")
        advice = self.advise(problem=change, intervention=wrong_window, required=True)
        self.assertEqual(("recompile_context", 0), (advice["action"], advice["videos"]))

    def test_auxiliary_checks_and_no_independent_review(self):
        aux = dict(self.problem, dimension_id=None, attribution_tags=[],
                   check_id="reference_alignment", check_tags=["binding conflict"])
        self.assertEqual("recheck", self.advise(problem=aux, review=None)["action"])
        self.assertEqual("collect_evidence", self.advise(problem=aux, conflict=True)["action"])
        soft = dict(self.problem, dimension_id="MV-C2", attribution_tags=["furnishing change"], severity="minor")
        self.assertEqual("check_scope", self.advise(problem=soft, review=None, applicable=None)["action"])
        self.assertEqual("recheck", self.advise(problem=soft, review=None, applicable=True)["action"])
