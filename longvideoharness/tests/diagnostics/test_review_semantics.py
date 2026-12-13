import unittest
from unittest.mock import Mock

from longvideoharness.diagnostics.diagnosis.review import decide, recheck
from longvideoharness.diagnostics.repair.plan import intent_rows


class ReviewSemanticsTest(unittest.TestCase):
    def setUp(self):
        self.frames = [
            dict(id="before", role="output_frame", image="before.jpg", segment="first"),
            dict(id="after", role="output_frame", image="after.jpg", segment="second"),
        ]
        self.source = dict(id="source", role="source", seq=1,
                           text="He tucks the little rabbit into the bed made of leaves.")

    def relation(self, attribute="bedding material"):
        return dict(relation="different", attribute=attribute, impact="high", reason="The material differs.",
                    sides=[dict(id="before", fact="White fabric bedding."),
                           dict(id="after", fact="Green leaf bedding.")])

    def asset_rows(self, kind, purpose):
        return [
            dict(id="brief", role="asset_brief", text="The final scene includes two people."),
            dict(id="asset", role="reference_image", seq=2, image="asset.jpg",
                 reference_scope=dict(kind=kind, purpose=purpose, basis="recorded_asset_group")),
        ]

    def asset_relation(self, attribute):
        return dict(relation="different", attribute=attribute, checked_attribute=attribute,
                    scope_evidence_ids=["asset"], impact="high", reason="The source and image differ.",
                    sides=[dict(id="brief", fact="The shot includes people in action."),
                           dict(id="asset", fact="The reference shows a static input asset.")])

    def test_low_impact_does_not_close_an_observed_instruction_violation(self):
        review = dict(verdict="false_positive", observation_status="observed", requirement_status="violated",
                      impact="low", impact_reason="The viewer can follow the action.", missing="",
                      reason="The camera is low, while eye level was requested.",
                      facts=[dict(id="before", fact="The camera is low.")])
        judge = Mock(return_value=review)
        result = recheck(judge, dict(dimension="V-B2"), self.frames)
        self.assertEqual("confirmed", result["verdict"])
        self.assertEqual("false_positive", result["reported_verdict"])
        self.assertEqual(1, judge.call_count)

    def test_missing_polarity_in_a_new_diagnostic_review_stays_unresolved(self):
        review = dict(verdict="false_positive", impact="low", impact_reason="minor", missing="",
                      reason="The deviation is real but small.", facts=[dict(id="before", fact="Low angle.")])
        result = recheck(Mock(return_value=review), dict(dimension="V-B2"), self.frames)
        self.assertEqual("insufficient", result["verdict"])

    def test_observed_but_satisfied_requirement_can_close_without_denying_the_observation(self):
        review = dict(verdict="confirmed", observation_status="observed", requirement_status="satisfied",
                      impact="low", impact_reason="A requested pause.", missing="", reason="The pause is intentional.",
                      facts=[dict(id="before", fact="The character holds still as requested.")])
        result = recheck(Mock(return_value=review), dict(dimension="V-D2"), self.frames)
        self.assertEqual(("false_positive", "observed"), (result["verdict"], result["observation_status"]))

    def test_target_material_description_does_not_authorize_a_material_change(self):
        judge = Mock(side_effect=[self.relation(), dict(authorization="target_requirement",
                     reason="The source describes the required leaf bed, without changing fabric into leaves.")])
        result = recheck(judge, dict(dimension="MV-C2"), [*self.frames, self.source], comparison=True)
        self.assertEqual("confirmed", result["verdict"])
        self.assertEqual("target_requirement", result["authorization"]["authorization"])

    def test_explicit_authorization_without_a_grounded_transition_cannot_close(self):
        authorization = dict(authorization="explicit", id="source", quote=self.source["text"],
                             reason="The later target description allows it.")
        judge = Mock(side_effect=[self.relation(), authorization, authorization])
        result = recheck(judge, dict(dimension="MV-C2"), [*self.frames, self.source], comparison=True)
        self.assertEqual("insufficient", result["verdict"])
        self.assertEqual("observed", result["observation_status"])

    def test_actual_source_transition_can_authorize_the_corresponding_change(self):
        text = "She replaces the white fabric bedding with green leaves."
        source = dict(self.source, text=text)
        transition = dict(property="bedding material", before_id="before", after_id="after",
                          before_state="white fabric", after_state="green leaves", event_quote=text)
        authorization = dict(authorization="explicit", id="source", quote=text, transition=transition,
                             reason="The original explicitly changes this bed's material.")
        audit = dict(decision="explicit_transition", property="bedding material", reason="The bedding is replaced.",
                     source_quotes=[dict(id="source", quote=text, role="change_event")])
        result = recheck(Mock(side_effect=[self.relation(), authorization, audit]), dict(dimension="MV-C2"),
                         [*self.frames, source], comparison=True)
        self.assertEqual("false_positive", result["verdict"])
        self.assertEqual("satisfied", result["requirement_status"])

    def test_well_formed_but_target_only_authorization_is_independently_rejected(self):
        transition = dict(property="bedding material", before_id="before", after_id="after",
                          before_state="white fabric", after_state="green leaves", event_quote=self.source["text"])
        authorization = dict(authorization="explicit", id="source", quote=self.source["text"],
                             transition=transition, reason="The action authorizes a material change.")
        audit = dict(decision="target_requirement", property="bedding material",
                     source_quotes=[dict(id="source", quote="the bed made of leaves", role="state_description")],
                     reason="The source names the intended bed material and never changes fabric into leaves.")
        judge = Mock(side_effect=[self.relation(), authorization, audit])
        result = recheck(judge, dict(dimension="MV-C2"), [*self.frames, self.source], comparison=True)
        self.assertEqual("confirmed", result["verdict"])
        self.assertEqual("explicit", result["authorization_proposal"]["authorization"])
        self.assertEqual("target_requirement", result["authorization"]["authorization"])
        challenge_prompt, challenge_paths = judge.call_args_list[-1].args
        self.assertEqual([], challenge_paths)
        self.assertNotIn("White fabric bedding", challenge_prompt)
        self.assertNotIn("The action authorizes", challenge_prompt)
        self.assertEqual(3, judge.call_count)

    def test_source_only_challenge_preserves_explicit_costume_and_location_changes(self):
        cases = [
            ("clothing colour", "She changes from her green dress into a red robe.", "green", "red"),
            ("location", "They leave the bedroom and enter the kitchen.", "bedroom", "kitchen"),
        ]
        for attribute, text, before, after in cases:
            with self.subTest(attribute=attribute):
                relation = self.relation(attribute)
                transition = dict(property=attribute, before_id="before", after_id="after", before_state=before,
                                  after_state=after, event_quote=text)
                authorization = dict(authorization="explicit", id="source", quote=text, transition=transition,
                                     reason="The original changes this property.")
                audit = dict(decision="explicit_transition", property=attribute, reason="An explicit source event.",
                             source_quotes=[dict(id="source", quote=text, role="change_event")])
                result = recheck(Mock(side_effect=[relation, authorization, audit]), dict(dimension="MV-C1"),
                                 [*self.frames, dict(self.source, text=text)], comparison=True)
                self.assertEqual("false_positive", result["verdict"])

    def test_unverifiable_independent_quote_cannot_cancel_the_difference(self):
        text = "She replaces the white fabric bedding with green leaves."
        transition = dict(property="bedding material", before_id="before", after_id="after",
                          before_state="white fabric", after_state="green leaves", event_quote=text)
        authorization = dict(authorization="explicit", id="source", quote=text, transition=transition,
                             reason="The source changes the material.")
        audit = dict(decision="explicit_transition", property="bedding material", reason="A proposed event.",
                     source_quotes=[dict(id="source", quote="Invented transition", role="change_event")])
        judge = Mock(side_effect=[self.relation(), authorization, audit])
        result = recheck(judge, dict(dimension="MV-C2"), [*self.frames, dict(self.source, text=text)], comparison=True)
        self.assertEqual("insufficient", result["verdict"])
        self.assertEqual(3, judge.call_count)

    def test_unrelated_transition_property_cannot_close_the_observed_change(self):
        text = "They leave the bedroom and enter the kitchen."
        transition = dict(property="location", before_id="before", after_id="after",
                          before_state="bedroom", after_state="kitchen", event_quote=text)
        authorization = dict(authorization="explicit", id="source", quote=text, transition=transition,
                             reason="The location changes.")
        result = recheck(Mock(side_effect=[self.relation(), authorization, authorization]),
                         dict(dimension="MV-C2"), [*self.frames, dict(self.source, text=text)], comparison=True)
        self.assertEqual("insufficient", result["verdict"])

    def test_environment_plate_does_not_need_final_shot_characters(self):
        rows = self.asset_rows("environment", "Fix the empty bedroom layout and lighting.")
        result = recheck(Mock(return_value=self.asset_relation("character_presence")),
                         dict(dimension="used_asset_alignment"), rows)
        self.assertEqual(("false_positive", "outside_purpose"), (result["verdict"], result["scope_relation"]))
        self.assertEqual(("observed", "satisfied"),
                         (result["observation_status"], result["requirement_status"]))

    def test_identity_sheet_does_not_need_a_shot_specific_pose(self):
        rows = self.asset_rows("character_identity", "Keep the rabbit's fur and face consistent.")
        result = recheck(Mock(return_value=self.asset_relation("pose")),
                         dict(dimension="selected_asset_alignment"), rows)
        self.assertEqual("false_positive", result["verdict"])

    def test_text_ids_in_asset_scope_are_retried_as_structure_errors(self):
        rows = self.asset_rows("character_identity", "Keep the rabbit's fur and face consistent.")
        malformed = dict(self.asset_relation("pose"), scope_evidence_ids=["asset", "brief"])
        judge = Mock(side_effect=[malformed, self.asset_relation("pose")])
        result = recheck(judge, dict(dimension="used_asset_alignment"), rows)
        self.assertEqual("false_positive", result["verdict"])
        self.assertEqual("outside_purpose", result["scope_relation"])
        self.assertEqual(2, judge.call_count)
        self.assertIn("only image-asset IDs", judge.call_args.args[0])

    def test_explicit_extra_pose_requirement_is_still_checked(self):
        purpose = "The character reference must include a handstand view."
        rows = self.asset_rows("character_identity", purpose)
        relation = dict(self.asset_relation("pose"), scope_requirement_quote="include a handstand view")
        result = recheck(Mock(return_value=relation), dict(dimension="selected_asset_alignment"), rows)
        self.assertEqual("confirmed", result["verdict"])

    def test_unknown_asset_purpose_stays_unresolved(self):
        rows = self.asset_rows("unknown", "")
        result = recheck(Mock(return_value=self.asset_relation("material")),
                         dict(dimension="used_asset_alignment"), rows)
        self.assertEqual(("insufficient", "unknown"), (result["verdict"], result["scope_relation"]))

    def test_unknown_purpose_cannot_become_a_closed_issue_during_decision(self):
        rows = self.asset_rows("unknown", "")
        relation = dict(self.asset_relation("material"), relation="same")
        result = recheck(Mock(return_value=relation), dict(dimension="used_asset_alignment"), rows)
        decision = decide(Mock(), dict(dimension="used_asset_alignment"), result, rows, retry_eligible=False)
        self.assertEqual("insufficient", decision["review"]["verdict"])
        self.assertEqual("collect_evidence", decision["strategy"]["action"])

    def test_true_material_mismatch_is_within_environment_responsibility(self):
        rows = self.asset_rows("environment", "Fix the bedroom's low leaf-covered bed.")
        result = recheck(Mock(return_value=self.asset_relation("material")),
                         dict(dimension="used_asset_alignment"), rows)
        self.assertEqual(("confirmed", "within_purpose"), (result["verdict"], result["scope_relation"]))

    def test_decision_cannot_reclose_a_structurally_confirmed_low_impact_review(self):
        review = dict(verdict="false_positive", observation_status="observed", requirement_status="violated",
                      impact="low", facts=[], reason="The instruction is visibly violated.")
        judge = Mock(return_value=dict(status="unresolved", facts=[], edits=[], alternative="No upstream cause.",
                                      retry_reason=""))
        result = decide(judge, {}, review, [], retry_eligible=False)
        self.assertEqual("confirmed", result["review"]["verdict"])
        self.assertEqual("collect_evidence", result["strategy"]["action"])

    def test_intent_retains_reference_scope_and_original_authority(self):
        rows = [dict(self.source, seq=1), dict(id="binding", role="planned_binding", seq=2,
                    text={"purpose": "Keep the actor off screen."},
                    reference_scope={"kind": "environment", "purpose": "Empty room plate"})]
        result = intent_rows(rows)
        self.assertEqual(["original", "derived_binding"], [r["authority"] for r in result])
        self.assertEqual("environment", result[1]["reference_scope"]["kind"])


if __name__ == "__main__":
    unittest.main()
