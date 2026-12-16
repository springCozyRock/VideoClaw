from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from unittest import TestCase

from longvideoharness import Harness, Hooks, StageBlocked
from longvideoharness.repair.planning.video_candidates import reserve_round


class StageGateTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.h = Harness(tmp.name)

    def test_review_is_advisory_and_block_uses_upstream_version(self):
        first = self.h.record("material", "frame", {"media": "wrong.png"})
        second = self.h.record("material", "frame", {"media": "replacement.png"})
        output = self.h.record("clip_version", "v", {}, inputs=[first])
        review = lambda e: [dict(status="review", reason="partly occluded")]
        result = self.h.after_artifact(output, checks=[review], require_pass=True)
        self.assertEqual("review", result["status"])
        def checker(event):
            return [dict(status="block", source=event["inputs"][0], reason="wrong character")]
        host = Harness(self.root, hooks=Hooks(checks=(checker,)))
        with self.assertRaises(StageBlocked) as caught:
            host.after_artifact(output, require_pass=True)
        plan, = caught.exception.decision["repairs"]
        self.assertEqual(("replace_material", first), (plan["action"], plan["target"]))
        self.assertNotIn(second, [e["seq"] for e in host.lineage(plan["seq"])])

    def test_foreign_evidence_cannot_redirect_a_repair(self):
        sibling = self.h.record("material", "sibling", {})
        output = self.h.record("clip_version", "v", {})
        check = lambda e: [dict(status="block", source=sibling, reason="bad frame")]
        with self.assertRaisesRegex(ValueError, "outside"):
            self.h.after_artifact(output, checks=[check])

    def test_scope_stays_on_selected_branch(self):
        original = self.h.record("script", "s", {})
        board = self.h.record("storyboard_reviewed", "s", {}, inputs=[original])
        rejected = self.h.record("clip_version", "a", {}, inputs=[board])
        selected = self.h.record("clip_version", "b", {}, inputs=[board])
        cut = self.h.record("episode_video", "1", {}, inputs=[selected])
        self.assertEqual([selected, cut], self.h.affected(board, within=cut))
        self.assertNotIn(rejected, [e["seq"] for e in self.h.lineage(cut)])

    def test_segment_limit_survives_new_keys_restart_and_concurrency(self):
        def reserve(n):
            return reserve_round(self.h, str(n), f"{n}-B", "video", "test", [], segment="s1")
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(reserve, range(7)))
        # Only one outstanding request per target, even with spare capacity.
        self.assertEqual(1, sum(fresh for _, fresh in results))
        from longvideoharness.repair.planning.video_candidates.round_reservation import settle_round
        command = next(seq for seq, fresh in results if fresh)
        self.h = Harness(self.root)
        self.assertEqual((None, False), reserve(8))
        settle_round(self.h, command, "B")
        third, fresh = reserve(9)
        self.assertTrue(fresh)
        settle_round(self.h, third, "C")
        self.assertEqual((None, False), reserve(10))
        with self.assertRaises(ValueError):
            reserve_round(self.h, "x", "x-B", "video", "test", [])
        n = next(i for i, (_, fresh) in enumerate(results) if fresh)
        self.assertEqual((results[n][0], False), reserve(n))
        self.assertTrue(reserve_round(self.h, "s2", "s2-B", "video", "test", [], segment="s2")[1])
