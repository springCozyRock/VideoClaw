"""One read cutoff, per-shot intent, one ordered set of video references."""
from collections import Counter, defaultdict
import re
from hashlib import sha256
from pathlib import Path

from ..l3_representations.visual_memory import views
from ..l3_representations.world_state import events, looks, state


def _openings(rows, segment, assets):
    first = segment["shots"][0]
    entities = {c["entity_id"] for c in first.get("visible_cast", [])}
    # Legacy names are also used by the spatial observer.
    if "visible_cast" not in first:
        entities.update(n for n in segment.get("characters", []) if isinstance(n, str))
        for asset in assets.values():
            d = asset["data"]
            name = d.get("native", {}).get("name", "").split("·")[0].strip()
            if d["group"] == "characters" and name in entities:
                entities.add(d["entity"])
    people = set(entities)
    for binding in segment["visual_plan"].get("sources", []):
        asset = assets.get(binding["look_id"])
        if asset and asset["data"]["group"] == "props":
            entities.update((asset["key"], asset["data"]["entity"]))
    previous, opening, parents, gaps = {}, [], [], []
    position = [segment["episode_number"], segment["segment_number"], 1]
    # One role expansion. A newly received prop can matter even without its own image slot.
    handovers = events.select(rows, position=position, action="transfer",
                              continuity_id=segment.get("continuity_id"))
    received = {event["roles"]["object"] for event in handovers
                if event["state"] == "observed" and event["roles"]["receiver"] in people}
    for entity in sorted(entities | received):
        result = state.resolve(rows, entity=entity, fields=("look_id", "blocking", "interaction", "holder"),
                               position=position, scene=segment["scene_id"],
                               continuity_id=segment.get("continuity_id"))
        conflicts = {g["field"] for g in result["gaps"] if g["reason"] == "plan_conflict"}
        gaps.extend(dict(g, entity=entity) for g in result["gaps"] if g["reason"] != "missing")
        for field, fact in result["fields"].items():
            if field in conflicts or fact["state"] != "observed":
                continue
            if field == "blocking" and re.search(
                    r"screen[- ]?(?:left|right)|(?:left|right)(?: side)? of (?:the )?(?:frame|screen)|画面[的]?([左右])",
                    str(fact["value"]), re.I):
                gaps.append(dict(reason="screen_relative", field=field, entity=entity))
                continue
            if entity not in entities and (field != "holder" or fact["value"] not in people):
                continue
            parents.append(fact["seq"])
            if field == "look_id":
                previous[entity] = fact["value"]
            elif field == "holder":
                opening.append(f"At opening, {entity} is held by {fact['value']}.")
            else:
                opening.append("Opening only: " + str(fact["value"]))
    return previous, opening, parents, gaps


def _available(asset):
    data = asset["data"]
    native = data.get("native", {})
    choice = native.get("records", {}).get(native.get("selected"), {}) or {}
    return (data.get("media") and Path(data["media"]).is_file()
            and (choice.get("review") or {}).get("is_acceptable") is not False
            and native.get("selection_reason") != "best_available_with_issues")


