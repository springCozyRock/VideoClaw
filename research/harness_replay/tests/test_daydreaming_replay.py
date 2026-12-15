import json
import unittest

from research.harness_replay.daydreaming import replay_native, summarize


class Replay(unittest.TestCase):
    def test_verdict_not_used_for_routing_and_latest_only(self):
        def finding(seq, tag):
            row = dict(dimension="MV-C2", finding={"tag": tag})
            return seq, "diagnostic_finding", json.dumps(row), "[]"

        def check(seq, value):
            return seq, "diagnostic_recheck", json.dumps(
                {"review": {"verdict": value, "impact": "high"}}), "[1]"

        raw = [finding(1, "furnishing change"), finding(2, "old label"),
               check(3, "false_positive"), check(4, "confirmed")]
        stats = summarize({"source": raw})
        self.assertEqual(2, stats["total"])
        self.assertEqual({"conditional": 1}, stats["high_confirmed"])
        self.assertEqual({"confirmed": 1}, stats["routes"]["conditional"])
        self.assertEqual(1, stats["unsupported"]["tag_mismatch"])
        self.assertEqual(1, stats["verdicts"]["not_rechecked"])
        with self.assertRaises(ValueError):
            summarize({"orphan": [check(4, "confirmed")]})

    def test_auxiliary_and_promotions_are_not_static_priority_pairs(self):
        rows = []
        for code, tag in [("used_asset_alignment", "binding conflict"), ("I-A1", "visible noise")]:
            event = dict(dimension=code, finding=dict(tag=tag, severity="major"))
            review = dict(review=dict(verdict="confirmed", impact="high"))
            seq = len(rows) + 1
            rows.append((seq, "diagnostic_finding", json.dumps(event), "[]"))
            rows.append((seq+1, "diagnostic_recheck", json.dumps(review), json.dumps([seq])))
        stats = summarize({"case": rows})
        self.assertEqual({"priority": 2}, stats["high_confirmed"])
        self.assertEqual({"used_asset_alignment": 1}, stats["auxiliary_high"])
        self.assertEqual({"confirmed": 1}, stats["severity_escalations"])
        self.assertEqual(1, sum(pair["high"] for pair in stats["catalog"]))

    def test_repeat_is_controlled_not_real_third_draw(self):
        p = dict(dimension_id="V-D4", attribution_tags=["events out of order"],
                 severity="major", problem_id="p1", artifact_version_id="A")
        original = dict(segment_id="s3", submitted_prompt="cut", materials=[], params={})
        clip = dict(production_check=dict(original="a", candidate="b", problems=[p],
                                          candidate_problems=[dict(p, artifact_version_id="B")]),
                    selected="a", records={"a": original, "b": dict(original, submitted_prompt="cut earlier")})
        row, = replay_native([clip])
        self.assertFalse(row["selected_retry"])
        self.assertEqual("missing_or_repeated_change", row["hypothetical_third"]["veto"])
        self.assertEqual("recheck", row["decisions"]["A"][0]["action"])
        clip["records"]["b"]["materials"] = ["replacement"]
        self.assertIsNone(replay_native([clip])[0]["hypothetical_third"])
