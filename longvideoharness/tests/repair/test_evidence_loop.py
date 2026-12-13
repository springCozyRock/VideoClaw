import unittest
from unittest.mock import Mock
from longvideoharness.diagnostics.detection.alignment import bind_script, unit_ranges, frame_context, relevant_frames
from longvideoharness.diagnostics.diagnosis.review import recheck, decide
from longvideoharness.diagnostics.detection.scanner import jobs, missing_speech
from longvideoharness.diagnostics.detection.negative_audit import sample


def fixture():
    track=dict(seq=1,sha256="v",path="film.mp4",cache="/tmp",has_audio=False,duration=8)
    a=dict(id="a",scene="room",entities=["actor"],episode=1,start=0,end=8,clip=1,timeline=track,
        source=[dict(id="s",unit="x",role="source",seq=1,text="Door opens.")],
        board=dict(id="b",role="storyboard",seq=1,text=[
            dict(unit_id="x",duration=4,content="Door opens."),dict(unit_id="y",duration=4,content="Door closes.",
                speech=[dict(kind="dialogue",speaker="A",text="Bye")])]),
        request=dict(id="p",role="submitted_prompt",seq=1,text="move"),images=[],frames=[],cuts=[3.5])
    bind_script([a],"Door opens.\nA light goes out.",1)
    return a


