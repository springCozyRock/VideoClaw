"""Versioned advice, never a replacement for evidence about the current film."""
from collections import defaultdict

from longvideoharness.memory.l4_transcripts.store import encode, unpack


def consolidate_trial(store, db, rank):
    """Derive advice from the actual planned intervention and the paired verdict.

    Re-ranking the same candidate supersedes its previous advice, including
    withdrawing it when the new comparison is inconclusive.
    """
    from .experience import trial

    result = rank["data"]
    needed = ("candidate", "plan", "criterion", "candidate_index")
    if not all(k in result for k in needed):
        return  # Historical ranks remain available via the read-only legacy query.
    candidate, plan = result["candidate"], result["plan"]
    if not {candidate, plan}.issubset(rank["inputs"]):
        return
    source = db.execute("SELECT * FROM events WHERE seq=?", (plan,)).fetchone()
    choice = db.execute("SELECT * FROM events WHERE seq=?", (candidate,)).fetchone()
    if not source or not choice or source["kind"] != "best3_strategy" or choice["kind"] != "best3_video_candidate":
        return
    decision = unpack(source)["data"].get("decision", {})
    strategy = decision.get("strategy", {})
    signature = (decision.get("experience") or {}).get("signature")
    key = f"candidate/{candidate}"
    item = None
    ranking = result.get("ranking", {})
    index = result["candidate_index"]
    paths = result.get("paths", [])
    if (strategy.get("action") == "repair" and signature and
            type(index) is int and 0 < index < len(paths) and
            paths[index] == unpack(choice)["data"]["path"] and
            ranking.get("comparison_status") == "verified"):
        item = trial(signature, decision, strategy, ranking, result["criterion"], index)
    if item is None:
        if not db.execute("SELECT 1 FROM events WHERE kind='repair_note' AND key=?", (key,)).fetchone():
            return
        data = dict(status="withdrawn", rank=rank["seq"])
    else:
        # Preserve the full intervention when several variables changed together.
        item["scope"] = "joint intervention" if len(strategy.get("edits", ())) > 1 else "single comparison"
        data = dict(status="advisory", rank=rank["seq"], experience=item)
    parents = [rank["seq"]]
    store._insert(db, "repair_note", key, tuple(map(encode, (data, parents, [], []))), parents)


def advice(history):
    """Retain counterexamples; a candidate win is not a causal proof."""
    groups = defaultdict(lambda: {"supported": [], "counterexample": []})
    for item in history:
        if item.get("method") and item.get("outcome") in ("supported", "counterexample"):
            groups[(item["method"], item.get("preserve", ""))][item["outcome"]].append(item["id"])
    return [dict(method=method, preserve=preserve, **votes,
                 guidance="consider" if not votes["counterexample"] else
                          "check_conditions" if votes["supported"] else "avoid_repeating")
            for (method, preserve), votes in groups.items()]


def episode_signature(store, finding, diagnosis, segments):
    """Cross-session lookup requires one known model and mode for the cited segments."""
    affected = {row["segment"] for row in finding["data"].get("evidence", []) if row.get("segment")}
    selected = [segment for segment in segments if segment["id"] in affected]
    if not affected or affected != {segment["id"] for segment in selected}:
        return None
    scopes = set()
    for segment in selected:
        request = store.get(segment["request"]["seq"])["data"]
        board = store.get(segment["board"]["seq"])["data"]
        scopes.add((request.get("params", request).get("model"), board.get("generation_mode")))
    if len(scopes) != 1:
        return None
    model, mode = scopes.pop()
    sig = dict(stage=diagnosis["data"].get("source_stage"), model=model, mode=mode,
               dimension=finding["data"].get("dimension"))
    return sig if all(sig.values()) else None


def consolidate_episode(store, db, event):
    """Use the linked re-detection, never the fact that a candidate was rendered."""
    data = event["data"]
    if not data.get("candidate"):
        return
    key = "episode/" + event["key"]
    payload = dict(status="withdrawn", report=event["seq"])
    check = data.get("verification_version")
    if check in event["inputs"]:
        row = db.execute("SELECT * FROM events WHERE kind='repair_redetection' AND seq=?", (check,)).fetchone()
        verified = unpack(row)["data"] if row else {}
        verdict = verified.get("status")
        strategy = data.get("repair", {})
        if (verdict in ("verified", "failed") and not verified.get("gaps")
                and strategy.get("action") == "repair" and data.get("status") == verdict):
            item = dict(signature=data.get("signature"), scope="episode redetection",
                        method=strategy["change"][:500], preserve=strategy["fixed"][:350],
                        hypothesis=data["diagnosis"]["hypothesis"][:380],
                        outcome="supported" if verdict == "verified" else "counterexample",
                        target_verdict=verified["target"], new_problems=len(verified["new_problems"]))
            payload.update(status="advisory", experience=item)
    if payload["status"] == "withdrawn" and not db.execute(
            "SELECT 1 FROM events WHERE kind='repair_note' AND key=?", (key,)).fetchone():
        return
    parents = [event["seq"]]
    store._insert(db, "repair_note", key, tuple(map(encode, (payload, parents, [], []))), parents)
