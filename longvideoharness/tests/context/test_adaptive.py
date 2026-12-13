import tempfile
import unittest
from pathlib import Path

from longvideoharness import Harness
from longvideoharness.adaptive import candidate_version, decide, prepare_scene
from longvideoharness.learning import attribute, observe_cut, validate_pair


class AdaptiveLoop(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.h = Harness(folder.name)
        self.key = "bedroom/set"
        self.note = self.anticipate("bed made of leaves")
        self.board = self.h.record("storyboard_saved","s",{})
        self.refs = []
        for name in ("cloth","leaf"):
            (self.root/name).write_text(name)
            self.refs.append(candidate_version(self.h,self.root,"set",name))

    def anticipate(self,quote):
        return prepare_scene(self.h,"bedroom","set",{"u":quote},lambda _:dict(unit="u",quote=quote),"llm")

    def decide(self,refs):
        def inspect(path,quote):
            return dict(status="match" if Path(path).name=="leaf" else "conflict",observation=quote)
        return decide(self.h,dict(scene_id="bedroom",segment_id="s"),self.board,
                      [dict(id="slot",look="set",candidates=refs)],{"set":self.note},inspect,"vlm")

    def test_conflict_blocks_and_selection_changes(self):
        before = self.decide(self.refs[:1])
        self.assertFalse(before["ready"])
        result = self.decide(self.refs)
        self.assertEqual(result["choices"][0]["path"],"leaf")
        self.assertEqual(result,self.decide(self.refs))
        view = self.h.get(self.h.get(result["seq"])["inputs"][0])
        self.assertIn(self.note,view["inputs"])
        self.assertIn(self.refs[0],view["inputs"])

    def test_verified_experience_and_revision(self):
        before = self.decide(self.refs[:1])
        requests = [self.h.record("submitted_request",s,dict(params=dict(reference_image_paths=["cloth"]))) for s in "12"]
        def record_clip(arm,seg,path):
            return self.h.record("trial_clip",arm+seg,dict(prompt=seg,
                params=dict(seed=7,duration=4,reference_image_paths=[path])),inputs=[requests[int(seg)-1]])
        control = [record_clip("a",s,"cloth") for s in "12"]
        treatment = [record_clip("b",s,"leaf") for s in "12"]
        def judge(clips,left,right):
            return observe_cut(self.h,"boundary",clips,[dict(clip=c,time=0) for c in clips],self.note,
                lambda *_:dict(left=left,right=right,layout="consistent",observation="frame evidence"),"judge")
        base = judge(control,"conflict","match")
        test = judge(treatment,"match","match")
        hypothesis = attribute(self.h,"case",base,requests,before["seq"],"set",self.note)
        def validate(review,clips=treatment):
            return validate_pair(self.h,"case",hypothesis,control,clips,base,review,"cloth","leaf",
                        scene="bedroom",look="set",note=self.note,candidate=self.refs[1])
        with self.assertRaises(ValueError):
            validate(test,list(reversed(treatment)))
        self.assertEqual(self.h.get(validate(test))["data"]["outcome"],"supported")
        while self.h.dream()["processed"]: pass
        self.assertEqual(len(self.decide(self.refs)["text"]),2)
        validate(judge(treatment,"unclear","match"))
        while self.h.dream()["processed"]: pass
        self.assertEqual(len(self.decide(self.refs)["text"]),1)
        original = self.decide(self.refs)
        check = next(seq for seq in self.h.get(original["seq"])["inputs"]
                     if self.h.get(seq)["kind"] == "reference_check" and self.h.get(seq)["inputs"]==[self.refs[1],self.note])
        validation = validate_pair(self.h,"case",hypothesis,control,treatment,base,judge(treatment,"unclear","match"),
                   "cloth","leaf",scene="bedroom",look="set",note=self.note,candidate=self.refs[1],reference_check=check)
        while self.h.dream()["processed"]: pass
        reused = self.decide(self.refs)
        self.assertEqual(len(reused["text"]),2)
        self.assertIn("Image 1",reused["text"][1])
        self.assertEqual(self.h.get(validation)["data"]["outcome"],"inconclusive")
        self.note = self.anticipate("new furnishing")
        self.assertEqual(len(self.decide(self.refs)["text"]),1)
