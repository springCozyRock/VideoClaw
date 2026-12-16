"""Tie a delivery decision to its review, candidate, original and tested plan."""
from longvideoharness.memory.l2_notes.experience import trial
from longvideoharness.repair.planning.plan import acceptance


def record_comparison(store, key, *, review, candidate, plan, version, strategy, paths,
                      winner, criteria, target, ranking):
    diagnosis = store.get(plan)["data"].get("decision", {})
    signature = (diagnosis.get("experience") or {}).get("signature")
    criterion = "R" + str(criteria.index(target) + 1)
    index = len(paths) - 1
    # Keep the historical per-trial payload for existing evidence consumers.
    experience = trial(signature, diagnosis, strategy, ranking, criterion, index)
    # Delivery, target-specific evidence and causality are independent.
    outcome = "unknown"
    order = ranking.get("presentation_order", [])
    if ranking.get("comparison_status") == "verified" and index in order and 0 in order:
        a, b = ("ABC"[order.index(i)] for i in (0,index))
        versions = ranking.get("versions",{})
        target_before = versions.get(a, {}).get(criterion, {}).get("verdict")
        target_after = versions.get(b, {}).get(criterion, {}).get("verdict")
        regression = ranking.get("comparisons",{}).get(a+">"+b,{}).get("regression")
        if target_before == "conflict":
            if regression == "major":
                outcome = "regression"
            elif target_after == "conflict":
                outcome = "persistent"
            elif target_after == "match" and regression == "none":
                outcome = "target_improved"
    verification = dict(outcome=outcome, selected_candidate=winner==paths[index],
                        causal_status="not_proven", review=review, source_version=version)
    result = dict(experience=experience, verification=verification, paths=list(paths), winner=winner, ranking=ranking,
                  criterion=criterion, candidate_index=index, candidate=candidate, plan=plan,
                  criteria_ids=[t["id"] for t in criteria],
                  acceptance=acceptance(strategy, winner, ranking["resolved"]))
    seq = store.record("best3_video_rank", key, result,
                       inputs=list(dict.fromkeys([review, candidate, plan, version])))
    if signature or store.latest("repair_note", f"candidate/{candidate}"):
        store.schedule_dream()
    return seq
