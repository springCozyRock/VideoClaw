"""Cheap deterministic checks on committed artifacts. No provider calls."""
from longvideoharness.hooks import Hooks


def storyboard(event, store):
    board = event["data"]
    looks = {}
    for seq in event["inputs"]:
        parent = store.get(seq)
        if parent["kind"] == "asset":
            looks[parent["key"]] = parent["data"]["entity"]
    for source in board.get("visual_plan", {}).get("sources", []):
        look, entity = source.get("look_id"), source.get("character_id")
        if entity and look in looks and looks[look] != entity:
            yield dict(status="block", look=look, reason="Character binding contradicts selected look")
        if look and entity:
            looks[look] = entity
    for shot in board.get("shots", []):
        if "visible_cast" not in shot:
            continue
        visible = {c["entity_id"] for c in shot["visible_cast"]}
        for action in shot.get("performance_beats", []):
            look = action.get("actor_look_id")
            if look in looks and looks[look] not in visible:
                yield dict(status="block", unit=shot["unit_id"], look=look,
                           reason="Action assigned to a character outside this shot's visible cast")


def material(event):
    row = event["data"]["native"]
    selected = row.get("selected")
    record = row.get("records", {}).get(selected, {})
    verdict = record.get("review") or {}
    if isinstance(verdict, dict) and verdict.get("is_acceptable") is False:
        if row.get("selection_reason") != "usable_after_comparison":
            yield dict(status="block", reason="Selected frame failed its own image review")
    if row.get("selection_reason") == "best_available_with_issues":
        yield dict(status="review", reason="Image comparison reports unresolved issues")


def assess(store, seq, checks):
    from longvideoharness.repair.attribution.gate_evidence import localize

    event = store.get(seq)
    kind = event["kind"]
    issues = []
    inspected = bool(checks)
    if kind in ("storyboard_reviewed", "storyboard_input", "storyboard_saved"):
        inspected = True
        issues.extend(storyboard(event, store))
    elif kind == "material" and "native" in event["data"]:
        row = event["data"]["native"]
        selected = row.get("records", {}).get(row.get("selected"), {})
        inspected = inspected or bool(selected.get("review") or row.get("selection_reason"))
        issues.extend(material(event))
    elif kind == "submission_check":
        inspected = True
        data = event["data"]
        if data["expected"] != data["actual"]:
            issues.append(dict(status="block", source=event["inputs"][0],
                               reason="Submitted image slots differ from the pinned context"))
        if data["missing"]:
            issues.append(dict(status="review", source=event["inputs"][0],
                               reason="Some injected text was absent after prompt rewriting"))
    issues.extend(Hooks(checks).inspect(event))
    blocked = any(f["status"] == "block" for f in issues)
    status = "passed" if inspected else "not_checked"
    if issues:
        status = "blocked" if blocked else "review"
    result = dict(artifact=seq, stage=kind, status=status, findings=issues)
    gate = store.record("stage_gate", str(seq), result, inputs=[seq])
    if blocked:
        result["repairs"] = localize(store, event, gate, issues)
    return dict(result, seq=gate)
