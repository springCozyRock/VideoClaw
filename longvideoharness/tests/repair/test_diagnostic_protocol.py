import unittest
from longvideoharness.diagnostics.detection.protocol import CARDS, GROUPS, DISABLED, AUXILIARY, allowed_tags, require_episode_finding
from longvideoharness.diagnostics.detection.problems import check_finding
from longvideoharness.diagnostics.detection.scanner import check
from longvideoharness.diagnostics.detection.protocol import TAGS
from longvideoharness.diagnostics.verification.trials import verify_controls


class DiagnosticContract(unittest.TestCase):
    def test_registry(self):
        self.assertEqual(51,len(CARDS))
        self.assertEqual(216, sum(map(len, TAGS.values())))
        retired = {"monotonous camera work", "flat, no tension", "shot carries too little",
                   "jarring join", "several actions in one shot"}
        storyboard_tags = {tag for dim in GROUPS["S1"] for tag in TAGS[dim]}
        self.assertTrue(storyboard_tags.isdisjoint(retired))
        self.assertEqual(["key detail not supplied"], TAGS["S-B2"])
        self.assertNotIn("wrong expression", TAGS["I-C1"])
        self.assertIn("wrong expression", TAGS["I-B1"])
        self.assertEqual(set(CARDS),set.union(*(set(v) for v in GROUPS.values())))
        self.assertEqual(set(CARDS),set(TAGS))
        self.assertTrue({"V-E1","MV-E1"} <= CARDS.keys())
        self.assertTrue({"V-E2","V-E3","MV-E3"}.isdisjoint(set(CARDS) | set(DISABLED)))
        self.assertFalse(CARDS.keys() & DISABLED.keys())

    def test_speech_tags_are_closed_in_prompt_validation_and_history(self):
        retained = {"V-E1": ["line misread or words dropped", "lines out of order", "wrong speaker"],
                    "MV-E1": ["dialogue broken across shots"]}
        removed = {"V-E1": ["robotic, vocoded", "noise and clipping", "muffled", "unstable loudness",
                            "unintelligible", "timbre drift", "other"],
                   "MV-E1": ["timbre drift across shots", "unstable loudness across shots",
                             "audio quality differs across shots", "other"]}
        for dim, allowed in retained.items():
            self.assertEqual(allowed, allowed_tags(dim))
            common = dict(expected="script", subject="dialogue", observation="audio", severity="minor",
                          evidence=[dict(id="a", observed="audio")])
            for tag in allowed:
                check_finding(dim, dict(common, attribution_tags=[tag]), {"a": {}})
                require_episode_finding(dict(dimension=dim, finding=dict(tag=tag)))
            for tag in removed[dim]:
                with self.subTest(dimension=dim, tag=tag):
                    with self.assertRaises(ValueError):
                        check_finding(dim, dict(common, attribution_tags=[tag]), {"a": {}})
                    with self.assertRaises(ValueError):
                        require_episode_finding(dict(dimension=dim, finding=dict(tag=tag)))
                    with self.assertRaises(ValueError):
                        require_episode_finding(dict(dimension=dim, finding=dict(attribution_tags=[allowed[0],tag])))

    def test_closed_tags_in_detection_and_replay(self):
        dimensions = set(CARDS).union(*AUXILIARY.values())
        for dim in dimensions:
            with self.subTest(dimension=dim):
                allowed = allowed_tags(dim)
                self.assertTrue(allowed)
                self.assertNotIn("other", allowed)
                require_episode_finding(dict(dimension=dim, finding=dict(tag=allowed[0])))
                for tags in (["other"], [allowed[0], "other"], ["invented label"]):
                    finding = dict(expected="script", subject="actor", observation="frame", severity="minor",
                                   attribution_tags=tags, evidence=[])
                    with self.assertRaises(ValueError):
                        check_finding(dim, finding, {})
                    with self.assertRaises(ValueError):
                        require_episode_finding(dict(dimension=dim, finding=finding))
        self.assertEqual([], allowed_tags("unknown_dimension"))


    def test_cross_shot_must_cite_two_real_pictures(self):
        card = {"MV-C1":"compare"}
        row = dict(dimension="MV-C1",status="detected",reason="",
                   findings=[dict(attribution_tags=["garment colour change"],severity="moderate",expected="same costume",subject="actor",observation="changed",
                                  evidence=[dict(id="frame1",observed="first view")])])
        with self.assertRaises(ValueError):
            check({"results":[row]},card,[dict(id="frame1",image="1.jpg")])

    def test_unknown_citation_rejected(self):
        r=dict(dimension="S-A1",status="detected",findings=[dict(tag="other",subject="a",
               observation="missing",evidence=[dict(id="absent",observed="omitted")])])
        with self.assertRaises(ValueError):
            check(dict(results=[r]),{"S-A1":"check"},[])

    def test_intervention_is_single_variable(self):
        a=dict(params=dict(seed=12,reference_image_paths=["a"]),prompt="a")
        b=dict(params=dict(a["params"]),prompt="b")
        verify_controls([(a,b)],"prompt")
        b["params"]["seed"]=3
        with self.assertRaises(ValueError):
            verify_controls([(a,b)],"prompt")

    def test_invented_expected_dialogue_is_rejected(self):
        source=dict(id="s",role="source",text="Hello there.")
        audio=dict(id="a",window={"start":0},local_start=0,local_end=2,covers_segment=True)
        finding=dict(attribution_tags=["line misread or words dropped"],expected="Scripted line is audible",severity="moderate",subject="speaker",observation="missing",
            source_id="s",expected_quote="Invented line",evidence=[dict(id="s",observed="line"),
            dict(id="a",observed="spoken",start_s=0,end_s=1)])
        row=dict(dimension="V-E1",status="detected",reason="line",findings=[finding])
        with self.assertRaises(ValueError):
            check(dict(results=[row]),{"V-E1":"speech"},[source,audio])
        finding["expected_quote"]="Hello there."
        check(dict(results=[row]),{"V-E1":"speech"},[source,audio])
        audio["covers_segment"]=False
        with self.assertRaises(ValueError):
            check(dict(results=[row]),{"V-E1":"speech"},[source,audio])
