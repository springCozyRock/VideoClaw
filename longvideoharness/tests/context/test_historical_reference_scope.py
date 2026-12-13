import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from longvideoharness import Harness
from longvideoharness.diagnostics.diagnosis.investigation import inspect_finding


class HistoricalReferenceScopeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store = Harness(Path(self.folder.name) / "session")
        self.image = Path(self.folder.name) / "reference.jpg"
        self.image.write_bytes(b"original reference")

    def historical(self, *, dimension="used_asset_alignment", destination="images", change=None, recorded_scope=None):
        asset = self.store.record("asset", "room-look", dict(group="settings", media=str(self.image)))
        board = self.store.record("storyboard_saved", "segment", dict(shots=[]))
        request = self.store.record("video_attempt", "segment", dict(prompt="Both characters embrace."))
        source = self.store.record("source", "segment/U1", dict(text="Both characters embrace."))
        old = dict(id="reference", seq=asset, role="reference_image", image=str(self.image),
                   sha256="original-hash", segment="segment", brief="Fix the empty room layout.")
        if destination=="selected_assets":
            old["role"] = "selected_asset"
            old.pop("segment")
        if destination=="board_checks":
            old.update(role="bound_design", text="The room has a window.")
        if recorded_scope is not None:
            old["reference_scope"] = recorded_scope
        source_row = dict(id="source", seq=source, role="source", text="Both characters embrace.", segment="segment")
        board_row = dict(id="board", seq=board, role="storyboard", text=[], segment="segment")
        request_row = dict(id="request", seq=request, role="submitted_prompt", text="Render both characters.", segment="segment")
        scan = self.store.record("diagnostic_scan", "old-scan", dict(items=[old, source_row, board_row]),
                                 inputs=[asset, source, board])
        finding = self.store.record("diagnostic_finding", "old-finding", dict(dimension=dimension,
            finding=dict(tag="binding conflict", subject="bedroom reference", observation="The environment plate contains no characters.",
                         evidence=[dict(id=old["id"], observed="Empty room")]), evidence=[old], group="REF_USE"), inputs=[scan])
        scope = dict(kind="environment", purpose="Fix the empty room layout.", basis="recorded_asset_group")
        current = dict(old, reference_scope=scope)
        if change:
            current.update(change)
        segment = dict(id="segment", source=[source_row], board=board_row, request=request_row,
                       images=[], origins={})
        if destination=="images":
            segment["images"] = [current]
        else:
            segment[destination] = [dict(items=[current])]
        return finding, scan, old, [[segment]]

    def inspect(self, finding, episodes):
        captured = {}
        review = dict(verdict="insufficient", facts=[], reason="Test review", missing="Context", impact="unknown")

        def recheck(judge, question, rows, comparison=False):
            captured["review_rows"] = copy.deepcopy(rows)
            return review

        def decide(judge, question, checked, rows, *, retry_eligible):
            captured["decision_rows"] = copy.deepcopy(rows)
            return dict(review=checked, status="unresolved", strategy=dict(action="collect_evidence"))

        with patch("longvideoharness.diagnostics.diagnosis.review.recheck", side_effect=recheck) as reviewer, \
             patch("longvideoharness.diagnostics.diagnosis.review.decide", side_effect=decide):
            event = inspect_finding(self.store, finding, episodes, Mock(side_effect=AssertionError("No provider calls")))
        captured["calls"] = reviewer.call_count
        captured["event"] = event
        return captured

    def target(self, captured, field):
        return next(row for row in captured[field] if row["id"]=="reference")

    def test_trace_restores_exact_reference_metadata_without_rewriting_evidence(self):
        finding, scan, old, episodes = self.historical()
        frozen_scan = self.store.get(scan)
        frozen_finding = self.store.get(finding)
        frozen_episodes = copy.deepcopy(episodes)
        captured = self.inspect(finding, episodes)
        for field in ("review_rows", "decision_rows"):
            row = self.target(captured, field)
            self.assertEqual("environment", row["reference_scope"]["kind"])
            self.assertEqual(old, {key: value for key, value in row.items() if key!="reference_scope"})
        self.assertEqual(frozen_scan, self.store.get(scan))
        self.assertEqual(frozen_finding, self.store.get(finding))
        self.assertEqual(frozen_episodes, episodes)
        cached = self.inspect(finding, episodes)
        self.assertEqual(0, cached["calls"])
        self.assertEqual(captured["event"]["seq"], cached["event"]["seq"])

    def test_selected_asset_and_storyboard_trace_use_reconstructed_scope(self):
        for dimension, destination in (("selected_asset_alignment", "selected_assets"),
                                       ("storyboard_constraint_conflict", "board_checks")):
            with self.subTest(dimension=dimension):
                finding, _, _, episodes = self.historical(dimension=dimension, destination=destination)
                captured = self.inspect(finding, episodes)
                for field in ("review_rows", "decision_rows"):
                    self.assertEqual("environment", self.target(captured, field)["reference_scope"]["kind"])

    def test_different_version_sequence_cannot_supply_scope_to_old_trace(self):
        finding, _, old, episodes = self.historical()
        newer = self.store.record("asset", "room-look", dict(group="settings", media="new.jpg"))
        episodes[0][0]["images"][0]["seq"] = newer
        captured = self.inspect(finding, episodes)
        for field in ("review_rows", "decision_rows"):
            row = self.target(captured, field)
            self.assertEqual(old, row)

    def test_different_image_hash_cannot_supply_scope_to_old_trace(self):
        finding, _, old, episodes = self.historical(change=dict(sha256="different-image-hash"))
        captured = self.inspect(finding, episodes)
        for field in ("review_rows", "decision_rows"):
            self.assertEqual(old, self.target(captured, field))

    def test_different_bound_design_text_cannot_supply_scope(self):
        finding, _, old, episodes = self.historical(dimension="storyboard_constraint_conflict",
            destination="board_checks", change=dict(text="The room has a closed wall."))
        captured = self.inspect(finding, episodes)
        for field in ("review_rows", "decision_rows"):
            self.assertEqual(old, self.target(captured, field))

    def test_unmatched_reference_id_cannot_supply_scope(self):
        finding, _, old, episodes = self.historical(change=dict(id="unrelated-reference"))
        captured = self.inspect(finding, episodes)
        for field in ("review_rows", "decision_rows"):
            self.assertEqual(old, self.target(captured, field))

    def test_trace_without_reconstructed_metadata_keeps_historical_evidence(self):
        finding, _, old, _ = self.historical()
        captured = self.inspect(finding, [])
        for field in ("review_rows", "decision_rows"):
            self.assertEqual(old, self.target(captured, field))

    def test_explicit_historical_scope_is_not_replaced_by_reconstruction(self):
        recorded = dict(kind="action_pose", purpose="Require the embrace pose.", basis="explicit_reference_scope")
        finding, _, _, episodes = self.historical(recorded_scope=recorded)
        captured = self.inspect(finding, episodes)
        for field in ("review_rows", "decision_rows"):
            self.assertEqual(recorded, self.target(captured, field)["reference_scope"])

    def test_unknown_historical_scope_can_be_enriched_for_the_same_version(self):
        unknown = dict(kind="unknown", purpose="Unclassified reference", basis="unrecorded")
        finding, scan, _, episodes = self.historical(recorded_scope=unknown)
        frozen = self.store.get(scan)
        captured = self.inspect(finding, episodes)
        for field in ("review_rows", "decision_rows"):
            self.assertEqual("environment", self.target(captured, field)["reference_scope"]["kind"])
        self.assertEqual(frozen, self.store.get(scan))


if __name__=="__main__":
    unittest.main()
