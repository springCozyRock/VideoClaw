from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from longvideoharness import Harness, StageBlocked
from longvideoharness.repair.attribution.evidence import group_findings, classify, route
from longvideoharness.repair.planning.attempt_budget import AdmissionDenied, close, reserve, snapshot
from longvideoharness.repair.planning.video_candidates.round_reservation import reserve_round, settle_round
from longvideoharness.repair.planning.upstream import prepare_inputs, check_storyboard
from longvideoharness.repair.verification.acceptance import accept


class AdmissionTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Harness(tmp.name)
        self.root = Path(tmp.name)

    def draw(self, key, **kwargs):
        return reserve(self.store, "video", "s", key, origin="production", limit=3, **kwargs)

    def test_primary_candidate_manual_share_limit_and_one_receipt(self):
        first, fresh = self.draw("A")
        self.assertTrue(fresh)
        self.store = Harness(self.root)
        self.assertEqual((first, False), self.draw("A"))
        self.assertEqual(
            (None, False), reserve_round(self.store, "plan", "plan-B", "b", "p", [], segment="s")
        )
        close(self.store, first, path="a")
        second, fresh = reserve_round(self.store, "plan", "plan-B", "b", "p", [], segment="s")
        self.assertTrue(fresh)
        settle_round(self.store, second, "b")

        def manual(i):
            try:
                return self.draw(f"manual-{i}", manual=True)[1]
            except AdmissionDenied:
                return False

        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(1, sum(pool.map(manual, range(8))))
        active = snapshot(self.store, "video", "s")
        self.assertEqual(3, active.used)
        close(self.store, active.pending[0], state="failed")
        with self.assertRaises(AdmissionDenied):
            self.draw("fourth")
        self.assertEqual(
            (None, False), reserve_round(self.store, "trial", "trial-B", "d", "p", [], segment="s")
        )

    def test_open_candidate_cannot_freeze_assembly_or_block_resume_when_paused(self):
        from unittest.mock import patch
        from longvideoharness.repair.planning.video_candidates import assembly_choice

        version = self.store.record("clip_version", "a", {})
        clip = dict(selected="a", records={"a": {}}, best3_video=dict(key="r", baseline="a"))

        def reserve_b():
            return reserve_round(self.store, "r", "r-B", "b", "p", [version], segment="s")

        command, fresh = reserve_b()
        self.assertTrue(fresh)
        with self.assertRaisesRegex(AdmissionDenied, "reconciliation"):
            assembly_choice(self.store, clip)
        self.assertIsNone(self.store.latest("best3_assembly", "r"))
        with patch.dict("os.environ", LONGVIDEOHARNESS_REPAIR_PAUSE="1"):
            self.assertEqual((command, False), reserve_b())
            settle_round(self.store, command, "b")
            self.assertEqual(("a", {}), assembly_choice(self.store, clip))
            self.assertEqual(
                (None, False), reserve_round(self.store, "n", "n-B", "next", "p", [], segment="other")
            )

    def test_unissued_refund_and_idempotent_settlement(self):
        n, _ = self.draw("p")
        close(self.store, n, state="not_submitted")
        self.assertEqual(0, snapshot(self.store, "video", "s").used)
        m, fresh = self.draw("p")
        self.assertTrue(fresh)
        self.assertNotEqual(n, m)
        self.assertEqual(close(self.store, m, path="a"), close(self.store, m, path="a"))
        with self.assertRaises(ValueError):
            close(self.store, m, state="not_submitted")

    def test_old_reservations_and_film_rollback(self):
        self.store.record("best3_video_render", "old", dict(segment="s"))
        self.assertEqual(
            (None, False),
            reserve_round(self.store, "trial", "trial-B", "b", "p", [], segment="s", film="ep", limit=0),
        )
        self.assertEqual(2, snapshot(self.store, "video", "s").used)
        slot, _ = self.draw("last")
        close(self.store, slot, path="last")
        self.assertEqual(3, snapshot(self.store, "video", "s").used)

    def test_stale_selection_and_conflicting_plan_disallowed(self):
        original = self.store.record("clip_version", "a", {})
        replacement = self.store.record("clip_version", "b", {})
        self.store.record("clip_selection", "s", {}, inputs=[replacement])
        self.assertEqual(
            (None, False), reserve_round(self.store, "p", "p-B", "b", "p", [original], segment="s")
        )
        self.assertEqual(0, snapshot(self.store, "video", "s").used)

    def test_verification_requires_target_and_no_regression(self):
        criteria = [{"id": "actor"}, {"id": "gesture"}]
        ranking = dict(
            best="B",
            resolved=True,
            comparison_status="verified",
            presentation_order=[1, 0],
            versions={
                "B": {"R1": {"verdict": "conflict"}},
                "A": {"R1": {"verdict": "conflict"}, "R2": {"verdict": "match"}},
            },
            comparisons={"B>A": {"regression": "none"}},
        )
        verdict = lambda: accept(ranking, criteria, criteria[0])["best"]
        self.assertEqual("A", verdict())
        ranking["versions"]["A"]["R1"]["verdict"] = "match"
        self.assertEqual("B", verdict())
        ranking["comparisons"]["B>A"]["regression"] = "major"
        self.assertEqual("A", verdict())

    def test_rebind_and_recompile_before_payment(self):
        prompt, params = prepare_inputs(
            self.store,
            "s",
            [dict(selected=p) for p in ("a", "b")],
            "shot",
            dict(reference_image_paths=["b", "a"]),
            ["red coat"],
        )
        self.assertIn("red coat", prompt)
        self.assertEqual(["a", "b"], params["reference_image_paths"])
        with self.assertRaises(ValueError):
            prepare_inputs(self.store, "s", [dict(selected="a")], "", dict(image_path="b"), [])
        self.assertFalse(snapshot(self.store, "video", "s").used)

    def test_same_slot_with_changed_bytes_or_blocking_review(self):
        path = str(self.root / "frame.png")
        Path(path).write_bytes(b"unreviewed")
        for record in (dict(sha256="previous"), dict(review={"blocking": True})):
            with self.assertRaisesRegex(ValueError, "failed review"):
                prepare_inputs(
                    self.store,
                    "s",
                    [dict(selected=path, records={path: record})],
                    "shot",
                    dict(image_path=path),
                    [],
                )
        self.assertFalse(snapshot(self.store, "video", "s").used)

    def test_edited_reference_rechecks_existing_image_after_judge_failure(self):
        from unittest.mock import patch
        from longvideoharness.repair.planning import video_candidates as api
        from longvideoharness.repair.planning.video_candidates import repair_strategy_prepare as prepare

        origin, result = str(self.root / "origin"), str(self.root / "result")
        Path(origin).write_bytes(b"original")
        Path(result).write_bytes(b"revised")
        native = dict(params=dict(reference_image_paths=[origin]), materials=[dict(selected=origin, id="a")])
        command = self.store.record("plan", "s", {})
        edit = dict(target=dict(field="reference_image_paths[0]"), change="color", fixed="identity")

        def apply():
            return api.revised_reference(
                self.store, command, native, edit, dict(image_it2i_model="test"), str(self.root / "out.mp4")
            )

        with (
            patch.object(prepare, "production_host") as host,
            patch.object(
                api,
                "judge",
                side_effect=[TimeoutError(), dict(improved=True, preserved=True, reason="verified")],
            ) as judge,
        ):
            host.return_value.generate_image.return_value = [result]
            with self.assertRaises(TimeoutError):
                apply()
            for _ in range(2):
                self.assertEqual([result], apply()["reference_image_paths"])
            host.return_value.generate_image.assert_called_once()
            self.assertEqual(2, judge.call_count)
        self.assertEqual(2, snapshot(self.store, "image", "a").used)

    def test_group_only_overlapping_observations(self):
        def problem(t):
            return dict(
                subject="A",
                expected="jump",
                observed="still",
                artifact_version_id="v",
                localization=[dict(segment_id="s", episode_start_s=t, episode_end_s=t + 2)],
            )

        groups = group_findings([problem(0), problem(1), problem(2), dict(problem(1), subject="B")])
        self.assertEqual([2, 1, 1], list(map(len, groups)))
        self.assertEqual("ASSEMBLY_ERROR", classify(dict(transition_id="a/b")))

    def test_storyboard_gate_requires_local_recheck(self):
        s = dict(
            segment_id="s",
            visual_plan=dict(sources=[dict(look_id="a", character_id="A")]),
            shots=[dict(unit_id="u", visible_cast=[], performance_beats=[dict(actor_look_id="a")])],
        )
        with self.assertRaises(StageBlocked):
            check_storyboard(self.store, [s], True, phase="after")
        s["shots"][0]["visible_cast"] = [dict(entity_id="A")]
        check_storyboard(self.store, [s], True, phase="after")
        self.assertTrue(self.store.latest("repair_decision", "s"))

    def test_director_requirement_cannot_use_a_sibling(self):
        version = self.store.record("clip_version", "a", {})
        sibling = self.store.record("clip_version", "b", {})
        target = dict(id="t", requirement="keep green")
        review = self.store.record("cue_output_review", "s", {}, inputs=[version])
        strategy = dict(
            action="repair",
            change="green",
            fixed="identity",
            prediction="green shirt",
            edits=[dict(target=dict(field="prompt", seq=sibling))],
        )
        decision = dict(
            strategy=strategy, review=dict(verdict="confirmed", impact="high"), hypothesis="missing"
        )
        plan = self.store.record(
            "best3_strategy", "s", dict(target=target, decision=decision), inputs=[review]
        )
        result = route(self.store, "s", version, review, target, plan, strategy, mode="on")
        self.assertEqual(0, result["videos"])
        self.assertEqual("collect_evidence", result["action"])
        strategy["edits"][0]["target"]["seq"] = version
        decision["review"]["artifact_version_id"] = str(sibling)
        plan = self.store.record(
            "best3_strategy", "s", dict(target=target, decision=decision), inputs=[review]
        )
        result = route(self.store, "s", version, review, target, plan, strategy, mode="on")
        self.assertEqual("unbound_review", result["reason"])
        self.assertEqual(0, result["videos"])