def compile_segment(store, *, segment, materials, task="shot_video", media_slots=3,
                    budget=1500, as_of=None, dependency=None, eligible=None, image_label="Image "):
    """Do not start any generator. Native slots remain a fixed prefix, even at capacity."""
    if any(type(v) is not int or v < 0 for v in (budget, media_slots)):
        raise ValueError("Invalid context budget")
    cutoff, rows = events.snapshot(store, as_of)
    assets = {r["key"]: r for r in rows if r["kind"] == "asset"}
    key = segment["segment_id"]
    previous, opening, parents, gaps = _openings(rows, segment, assets)
    if dependency:
        gaps.append(dict(reason=dependency, field="opening"))
    if segment.get("time_jump") or segment.get("continuity_break"):
        previous, opening, parents = {}, [], []
    shots = looks.timeline(segment, assets, previous)
    numbers = {s["unit_id"]: s.get("shot_number", i) for i, s in enumerate(segment["shots"], 1)}

    def timing(units):
        return ("Shot " if len(units) == 1 else "Shots ") + ", ".join(str(numbers[u]) for u in units)

    by_look = defaultdict(list)
    for unit, cast in shots.items():
        for actor, look in cast.items():
            if look:
                by_look[look].append(unit)
            else:
                gaps.append(dict(reason="ambiguous_look", unit=unit, entity=actor))
    multi = segment["generation_mode"] == "multiref2v"
    bindings = [m.get("brief", {}).get("look_id") for m in materials]
    additions = []
    lines = []
    role_slots, text_only = [], []

    def attach(look, path, purpose, seq):
        if look in bindings:
            return
        if not multi or len(bindings) >= media_slots:
            gaps.append(dict(reason="media_slots", look=look))
        elif not path or (eligible and not eligible(path)):
            gaps.append(dict(reason="unavailable_reference", look=look))
        else:
            additions.append(dict(look_id=look, media=path, purpose=purpose, source=seq,
                                  digest=sha256(Path(path).read_bytes()).hexdigest()))
            bindings.append(look)
            parents.append(seq)

    for look, units in by_look.items():
        asset = assets[look]
        if look not in bindings:
            attach(look, asset["data"]["media"] if _available(asset) else None,
                   f"Appearance of {asset['data']['entity']} only for {timing(units)}.", asset["seq"])

    # Only a concrete camera request can introduce an extra scene image.
    for shot in segment["shots"]:
        view = shot.get("viewpoint")
        scale = shot.get("shot_scale") or shot.get("shot_type")
        if not view or not scale:
            continue
        found = views.candidates(rows, scene=segment["scene_id"],
            position=[segment["episode_number"], segment["segment_number"], 1],
            viewpoint=view, shot_scale=scale, landmarks=shot.get("landmarks", ()),
            looks=shots[shot["unit_id"]].values(), continuity_id=segment.get("continuity_id"))
        if not found:
            gaps.append(dict(reason="missing_view", unit=shot["unit_id"], viewpoint=view, scale=scale))
            continue
        purpose = f"Shot {numbers[shot['unit_id']]}: {view}, {scale}. Preserve layout."
        for match in found:
            if not match["crop"] and any(m.get("selected") == match["media"] for m in materials):
                parents.append(match["seq"])
                break
            look = f"view_{match['seq']}_{'crop' if match['crop'] else 'full'}"
            existing = next((item for item in additions if item["look_id"] == look), None)
            if existing:
                existing["purpose"] += " " + purpose
                break
            if not multi or len(bindings) >= media_slots:
                gaps.append(dict(reason="media_slots", unit=shot["unit_id"]))
                break
            try:
                path = views.materialize(match, store.path.parent)
            except (ValueError, OSError, ImportError):
                continue
            attach(look, path, purpose, match["seq"])
            break
        else:
            gaps.append(dict(reason="unavailable_view", unit=shot["unit_id"]))

    def include(text, **where):
        if sum(len(t) + 1 for t in lines) + len(text) > budget:
            gaps.append(dict(reason="text_budget", **where))
            return False
        lines.append(text)
        return True

    # Prefer shot-local bindings over repeating long static descriptions.
    for text in dict.fromkeys(opening):
        include(text, field="opening")
    look_counts = Counter(assets[k]["data"]["entity"] for k in by_look)
    explicit = any("visible_cast" in shot for shot in segment["shots"])
    for i, look in enumerate(bindings, 1):
        if look not in assets or not multi:
            continue
        data = assets[look]["data"]
        if data.get("group") != "characters":
            continue
        units = by_look.get(look, [])
        scoped = units and (explicit or look_counts[data["entity"]] > 1)
        scope = f" only for {timing(units)}" if scoped else ""
        native = data.get("native", {})
        label = native.get("name") or data["entity"]
        exact = i > len(materials) or materials[i-1].get("selected") == data["media"]
        if not exact:
            gaps.append(dict(reason="variant_reference", look=look, index=i))
            label = data["entity"]
        if include(f"{image_label}{i}: {label} ({look}){scope}.", look=look):
            parents.append(assets[look]["seq"])
            role_slots.append(dict(index=i, look_id=look, units=units))
    for look, units in by_look.items():
        if multi and look in bindings:
            continue
        data = assets[look]["data"]
        label = data["native"].get("name") or data["entity"]
        summary = data.get("summary") or ""
        description = summary if len(summary) <= 140 else summary[:140].rsplit(" ", 1)[0] + "…"
        line = f"{timing(units)} only: {label} ({look}). {description}".strip()
        if include(line, look=look):
            parents.append(assets[look]["seq"])
            text_only.append(dict(look_id=look, units=units))
    boards = [r["seq"] for r in rows if r["kind"] in events.BOARDS and r["key"] == key
              and r["data"] == segment]
    intent = store.record("shot_intent", key, segment, inputs=boards)
    refs = list(dict.fromkeys([intent, *parents]))
    data = dict(task=task, shots=shots, role_slots=role_slots, additions=additions, constraints=lines,
                text_only=text_only,
                gaps=gaps, as_of=cutoff, budget=budget, media_slots=media_slots)
    seq = store.record("shot_context", key, data, inputs=refs)
    return dict(data, seq=seq)
