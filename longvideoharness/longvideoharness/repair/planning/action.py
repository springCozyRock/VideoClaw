"""Choose an information-gathering action before spending a delivery repair slot."""
from longvideoharness.prompts import read_prompt
from math import isfinite
from pathlib import Path

from longvideoharness.memory.l1_context.reference_selection import fingerprint
from longvideoharness.repair.detection.media import timeline, evidence, render
from longvideoharness.memory.l4_transcripts.store import encode


def next_action(issue):
    """Old reviews with cited conflicts still enter the full attribution check."""
    decision=issue.get("decision")
    if decision is None:
        if issue.get("status")=="conflict" and issue.get("frame_ids"):
            return {"action":"attribute","reason":"Versioned conflict needs diagnosis"}
        return {"action":"keep","reason":"No identified conflict"}
    if not isinstance(decision,dict) or not isinstance(decision.get("reason"),str) or not decision["reason"].strip():
        return {"action":"keep","reason":"Incomplete decision"}
    if decision.get("action")=="inspect" and issue.get("status") in ("conflict","unclear"):
        if (decision.get("boundary") in ("previous","next")
                and all(isinstance(decision.get(k),str) and decision[k].strip() for k in ("abandon_if","question","possible_change"))):
            return decision
    if decision.get("action")=="attribute" and issue.get("status")=="conflict" and issue.get("frame_ids"):
        return decision
    return {"action":"keep","reason":decision["reason"]}


def inspect_boundary(store,review,target,decision,clip,neighbor,judge):
    if (not neighbor or neighbor["id"]==clip["id"]
            or clip.get("episode",1)!=neighbor.get("episode",1)
            or clip.get("index") is None or neighbor.get("index") is None
            or int(neighbor["index"])-int(clip["index"])!=(-1 if decision["boundary"]=="previous" else 1)):
        return {"status":"unknown","reason":"Adjacent selected clip unavailable"},[]
    rows=[]
    paths=[]
    ordered=[neighbor,clip] if decision["boundary"]=="previous" else [clip,neighbor]
    for pos,member in enumerate(ordered):
        path=Path(member.get("selected") or "")
        if not path.is_file():
            return {"status":"unknown","reason":"Selected boundary media unavailable"},[]
        version=store.latest("clip_version",str(path)) or store.latest("clip_version",str(path.resolve()))
        if version is None or Path(store.get(version)["data"].get("media","")).resolve()!=path.resolve():
            return {"status":"unknown","reason":"Selected clip has no matching version"},[]
        if member is clip and version not in store.get(review)["inputs"]:
            return {"status":"unknown","reason":"Review targets a different clip version"},[]
        t=timeline(path,store.path.parent/"cue-video",version)
        duration=t["duration"]
        if not isfinite(duration) or duration<=0:
            return {"status":"unknown","reason":"Invalid clip duration"},[]
        start,end=(max(0,duration-4),duration) if pos==0 else (0,min(4,duration))
        parts,why=evidence([dict(id=member["id"],start=0,end=duration,timeline=t)],
                           "av" if t["has_audio"] else "video",start,end)
        if why:
            return {"status":"unknown","reason":why},[]
        rows.extend(parts)
    key=fingerprint(["boundary-decision-v1",review,target,decision,[(r["id"],r["seq"],r["sha256"]) for r in rows]])
    saved=store.latest("film_boundary_check",key)
    if saved:
        return store.get(saved)["data"],rows
    for r in rows:
        paths.append(render(r["window"]))
    spec=dict(target_segment=clip["id"],boundary=decision["boundary"],requirement=target["requirement"],question=decision["question"],possible_change=decision["possible_change"],abandon_if=decision["abandon_if"],
              windows=[dict(id=r["id"],seconds=r["local_end"],audio=r["original_has_audio"]) for r in rows])
    result=judge(read_prompt("repair", "action_inspect_boundary_request", context=encode(spec)),paths)
    ev=result.get("evidence",[]) if isinstance(result,dict) else []
    bounds={r["id"]:r["local_end"] for r in rows}
    valid=isinstance(ev,list) and all(isinstance(e,dict) and isinstance(e.get("id"),str) and e["id"] in bounds
        and type(e.get("second")) in (int,float) and 0<=e["second"]<=bounds[e["id"]]
        and isinstance(e.get("fact"),str) and e["fact"].strip() for e in ev)
    if not (isinstance(result,dict) and result.get("status") in ("supported","withdraw","unknown") and
            isinstance(result.get("reason"),str) and result["reason"].strip() and valid and
            (result["status"]=="unknown" or {e["id"] for e in ev}==set(bounds))):
        result=dict(status="unknown",reason="Unverified boundary evidence")
    store.record("film_boundary_check",key,result,inputs=[review,*[r["seq"] for r in rows]])
    return result,rows
