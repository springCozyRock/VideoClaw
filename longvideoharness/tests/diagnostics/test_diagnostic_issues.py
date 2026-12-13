from tempfile import TemporaryDirectory
import unittest

from longvideoharness import Harness
from longvideoharness.diagnostics.diagnosis.issues import partition, outcome, build
from longvideoharness.diagnostics.verification.history import Events, submissions


class DiagnosticIssueTests(unittest.TestCase):
    def test_shared_neighbor_does_not_merge_independent_defects(self):
        comparison=dict(data=dict(duplicates=[[1,2],[2,3]],links=[]))
        self.assertEqual(partition([1,2,3],[comparison])[0],[[1,2],[3]])
        self.assertEqual(partition([1,2,3],[comparison],{1:{"T"},3:{"T"}})[0],[[1,3],[2]])

    def test_block_is_not_overwritten_by_earlier_video_result(self):
        passed=dict(submissions=[dict(receipts=[9])],output_reviews=[dict(verdict=dict(status="match"))])
        stopped=dict(submissions=[],blocked=[dict(decision=15)],output_reviews=[])
        self.assertEqual(outcome(dict(history=[passed,stopped])),"blocked_before_submission")
        self.assertEqual(outcome(dict(history=[dict(passed,boundary_reviews=[dict(verdict=dict(status="conflict"))])])),"boundary_conflict")

    def test_acceptance_requires_parentage(self):
        with TemporaryDirectory() as root:
            h=Harness(root)
            a=h.record("injected_context","a",{})
            b=h.record("injected_context","b",{})
            first=h.record("video_attempt","a/1",dict(prompt="p"),inputs=[a])
            second=h.record("video_attempt","a/2",dict(prompt="p"),inputs=[b])
            h.record("video_accepted","a/2",{},inputs=[second])
            records=submissions(Events(h),h.get(a),"a",lambda _:True)
            self.assertEqual([(v["attempt"],v["status"]) for v in records],[(first,"attempt_only")])

    def test_external_episode_preserves_evidence_and_version(self):
        with TemporaryDirectory() as root:
            h=Harness(root)
            def add_version(digest):
                ep=h.record("external_episode","1",dict(sha256=digest))
                h.record("diagnostic_finding","f"+digest,dict(dimension="V-C1",finding=dict(subject="actor",tag="garment colour change",
                    observation="clothing changes",evidence=[]),evidence=[dict(seq=ep,segment="s",role="output_frame",
                        seconds=0,id="f1",sha256=digest)]))
                return ep
            add_version("first")
            end=add_version("second")
            def offline(*args): raise AssertionError("Unexpected model call")
            report=build(h,h,offline)
            issue=report[0]["issues"][0]
            self.assertEqual(report[0]["findings"],1)
            self.assertEqual(issue["representative_frames"][0]["seq"],end)
            self.assertEqual(issue["timeline"][0]["issue_id"],issue["id"])
            self.assertEqual(build(h,h,offline),report)
