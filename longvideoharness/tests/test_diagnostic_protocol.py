import unittest
from longvideoharness.diagnostics.protocol import CARDS,GROUPS
from longvideoharness.diagnostics.scanner import check
from longvideoharness.diagnostics.tags import TAGS
from longvideoharness.diagnostics.investigation import verify_controls


class DiagnosticContract(unittest.TestCase):
    def test_registry(self):
        self.assertEqual(61,len(CARDS))
        self.assertEqual(20,len(GROUPS))
        self.assertEqual(set(CARDS),set(TAGS))
        self.assertFalse(set(CARDS)&{"V-E1","V-E2","V-E3","MV-E1","MV-E3"})

    def test_cross_shot_must_cite_two_real_pictures(self):
        card = {"MV-C1":"compare"}
        row = dict(dimension="MV-C1",status="found",reason="",
                   findings=[dict(tag="garment colour change",subject="actor",observation="changed",
                                  evidence=[dict(id="frame1",observed="first view")])])
        with self.assertRaises(ValueError):
            check({"results":[row]},card,[dict(id="frame1",image="1.jpg")])

    def test_unknown_citation_rejected(self):
        r=dict(dimension="S-A1",status="found",findings=[dict(tag="other",subject="a",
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