class EvidenceLoopTest(unittest.TestCase):
    def test_full_source_and_internal_cut_routing(self):
        s=fixture()
        generated=list(jobs([[s]]))
        check=next(j for j in generated if j["group"]=="S1")
        self.assertEqual([],check["items"][1]["matched_segments"])
        self.assertEqual("A light goes out.",check["items"][1]["text"])
        cut=next(j for j in generated if j["group"]=="MV2")
        media=[r for r in cut["items"] if "window" in r]
        self.assertEqual(media[0]["window"],media[1]["window"])
        self.assertNotEqual(media[0]["side"],media[1]["side"])
        self.assertEqual(media[0]["local_end"],media[1]["local_start"])
        for group in ("V1", "V2", "V3"):
            task, = [job for job in generated if job["group"] == group]
            row, = [r for r in task["items"] if "window" in r]
            self.assertEqual((0,8), (row["local_start"], row["local_end"]))
            if group == "V2":
                self.assertIn(s["request"], task["items"])
            if group == "V3":
                self.assertIn(s["board"], task["items"])

    def test_long_generation_uses_original_media_clock(self):
        from longvideoharness.diagnostics.detection.scanner import check
        from longvideoharness.diagnostics.detection.problems import instances
        s = fixture()
        s.update(start=52,end=80,cuts=[63],clip=9)
        s["timeline"].update(duration=80)
        s["clip_timeline"] = dict(s["timeline"],seq=9,path="selected.mp4",duration=28,
                                  has_audio=True,episode_offset=52)
        generated = list(jobs([[s]]))
        for group in ("V1","V2","V3"):
            task, = [job for job in generated if job["group"] == group]
            media, = [r for r in task["items"] if "window" in r]
            self.assertEqual(("selected.mp4",0,28,9), (media["window"]["source"],
                             media["window"]["start"],media["window"]["end"],media["seq"]))
            self.assertEqual("av" if group=="V3" else "video",media["window"]["mode"])
        f = dict(subject="rabbit",observation="It falls through the bed.",expected="The bed supports it.",
                 attribution_tags=["clipping"],severity="moderate",
                 evidence=[dict(id=media["id"],observed="clipping",start_s=3,end_s=4)])
        result = dict(dimension="V-D3",status="detected",findings=[f])
        check({"results":[result]},["V-D3"],[media])
        loc = instances("session",task,[media],[result])[0]["localization"][0]
        self.assertEqual((55,56,3,4),(loc["episode_start_s"],loc["episode_end_s"],
                                     loc["segment_start_s"],loc["segment_end_s"]))
        mv, = [job for job in generated if job["group"]=="MV2"]
        self.assertTrue(all(r["window"]["source"]=="film.mp4" for r in mv["items"] if "window" in r))

    def test_keyframe_binding_and_design_clock(self):
        s=fixture()
        units=unit_ranges(s)
        first=dict(id="f",role="first_frame")
        last=dict(id="l",role="last_frame")
        self.assertEqual("x",frame_context(s,first,units)[-1]["units"][0]["unit"])
        self.assertEqual([last],relevant_frames([first,last],units,[units[1]]))

    def test_digital_absence_requires_speech_intent(self):
        s=fixture()
        j={"segment_probe":s}
        probe,[finding]=missing_speech(j,[s["board"]],"成片没有音轨")
        self.assertEqual(("audio_stream_probe","Bye"),(probe["role"],finding["expected_quote"]))
        s["board"]["text"][0]["speech"] = [dict(kind="dialogue", speaker="A", text="Hello")]
        _, findings = missing_speech(j, [s["board"]], "No audio track.")
        self.assertEqual(["Hello", "Bye"], [f["expected_quote"] for f in findings])
        self.assertEqual(["x", "y"], [f["evidence"][0]["unit_id"] for f in findings])
        s["board"]["text"][0].pop("speech")
        s["board"]["text"][1].pop("speech")
        self.assertIsNone(missing_speech(j,[s["board"]],"成片没有音轨"))

    def test_false_positive_and_unresolved_are_different(self):
        rows=[fixture()["request"]]
        v=dict(verdict="false_positive",impact="low",impact_reason="context",facts=[dict(id="p",fact="explicit cut")],
               missing="",reason="intentional transition")
        j=Mock(return_value=v)
        out=decide(j,{},recheck(j,{},rows),rows,retry_eligible=True)
        self.assertEqual("close_false_positive",out["strategy"]["action"])
        self.assertEqual(1,j.call_count)
        unknown=dict(status="unresolved",target=None,alternative="upstream evidence agrees",facts=[],retry_reason="test stochastic variation")
        for eligible,action in [(True,"retry_original_once"),(False,"collect_evidence")]:
            out=decide(Mock(return_value=unknown),{},dict(v,verdict="confirmed",impact="high"),rows,retry_eligible=eligible)
            self.assertEqual(action,out["strategy"]["action"])

    def test_invented_repair_target_cannot_be_dispatched(self):
        r=fixture()["request"]
        j=Mock(return_value=dict(status="proposed",facts=[dict(id="p",fact="request")],earliest={"id":"p"},
            hypothesis="wrong prompt",alternative="render failure",target="T999",
            test=dict(change="replace",fixed="rest",prediction="correct",falsifier="persists")))
        out=decide(j,{},dict(verdict="confirmed",impact="high",facts=[],reason="visible"),[r],retry_eligible=True)
        self.assertEqual("collect_evidence",out["strategy"]["action"])
        self.assertEqual(2,j.call_count)

    def test_sufficient_bundle_excludes_derived_and_ungrounded_changes(self):
        from longvideoharness.diagnostics.repair.plan import normalized_edits, strategy_from, acceptance
        from longvideoharness.diagnostics.diagnosis.review import targets
        rows=[dict(id="board",role="storyboard",seq=1,segment="s",text=[dict(unit_id="1",content="A metal crate.")]),
              dict(id="ref",role="reference_image",seq=2,segment="s",slot="reference_image_paths[0]"),
              dict(id="request",role="submitted_prompt",seq=3,segment="s",text="A metal crate.")]
        mapping=targets(rows)
        target=lambda field:next(k for k,v in mapping.items() if v["field"]==field)
        board=dict(target=target("shots[unit_id=1].content"),before="metal",after="wooden",
                   evidence=["board"],change="correct material",necessary_because="text independently contradicts design")
        ref=dict(target=target("reference_image_paths[0]"),evidence=["ref"],change="correct surface",
                 necessary_because="current pixels independently depict the old surface")
        d=dict(facts=[dict(id=r["id"],fact="fact") for r in rows],edits=[board,ref])
        edits=normalized_edits(d,mapping,rows)
        strategy=strategy_from(edits,dict(fixed="rest",prediction="wood",falsifier="still metal"))
        self.assertEqual("joint",strategy["variable"])
        self.assertEqual("not_identified",acceptance(strategy,"B",True)["individual_effects"])
        d["edits"].append(dict(board,target=target("prompt"),evidence=["request"]))
        with self.assertRaises(ValueError): normalized_edits(d,mapping,rows)
        d["edits"]=[dict(ref,necessary_because="")]
        with self.assertRaises(ValueError): normalized_edits(d,mapping,rows)

    def test_controlled_joint_trial_rejects_unrelated_delta_or_random_seed(self):
        from longvideoharness.diagnostics.verification.trials import verify_controls
        a=dict(params=dict(seed=5,reference_image_paths=["a","b"],duration=8),prompt="first")
        b=dict(params=dict(seed=5,reference_image_paths=["a","c"],duration=8),prompt="next")
        expected=[{"reference_image_paths[1]","prompt"}]
        verify_controls([(a,b)],"joint",expected)
        b["params"]["duration"]=9
        with self.assertRaises(ValueError): verify_controls([(a,b)],"joint",expected)
        a["params"]["seed"]=b["params"]["seed"]=-1
        with self.assertRaises(ValueError): verify_controls([(a,b)],"joint",expected)
