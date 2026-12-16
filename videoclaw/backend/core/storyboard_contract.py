"""Bind model-authored directions to the immutable units of an episode plan."""


def unique_fields(pairs):
    # JSON's usual last-key-wins behavior would silently discard repeated slots.
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(
                f"Duplicate JSON key {key!r}. Fill each shot slot once; use panels for extra views."
            )
        result[key] = value
    return result


def bind_shots(answer, ids):
    if isinstance(answer, list) and len(answer) == 1:
        answer = answer[0]
    if isinstance(answer, dict) and not {"shots", "shot_slots"}.intersection(answer):
        wrapped = [
            v
            for v in answer.values()
            if isinstance(v, dict) and "visual_plan" in v and ("shots" in v or "shot_slots" in v)
        ]
        if len(wrapped) == 1:
            answer = wrapped[0]
    if not isinstance(answer, dict) or not isinstance(answer.get("visual_plan"), dict):
        raise ValueError("Return a single storyboard object with shot_slots and visual_plan.")
    if "shot_slots" in answer and "shots" in answer:
        raise ValueError("Return only shot_slots. Put extra views in visual_plan.panels.")
    slots = answer.pop("shot_slots", None)
    if slots is None:
        # Accept earlier array responses only with complete, unambiguous coverage.
        shots = answer.get("shots")
        if (
            not isinstance(shots, list)
            or not all(isinstance(s, dict) for s in shots)
            or [s.get("unit_id") for s in shots] != ids
        ):
            raise ValueError(
                f"Fill shot_slots for {ids} once each. Keep all actions for a unit "
                "together in its content. Extra views belong in visual_plan.panels."
            )
        slots = dict(zip(ids, shots))
    if not isinstance(slots, dict) or set(slots) != set(ids):
        raise ValueError(f"Use exactly these shot_slots keys: {ids}.")
    shots = []
    for uid in ids:
        row = slots[uid]
        if not isinstance(row, dict) or row.get("unit_id", uid) != uid:
            raise ValueError(f"{uid} needs one direction object for this unit only.")
        if not isinstance(row.get("content"), str) or not row["content"].strip():
            raise ValueError(f"{uid} needs visible action in content.")
        fields = ("shot_type", "duration", "content", "performance_hold", "performance_beats")
        shots.append(dict(unit_id=uid, **{k: row[k] for k in fields if k in row}))
    answer["shots"] = shots
    plan = answer["visual_plan"]
    for field in ("first_frame", "last_frame", "keyframes", "panels", "reading_order", "sources"):
        if field in answer and field not in plan:
            plan[field] = answer.pop(field)
    return answer
