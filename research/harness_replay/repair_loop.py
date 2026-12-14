"""Replay a saved costume finding with controlled outcomes, using real redetection and L2 logic."""
from copy import deepcopy
import os
from unittest.mock import patch

from longvideoharness import Harness
from longvideoharness.memory.l2_notes.experience import lookup
from longvideoharness.memory.l2_notes.notes import advice
from longvideoharness.repair.verification.redetect import compare


def run(work, original):
    store = Harness(work / "trial")
    next_session = Harness(work / "next")
    # Older scans use a single tag. Adapt only that field and the local problem ID.
    finding = dict(original["finding"], problem_id="wardrobe", attribution_tags=[original["finding"]["tag"]])
    items = original["evidence"]
    dim = original["dimension"]
    scope = ("costume", "13-14")

    def scan(results):
        data = dict(items=items, results=results)
        seq = store.record("diagnostic_scan", "wardrobe", data)
        return {scope: store.get(seq)}

    def result(findings):
        return dict(dimension=dim, status="detected" if findings else "not_detected", findings=findings)

    baseline = scan([result([finding])])
    fixed = scan([result([])])
    regression = deepcopy(finding)
    regression.update(problem_id="new", attribution_tags=["change_of_hairstyle"],
                      observation="Controlled new hairstyle discrepancy")
    worse = scan([result([regression])])
    signature = dict(model="offline", mode="multiref2v", stage="submitted_prompt", dimension=dim)
    checks = []
    # One candidate is re-evaluated three times. A superseded verdict must not survive in lookup.
    candidate = store.record("clip_version", "sandbox", {"simulated": True})
    for name, proposed, expected in (
        ("resolved", fixed, ["verified", "resolved", 0, ["consider"]]),
        ("regression", worse, ["failed", "resolved", 1, ["avoid_repeating"]]),
        ("withdrawal", {}, ["inconclusive", "unverified", 0, []]),
    ):
        verdict = compare(baseline, proposed, "wardrobe")
        scans = [baseline[scope]["seq"]] + [s["seq"] for s in proposed.values()]
        seq = store.record("repair_redetection", "wardrobe", verdict, inputs=scans)
        report = dict(candidate=candidate, verification_version=seq, status=verdict["status"],
                      signature=signature, diagnosis={"hypothesis": "wardrobe detail omitted"},
                      repair=dict(action="repair", change="bind sleeves", fixed="identity"))
        store.record("repair_loop_report", "wardrobe", report, inputs=[candidate, seq])
        while store.dream()["processed"]:
            pass
        with patch.dict(os.environ, LONGVIDEOHARNESS_ROOT=str(work.resolve())):
            notes = lookup(next_session, signature)
        observed = [verdict["status"], verdict["target"], len(verdict["new_problems"]),
                    [item["guidance"] for item in advice(notes)]]
        checks.append(dict(name=name, source="controlled", expected=expected,
                           observed=observed, passed=observed == expected))
    return checks
