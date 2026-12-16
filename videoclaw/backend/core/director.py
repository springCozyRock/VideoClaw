"""Plan from the script and the last intended state, before any video is rendered."""

REFERENCE = "multiref2v"
CONSTRAINTS = {
    "fflf2v": "both_endpoints",
    "keyframe2v": "precise_moment",
    "grid2v": "loose_sequence",
}


def route(seg, units, data):
    """An alternate visual plan carries the burden of proof, even on an array response."""
    proposed = seg.get("generation_mode", REFERENCE)
    if proposed not in (REFERENCE, *CONSTRAINTS):
        raise ValueError("Unknown generation mode")
    plan = seg["visual_plan"]
    evidence = seg.pop("route_evidence", None)
    reason = "references_preferred"
    if proposed != REFERENCE:
        reason = assess(proposed, plan, evidence, units, data)
    selected = proposed if reason == "supported_constraint" else REFERENCE
    if selected != proposed:
        # This is still validated for reference count, look IDs and cast coverage.
        seg["visual_plan"] = {"sources": plan["sources"]}
        seg["mode_reason"] = f"Use the available looks. Alternate plan declined ({reason})."
    seg["generation_mode"] = selected
    seg["routing"] = dict(
        proposed=proposed,
        selected=selected,
        reason=reason,
        evidence=evidence if isinstance(evidence, dict) else None,
    )


def assess(mode, plan, proof, units, data):
    if not isinstance(proof, dict):
        return "missing_evidence"
    if proof.get("constraint") != CONSTRAINTS[mode]:
        return "constraint_mismatch"
    if any(
        not isinstance(proof.get(k), str) or not proof[k].strip()
        for k in ("source_quote", "reference_gap", "tradeoff")
    ):
        return "incomplete_evidence"
    uid = proof.get("unit_id")
    source = next((u["text"] for u in units if u["unit_id"] == uid), None)
    if not source or proof["source_quote"].strip() not in source:
        return "unverified_source"
    if mode == "fflf2v":
        if not all(
            isinstance(plan.get(k), str) and plan[k].strip() for k in ("first_frame", "last_frame")
        ):
            return "missing_endpoints"
        if plan["first_frame"].strip() == plan["last_frame"].strip():
            return "identical_endpoints"
        speakers = {s["speaker"].strip().casefold() for u in units for s in u.get("speech", [])}
        if data.get("video_references") or any(
            name.casefold() in speakers for name in (data.get("voice_references") or {})
        ):
            return "endpoint_binding_unavailable"
    else:
        frames = plan.get("keyframes" if mode == "keyframe2v" else "panels")
        if not isinstance(frames, list) or not any(
            isinstance(item, dict) and item.get("unit_id") == uid for item in frames
        ):
            return "missing_anchor"
        if mode == "grid2v" and len(frames) < 2:
            return "incomplete_sequence"
    return "supported_constraint"


def advance_scene(state, segment, catalog):
    """Remember declared states across inserts. A new look supersedes the previous one."""
    facts = segment.get("exit_state", {})
    used = {s["look_id"] for s in segment["visual_plan"]["sources"]}
    for look in used | set(facts):
        entity = catalog[look].get("entity_id", look)
        state.pop(entity, None)
    for look, fact in facts.items():
        entity = catalog[look].get("entity_id", look)
        state[entity] = dict(look_id=look, planned=fact, segment=segment["segment_id"])


def direction_context(segments, plans, by_id, assets, model, state):
    index = len(segments)
    scene = plans[index]["scene_id"]
    context = dict(
        model_family="Seedance" if "seedance" in model else "Wan",
        previous_plan=None,
        next_unit=None,
    )
    if index and segments[-1]["scene_id"] == scene and not plans[index].get("break_before"):
        previous = segments[-1]
        context["earlier_in_scene"] = [
            fact
            for fact in state.values()
            if fact["look_id"] in assets and fact["segment"] != previous["segment_id"]
        ]
        context["previous_plan"] = dict(
            last_shot=previous["shots"][-1]["content"],
            exit_state={
                key: value for key, value in previous.get("exit_state", {}).items() if key in assets
            },
            continuing_looks=[
                s["look_id"] for s in previous["visual_plan"]["sources"] if s["look_id"] in assets
            ],
        )
    if (index + 1 < len(plans) and plans[index + 1]["scene_id"] == scene
            and not plans[index + 1].get("break_before")):
        context["next_unit"] = by_id[plans[index + 1]["unit_ids"][0]]["text"]
    return context


def check_exit_state(seg, assets):
    from core.production_speech import visual_contains_speech

    state = seg.get("exit_state", {})
    if not isinstance(state, dict):
        raise ValueError("exit_state must map look IDs to visible facts.")
    spoken = "\n".join(s["spoken_line"] for s in seg["shots"])
    for look, fact in state.items():
        if look not in assets or not isinstance(fact, str) or not fact.strip():
            raise ValueError("Use an available look ID and one visible end state per entry.")
        if visual_contains_speech(fact, spoken):
            raise ValueError("Leave dialogue out of exit_state.")


def bind_performers(seg, assets):
    """Resolve a performing character to a look, independently of attachment order."""
    if seg["generation_mode"] != REFERENCE:
        return
    selected = {s["look_id"] for s in seg["visual_plan"]["sources"]}
    by_name = {}
    for key, asset in assets.items():
        if asset["group"] == "characters":
            by_name.setdefault(asset["name"].strip().casefold(), set()).add(key)
    for shot in seg["shots"]:
        cast = {c["entity_id"] for c in shot.get("visible_cast", [])}
        for beat in shot.get("performance_beats", []):
            actor = beat["actor"].strip()
            looks = by_name.get(actor.casefold(), set())
            chosen = beat.get("actor_look_id")
            if not looks and not chosen:
                # An unnamed extra or a moving object may have no character asset.
                continue
            options = looks & selected
            if "visible_cast" in shot:
                options = {k for k in options if assets[k]["entity_id"] in cast}
            if not chosen and len(options) == 1:
                chosen = next(iter(options))
            if chosen not in options:
                raise ValueError(
                    f"{shot['unit_id']}: check the visible actor {actor} and "
                    f"select one matching actor_look_id from {sorted(options)}."
                )
            beat["actor_look_id"] = chosen
