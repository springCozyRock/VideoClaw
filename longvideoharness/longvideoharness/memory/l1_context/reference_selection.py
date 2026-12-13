"""Adaptive visual memory. Provider functions are injected by the host adapter."""
from hashlib import sha256
from json import JSONDecodeError
from pathlib import Path

from longvideoharness.memory.l4_transcripts.store import encode

POLICY = "setting-material-v2"


def fingerprint(value):
    return sha256(encode(value).encode()).hexdigest()


class UnverifiedSceneEvidence(ValueError):
    """The extractor could not cite a usable source after its bounded attempts."""


def prepare_scene(store, scene, look, sources, extract, model, parents=(), visuals=None):
    """Mark one persistent, visually verifiable requirement before generation."""
    key = f"{scene}/{look}"
    source = store.record("scene_sources", key, sources, inputs=parents)
    inputs = [source]
    if visuals is not None:
        inputs.append(store.record("scene_shot_visuals", key, visuals))
    cache = store.latest("note", "anticipation/"+key)
    if cache:
        old = store.get(cache)
        if old["inputs"] == inputs and old["data"]["model"] == model and old["data"]["policy"] == POLICY and old["data"].get("visibility_status") != "incomplete":
            return cache
    for _ in range(2):
        try:
            result = extract(sources)
        except JSONDecodeError:
            continue
        if not isinstance(result, dict):
            continue
        unit, quote = result.get("unit"), result.get("quote")
        if unit is None and quote is None and "unit" in result and "quote" in result:
            quote = ""
            break
        if isinstance(quote,str) and quote.strip():
            matches = [k for k,text in sources.items() if quote in text]
            if unit in matches:
                break
            if len(matches)==1:
                unit = matches[0]
                break
    else:
        raise UnverifiedSceneEvidence("Anticipation needs an exact quote from an identified source unit")
    visibility = {}
    for row in result.get("visible_units") or []:
        if isinstance(row, dict):
            target, evidence = row.get("unit"), row.get("evidence")
            if (isinstance(target,str) and isinstance(evidence,str) and evidence.strip()
                    and visuals and evidence in visuals.get(target, "")):
                visibility[target] = evidence
    scope = {"visible_units": visibility} if "visible_units" in result else {}
    if result.get("visibility_status")=="incomplete":
        scope["visibility_status"]="incomplete"
    return store.record("note", "anticipation/"+key,
        dict(task="adaptive_reference", summary=quote, unit=unit, model=model, policy=POLICY, **scope),
        inputs=inputs, entities=[look])


def applies_to_segment(note, segment):
    units = {segment["segment_id"] + "/" + shot["unit_id"] for shot in segment.get("shots", [])}
    if "visible_units" in note:
        return bool(units.intersection(note["visible_units"]))
    # Old notes contain a source anchor but no cross-shot visibility assessment.
    return note.get("unit") in units


def assessment(store, candidate, note, inspect, model, protocol=POLICY):
    path = store.get(candidate)["data"]["media"]
    quote = store.get(note)["data"]["summary"]
    key = fingerprint([candidate, note, model, protocol])
    cached = store.latest("reference_check", key)
    if cached:
        return cached
    answer = inspect(path, quote)
    if answer.get("status") not in ("match", "conflict", "unclear") or not isinstance(answer.get("observation"),str):
        raise ValueError("Invalid reference assessment")
    return store.record("reference_check", key, dict(answer,model=model,policy=protocol), inputs=[candidate,note])


def decide(store, segment, board, slots, notes, inspect, model, protocol=POLICY):
    """Slots contain every eligible version. Only this function selects attachments."""
    choices, checks, missing, constraints, views = [], [], [], [], []
    for slot in slots:
        look = slot["look"]
        scope = f"{segment['scene_id']}/{look}"
        note = notes.get(look)
        quote = store.get(note)["data"]["summary"] if note else ""
        lesson = store.latest("note", "experience/"+scope)
        learned = None
        if lesson and note:
            learned = store.get(lesson)["data"]
            if learned.get("status") != "supported" or learned.get("note") != note:
                learned = None
        if not learned and note:
            image_lesson = store.latest("note", "input_experience/"+scope)
            if image_lesson:
                evidence = store.get(image_lesson)["data"]
                if evidence["note"] == note and evidence["status"] == "supported" and (
                        not lesson or image_lesson > lesson):
                    learned, lesson = evidence, image_lesson
        candidates = slot["candidates"]
        parents = [board,*candidates,*slot.get("origins",[])] + ([note] if note else []) + ([lesson] if learned else [])
        view = store.record("representation", segment["segment_id"]+"/"+look,
            dict(scene=segment["scene_id"],look=look,candidates=candidates,requirement=quote),
            inputs=parents, entities=[look])
        views.append(view)
        chosen = None
        selection_order = sorted(candidates, key=lambda c: c != learned["candidate"]) if learned else candidates
        for candidate in selection_order:
            if quote:
                check = assessment(store,candidate,note,inspect,model,protocol)
                checks.append(check)
                if store.get(check)["data"]["status"] != "match":
                    continue
            chosen = candidate
            break
        if chosen is None:
            missing.append(dict(look=look,requirement=quote,action="supply_reference_version"))
        else:
            path = store.get(chosen)["data"]["path"]
            choices.append(dict(slot=slot["id"],look=look,candidate=chosen,path=path))
            if quote:
                constraints.append(quote)
            if learned and chosen == learned["candidate"]:
                constraints.append(f"Image {len(choices)}: " + learned["summary"][:450])
    data = dict(ready=not missing,choices=choices,missing=missing,text=list(dict.fromkeys(constraints)))
    seq = store.record("injected_context",segment["segment_id"],data,inputs=[*views,*checks])
    return dict(data,seq=seq)


def candidate_version(store, root, look, path):
    media = (Path(root)/path).resolve()
    digest = sha256(media.read_bytes()).hexdigest()
    return store.record("reference_version",look+"/"+digest,dict(path=str(path),media=str(media),sha256=digest),entities=[look])
