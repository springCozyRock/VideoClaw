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
    result = dict(experience=experience, paths=list(paths), winner=winner, ranking=ranking,
                  criterion=criterion, candidate_index=index, candidate=candidate, plan=plan,
                  criteria_ids=[t["id"] for t in criteria],
                  acceptance=acceptance(strategy, winner, ranking["resolved"]))
    seq = store.record("best3_video_rank", key, result,
                       inputs=list(dict.fromkeys([review, candidate, plan, version])))
    if signature or store.latest("repair_note", f"candidate/{candidate}"):
        store.schedule_dream()
    return seq
