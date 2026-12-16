"""Bind an observation, independent review and proposed edit to the selected L4 branch."""

from pathlib import Path

from ..detection.native import digest, filehash
from ..planning.attempt_budget import active_version, snapshot
from ..planning.daydreaming import Budget, Intervention, decide
from ..planning.plan import steps

CAUSES = {
    "storyboard": "STORYBOARD_ERROR",
    "selected_asset": "MATERIAL_ERROR",
    "keyframe": "MATERIAL_ERROR",
    "first_frame": "MATERIAL_ERROR",
    "last_frame": "MATERIAL_ERROR",
    "reference_image": "MATERIAL_ERROR",
    "grid": "MATERIAL_ERROR",
    "submitted_prompt": "CONTEXT_ERROR",
    "video_context": "CONTEXT_ERROR",
    "reference_binding": "BINDING_ERROR",
    "attachment": "BINDING_ERROR",
    "output_frame": "GENERATION_ERROR",
    "output_video": "GENERATION_ERROR",
    "video_render": "GENERATION_ERROR",
    "episode_video": "ASSEMBLY_ERROR",
}


def classify(row):
    if row.get("transition_id"):
        return "ASSEMBLY_ERROR"
    if str(row.get("role", "")).startswith("output_"):
        return "GENERATION_ERROR"
    return CAUSES.get(row.get("role"), "UNRESOLVED")


def group_findings(problems):
    """A common requirement, observation and overlapping shot window are all necessary."""
    groups = []
    for p in problems:
        spans = [
            (loc.get("segment_id"), loc.get("shot_id"), loc.get("episode_start_s"), loc.get("episode_end_s"))
            for loc in p.get("localization", [])
            if loc.get("episode_start_s") is not None
        ]
        key = tuple(p.get(k) for k in ("artifact_version_id", "subject", "expected", "observed"))
        for group in groups:
            if group["key"] != key or not all(key) or not spans:
                continue
            hit = next(
                (
                    (a, b, max(x, lo), min(y, hi))
                    for a, b, x, y in spans
                    for c, d, lo, hi in group["spans"]
                    if (a, b) == (c, d) and y is not None and hi is not None and max(x, lo) < min(y, hi)
                ),
                None,
            )
            if hit:
                group["spans"] = [hit]
                group["members"].append(p)
                break
        else:
            groups.append(dict(key=key, spans=spans, members=[p]))
    return [item["members"] for item in groups]


def intervention_key(strategy):
    """Exclude labels, plan ids and filenames from the actual change identity."""

    def norm(s):
        return " ".join(str(s).split())

    changes = sorted(
        (e["target"]["field"], norm(e.get("before", "")), norm(e.get("after", e.get("change", ""))))
        for e in steps(strategy)
    )
    return digest([strategy["action"], changes])


def route(store, segment, version, review, target, plan, strategy, *, mode, history=1):
    """Translate existing strategy evidence. A diagnosis alone never authorizes a render."""
    source = store.get(review)
    saved = store.get(plan)
    proposal = saved["data"]
    diagnosis = proposal.get("decision", {})
    items = {r["id"]: r for r in proposal.get("items", [])}
    origin = items.get((diagnosis.get("earliest") or {}).get("id"), {})
    cause = classify(origin)
    reviewed = diagnosis.get("review")
    finding = source["data"].get("problems", {}).get(target["id"])
    if not finding:
        finding = dict(
            source="director",
            problem_id=target["id"],
            expected=target["requirement"],
            artifact_version_id=str(version),
            localization=[dict(segment_id=segment, interval=target.get("interval"))],
            evidence=[dict(event_seq=review)],
        )
    pid = finding["problem_id"]
    artifact = finding["artifact_version_id"]
    original_strategy = diagnosis.get("strategy", {})
    bound = (
        version in source["inputs"]
        and review in saved["inputs"]
        and proposal.get("target") == target
        and original_strategy.get("action") == strategy["action"]
        and steps(original_strategy) == steps(strategy)
    )
    chain = {e["seq"] for e in store.lineage(version)}
    edits = steps(strategy)
    action = strategy["action"]
    retry = action == "retry_original_once"
    current = snapshot(store, "video", segment, history=history)
    with store.connect() as db:
        selected = active_version(db, segment, version)
    if reviewed:
        reviewed = dict(reviewed)
        reviewed.setdefault("problem_id", pid)
        reviewed.setdefault("artifact_version_id", artifact)
    valid = bound and pid == target["id"] and finding.get("expected") == target["requirement"]
    valid = valid and all(
        loc.get("segment_id", segment) == segment for loc in finding.get("localization", [])
    )
    valid = valid and all(
        e["target"].get("seq") in chain and e["target"].get("segment") in (None, segment) for e in edits
    )
    for item in items.values():
        if item.get("image") and item.get("sha256"):
            path = Path(item["image"])
            if not path.is_file() or filehash(path) != item["sha256"]:
                valid = False
    intervention = None
    if valid and (retry or (action == "repair" and edits)):
        if retry:
            cause = "UNRESOLVED"
        target_seq = version if retry else edits[0]["target"]["seq"]
        intervention = Intervention(
            pid,
            artifact,
            target_seq,
            action if retry else "repair_video",
            "Test sample variability" if retry else diagnosis.get("hypothesis"),
            "Resample once" if retry else strategy.get("change"),
            "Original request" if retry else strategy.get("fixed"),
            target["requirement"] if retry else strategy.get("prediction"),
            upstream_checked=True,
            retry_eligible=retry,
            fingerprint=intervention_key(strategy),
            previous=current.changes,
        )
    decision = decide(
        finding,
        selected_version=artifact if selected else None,
        review=reviewed,
        applicable=(diagnosis.get("intent") or {}).get("state") != "ambiguous",
        conflict=not valid,
        intervention=intervention,
        lineage=chain,
        budget=Budget(0, current.used, bool(current.pending)),
    )
    if reviewed and reviewed.get("verdict") == "false_positive":
        cause = (
            "INTENDED_CHANGE"
            if (
                reviewed.get("observation_status") == "observed"
                and reviewed.get("requirement_status") == "satisfied"
            )
            else "FALSE_POSITIVE"
        )
    decision.update(
        policy="daydreaming-v2",
        mode=mode,
        cause=cause,
        counter_hypothesis=diagnosis.get("alternative"),
        support=diagnosis.get("facts", []),
        origin=origin.get("seq"),
        source_version=version,
        previous_action=action,
    )
    store.record("repair_decision", segment, decision, inputs=list(dict.fromkeys([version, review, plan])))
    return decision
