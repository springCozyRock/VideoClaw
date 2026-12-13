"""Storyboard appearance text tickets and the patches applied before submission."""
import json
from copy import deepcopy

from longvideoharness.memory.l1_context.reference_selection import fingerprint
from longvideoharness.background_jobs import cue, ready_version
from longvideoharness.prompts import read_prompt
from longvideoharness.repair.detection.protocol import MODEL

TEXT = read_prompt("reference_checks", "cues_text")
VERIFY = read_prompt("reference_checks", "cues_verify")


def _items(answer, field):
    rows = answer.get(field) if isinstance(answer,dict) else answer
    if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
        raise ValueError(f"Expected {field} as an array of objects")
    return rows


def text_ticket(memory, seg, art):
    from longvideoharness.memory.l1_context import reference_checks as cues_api
    if not memory or seg["generation_mode"] != "multiref2v":
        return
    catalog = art.get("script_generation", {}).get("asset_catalog", {})
    characters = {a["id"]:a for a in art.get("character_design", {}).get("characters", [])}
    looks = {}
    for b in seg["visual_plan"]["sources"]:
        k = b["look_id"]
        a = characters.get(k) or catalog.get(k, {})
        if k in characters or a.get("group") == "characters":
            looks[k] = {f:a.get(f, "") for f in ("name","description","entity_id")}
            looks[k]["purpose"] = b.get("purpose","")
    if not looks:
        return
    shots = [{k:s.get(k) for k in ("unit_id","source_text","content","visible_cast")} for s in seg["shots"]]
    payload = dict(shots=shots, looks=looks)
    def propose(feedback):
        prompt = TEXT + "\n" + json.dumps(payload,ensure_ascii=False)
        if feedback:
            prompt += "\nRevise only unresolved conflicts using this review: " + json.dumps(feedback,ensure_ascii=False)
        edits = _items(cues_api.judge(prompt, []),"edits")
        accepted = []
        current = {s["unit_id"]:s for s in shots}
        for e in edits:
            shot,look = current.get(e.get("unit")), looks.get(e.get("look"))
            before,after,quote = e.get("before"),e.get("after"),e.get("evidence")
            if not shot or not look or not all(isinstance(v,str) and v.strip() for v in (before,after,quote)):
                continue
            if shot["visible_cast"] is not None and look["entity_id"] not in {c["entity_id"] for c in shot["visible_cast"]}:
                continue
            if shot["content"].count(before)==1 and before != after and any(quote in look[f] for f in ("purpose","description")):
                accepted.append(e)
        approved, reviews = [], []
        for e in accepted:
            evidence = {k:e[k] for k in ("unit","look","before","after","evidence")}
            evidence.update(shot=current[e["unit"]],bound=looks[e["look"]])
            review = cues_api.judge(VERIFY+"\n"+json.dumps(evidence,ensure_ascii=False),[])
            if not isinstance(review,dict) or review.get("verdict") not in ("conflict","compatible","unclear"):
                raise ValueError("Invalid appearance review verdict")
            reviews.append(review)
            if review["verdict"]=="conflict":
                approved.append(e)
        return dict(edits=approved,proposals=accepted,reviews=reviews)
    def check(key):
        best = dict(edits=[],proposals=[],reviews=[],variant="A")
        feedback = []
        variants=[best]
        for label in ("B","C"):
            round_key=key+"/"+label
            completed=memory.store.latest("cue_text_variant",round_key)
            if completed:
                trial=memory.store.get(completed)["data"]
            else:
                if memory.store.latest("cue_text_attempt",round_key):
                    break
                attempt=memory.store.record("cue_text_attempt",round_key,dict(variant=label),inputs=[memory.store.latest("cue_started",key)])
                trial=propose(feedback)
                trial["variant"]=label
                completed=memory.store.record("cue_text_variant",round_key,trial,inputs=[attempt])
            if not trial["proposals"]:
                break
            variants.append(trial)
            if trial["edits"]:
                if len(variants)==2 and len(trial["edits"])==len(trial["proposals"]):
                    best=trial
                else:
                    options={v["variant"]:v["edits"] for v in variants}
                    rank=cues_api.judge(read_prompt("reference_checks", "cues_check_request", context=json.dumps(dict(original=payload,options=options),ensure_ascii=False)),[])
                    winner=next((v for v in variants if v["variant"]==rank.get("best")),best)
                    if winner["variant"]=="A" or winner["edits"]:
                        best=winner
                    memory.store.record("cue_ranking",round_key,dict(rank,selected=best["variant"]),inputs=[completed])
                memory.store.record("cue_best",key,best,inputs=[completed])
            if best is trial and len(trial["edits"])==len(trial["proposals"]):
                break
            feedback = list(zip(trial["proposals"],trial["reviews"]))
        return best
    if memory.store.latest("cue_text_patch",fingerprint(seg)):
        return None
    return cue(memory.store,"appearance",["best3-v1",MODEL,TEXT,VERIFY,payload],check)


def apply_text(memory, seg, ticket):
    if not ticket:
        return seg, []
    result = ready_version(memory.store,ticket)
    edits = result["data"].get("edits",[]) if result else []
    if not edits:
        return seg, []

    fixed = deepcopy(seg)
    applied = []
    for e in edits:
        shot = next(s for s in fixed["shots"] if s["unit_id"] == e["unit"])
        if shot["content"].count(e["before"]) == 1:
            shot["content"] = shot["content"].replace(e["before"],e["after"],1)
            applied.append(e)
    if applied:
        scope = fingerprint(fixed)
        source = result["seq"]
        memory.store.record("cue_text_patch",scope,dict(segment=seg["segment_id"],edits=applied),inputs=[source])
    return fixed, applied

