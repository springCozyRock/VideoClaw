import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from longvideoharness import Harness
from longvideoharness.diagnostics.detection.protocol import AUXILIARY, CARDS, dimension_name
from longvideoharness.diagnostics.detection.scanner import job, run_job


class DetectionPromptTest(unittest.TestCase):
    def test_cards_and_generated_text_prompt(self):
        for instruction in [*CARDS.values(), *(v for group in AUXILIARY.values() for v in group.values())]:
            self.assertTrue(instruction.isascii(), instruction)
        with TemporaryDirectory() as folder:
            store = Harness(folder)
            quote = "门开了。"
            seq = store.record("board", "seg1", {})
            row = dict(id="b", role="storyboard", seq=seq, text=quote)
            task = job("S1", "seg1", [row])
            judge = Mock(side_effect=[
                {"results": []},
                {"results": [dict(dimension=dimension_name(c), status="not_detected", reason="Checked", findings=[])
                             for c in task["cards"]]},
            ])
            event = run_job(store, task, judge)
            self.assertEqual(set(task["cards"]), {r["dimension"] for r in event["data"]["results"]})
            first, retry = (call.args[0] for call in judge.call_args_list)
            self.assertIn(quote, first)
            self.assertTrue(retry.replace(quote, "").isascii())
            self.assertIn("Validation error:", retry)
            self.assertNotIn("local_start", first)

    def test_cross_shot_prompt(self):
        with TemporaryDirectory() as folder:
            store = Harness(folder)
            seq = store.record("episode", "1", {})
            rows = [dict(id=key, role="output_frame", seq=seq, segment=key, image="test.jpg")
                    for key in ("left", "right")]
            task = job("MV1", "join", rows)
            judge = Mock(return_value={"results": [
                dict(dimension=dimension_name(c), status="uncertain", reason="Actor is obscured", findings=[])
                for c in task["cards"]]})
            run_job(store, task, judge)
            prompt = judge.call_args.args[0]
            self.assertTrue(prompt.isascii())
            self.assertIn("Check whether recurring visual details remain consistent", prompt)
            self.assertIn("## Character Consistency Across Shots", prompt)
            self.assertIn("Allowed tags:\n- face differs across shots", prompt)
            self.assertNotRegex(prompt, r"\b(?:S|I|MI|V|MV)-[A-Z]\d+\b")
            self.assertNotIn("\n\n\n", prompt)
            self.assertIn("\n\n# Output\n", prompt)
            self.assertIn('\n  "results": [', prompt)
            self.assertIn("sampled at 1 fps", prompt)
