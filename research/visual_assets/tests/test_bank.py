import json
import tempfile
import unittest
from pathlib import Path

from research.visual_assets.bank import blinded, coverage_gaps, digest, inside, inspect_bank, summarize
from research.visual_assets.judge import parse_result, prompt, validate


class BankTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "asset").write_bytes(b"selected")
        (self.root / "source").write_bytes(b"reference")
        self.row = dict(id="child", selected="asset", description="visible",
                        source_refs=[dict(path="source", sha256=digest(b"reference"), purpose="identity")],
                        versions=["asset", "unreadable"],
                        records=dict(asset=dict(sha256=digest(b"selected"), review="INTERNAL_ONLY_REVIEW_847")),
                        style_fix="INTERNAL_ONLY_REVIEW_847", selection_reason="INTERNAL_ONLY_REVIEW_847")
        self.payload = dict(characters=[self.row],
                            asset_plan=dict(asset_catalog=dict(
                                child=dict(group="characters", base="parent"),
                                parent=dict(group="characters")),
                                scenes=dict(a=dict(assets=["child"]), b=dict(assets=["parent"]),
                                            c=dict(assets=[]))))

    def test_selection_isolation_and_coverage(self):
        bank, images, refs = inspect_bank(dict(payload=self.payload), self.root)
        self.assertEqual(summarize(bank), dict(requested=2, selected=1, scenes=3, covered=1, all_selected=False))
        self.assertEqual(coverage_gaps(bank), {"parent": 1})
        self.assertEqual(images, [(1, b"selected")])
        self.assertEqual(refs, [("R1", b"reference")])
        self.assertEqual(bank["dependency_flags"], [["child", "missing_parent", "parent"]])
        self.assertNotIn("INTERNAL_ONLY_REVIEW_847", prompt(bank))
        self.assertNotIn("unreadable", json.dumps(blinded(bank)))
        self.assertEqual(blinded(bank)["designs"][0]["originals"][0]["label"], "R1")

    def test_reserved_detail_is_not_required_in_owner_even_without_prop_image(self):
        plan = self.payload["asset_plan"]
        plan["asset_catalog"]["child"].update(description="visible", prop_links=[
            dict(look_id="case", use="reserve", placement="separate")])
        plan["asset_catalog"]["case"] = dict(group="props", name="Blue suitcase")
        plan["drawing_briefs"] = {"child": "Blue suit"}
        self.row.update(drawing_brief="INTERNAL_ONLY_REVIEW_847", user_visual_prompt="DO_NOT_PASS")
        bank, _, _ = inspect_bank(self.payload, self.root)
        design = blinded(bank)["designs"][0]
        self.assertEqual(bank["assets"][0]["description"], "visible")
        self.assertEqual(design["design"], "Blue suit")
        self.assertIsNone(design["links"][0]["item"])
        self.assertEqual(design["links"][0]["name"], "Blue suitcase")
        self.assertNotIn("INTERNAL_ONLY_REVIEW_847", prompt(bank))
        self.assertNotIn("DO_NOT_PASS", prompt(bank))

    def test_mismatched_image_or_reference(self):
        for name in ("source", "asset"):
            f = self.root / name
            data = f.read_bytes()
            f.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                inspect_bank(self.payload, self.root)
            f.write_bytes(data)
        with self.assertRaises(ValueError):
            inside(self.root, "../other")

    def test_duplicates_and_stale_parent(self):
        self.payload["characters"].append(self.row)
        with self.assertRaises(ValueError):
            inspect_bank(self.payload, self.root)
        self.payload["characters"][-1] = dict(self.row, id="parent")
        bank, _, _ = inspect_bank(self.payload, self.root)
        self.assertEqual(bank["dependency_flags"], [["child", "check_lineage", "parent"]])

    def test_unsubstantiated_comparison_is_not_a_pass(self):
        bank, _, _ = inspect_bank(self.payload, self.root)
        row = dict(number=1, layout="single", fit="aligned", finish="strong", evidence="one face")
        raw = dict(items=[row], style=dict(level="coherent", panels=[1], evidence="smooth"),
                   relations=dict(level="unclear", panels=[], evidence=""))
        parsed = parse_result(json.dumps(raw), bank)
        self.assertEqual(parsed["invalid_axes"], ["style", "relations"])
        self.assertEqual(parsed["style"]["level"], "unclear")
        self.assertEqual(parsed["items"], [row])
        for bad in ([], [row, row], [dict(row, number=2)], [dict(row, layout="na")]):
            with self.assertRaises(ValueError):
                validate(dict(raw, items=bad), bank)
        with self.assertRaises(ValueError):
            validate(dict(raw, style=dict(level="coherent", panels=[1, 9], evidence="both")), bank)

    def test_non_character_layout_has_no_score(self):
        bank = dict(assets=[dict(number=1, selected=True, group="props")])
        row = dict(number=1, layout="single", fit="aligned", finish="usable", evidence="clear shape")
        unclear = dict(level="unclear", panels=[], evidence="one item")
        score = validate(dict(items=[row], style=unclear, relations=unclear), bank)
        self.assertEqual(score["items"][0]["layout"], "na")
        self.assertEqual(score["ignored_layouts"], {"1": "single"})
        self.assertEqual(row["layout"], "single")
