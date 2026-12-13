import unittest
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from longvideoharness import Harness
from longvideoharness.diagnostics.detection.scanner import job, run_job, check
from longvideoharness.diagnostics.detection.registry import register_findings
from longvideoharness.diagnostics.detection.problems import instances


class ProblemInstances(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Harness(folder.name)
        seq = self.store.record("storyboard", "a", {})
        self.row = dict(id="board", role="storyboard", seq=seq, segment="seg1", scene="s",
                        text=[dict(unit_id="shot1", content="Open door.")])
        self.finding = dict(subject="actor", expected="Show the arrival before opening the door",
                            observation="The door opens before the arrival", severity="moderate",
                            attribution_tags=["order reversed within a shot"],
                            evidence=[dict(id="board", observed="Door opens first", unit_id="shot1", quote="Open door.")])
        self.result = dict(dimension="S-C1", status="detected", findings=[self.finding], reason="order")

    def test_snapshot_reexport_and_downstream_link(self):
        task = job("S1", "seg1", [self.row])
        task["cards"] = {"S-C1": "review order"}
        reply = deepcopy(self.result)
        reply["dimension"] = "Narrative Flow"
        reply["findings"][0]["evidence"] = [dict(id="Shot 1", observed="Door opens first", quote="Open door.")]
        model = Mock(return_value=dict(results=[reply]))
        event = run_job(self.store, task, model)
        self.assertIn("Shot 1 Open door.", model.call_args.args[0])
        self.assertNotIn("shot1", model.call_args.args[0])
        [problem] = event["data"]["problem_instances"]
        self.assertEqual(("storyboard","shot1","Open door."), (problem["artifact_type"],
                         problem["localization"][0]["shot_id"],problem["localization"][0]["text_span"]["quote"]))
        self.assertEqual(problem["evidence"][0]["location_id"],problem["localization"][0]["location_id"])
        [fid] = register_findings(self.store, event)
        self.assertEqual(problem,self.store.get(fid)["data"]["problem_instance"])
        self.assertEqual([fid],register_findings(self.store,run_job(self.store,task,model)))
        model.assert_called_once()
        newer = dict(self.row, seq=self.store.record("storyboard","a",{"revision":2}))
        next_version = instances(str(self.store.path.resolve()),task,[newer],[self.result])[0]
        self.assertNotEqual(problem["artifact_version_id"],next_version["artifact_version_id"])
        self.assertNotEqual(problem["problem_id"],next_version["problem_id"])

    def test_invalid_severity_tags_bboxes_and_quotes(self):
        for fields in [dict(severity="urgent"), dict(attribution_tags=["wrong speaker"]),
                       dict(expected=""), dict(evidence=[dict(id="board",observed="x",quote="no match")]),
                       dict(evidence=[dict(id="board",observed="x",region=[0,0,1,1])])]:
            result = dict(self.result,findings=[dict(self.finding,**fields)])
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                check({"results":[result]},["S-C1"],[self.row])

    def test_custom_checks_and_negative_results(self):
        f = dict(self.finding,attribution_tags=["binding conflict"])
        result = dict(self.result,dimension="storyboard_constraint_conflict",findings=[f])
        task = job("SBound","seg1",[self.row])
        [p] = instances("session",task,[self.row],[result])
        self.assertEqual((None,[],"storyboard_constraint_conflict"),
                         (p["dimension_id"],p["attribution_tags"],p["check_id"]))
        for status in ("not_detected","not_applicable","uncertain"):
            self.assertEqual([],instances("session",task,[self.row],[dict(result,status=status,findings=[])]))

    def test_cross_shot_times_and_bbox_follow_each_citation(self):
        media = [dict(id=s,role="output_video",seq=8,segment=s,clip=i,episode=1,
                      seconds=10+i,segment_offset=0,local_start=i,local_end=i+1,
                      transition_id="a->b",window=dict(mode="video",start=10,source="film.mp4"))
                 for i,s in enumerate(("a","b"))]
        f = dict(self.finding,attribution_tags=["garment colour change"],evidence=[
            dict(id=r["id"],observed="blue" if i==0 else "brown",region=[0.1,0.1,0.5,0.6],
                 start_s=i,end_s=i+0.5) for i,r in enumerate(media)])
        result=dict(self.result,dimension="MV-C1",findings=[f])
        checked=check({"results":[result]},["MV-C1"],media,cross_segment=True)
        [p]=instances("session",job("MV1","join",media),media,checked)
        self.assertEqual([10,11],[loc["episode_start_s"] for loc in p["localization"]])
        self.assertEqual(["a","b"],[loc["segment_id"] for loc in p["localization"]])
        self.assertTrue(all(loc["bbox"]==[0.1,0.1,0.5,0.6] for loc in p["localization"]))
        invalid=deepcopy(result)
        invalid["findings"][0]["evidence"][0]["region"]=[1,0,0,1]
        with self.assertRaises(ValueError):
            check({"results":[invalid]},["MV-C1"],media)
