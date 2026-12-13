"""Read immutable event snapshots and project verified production history for a selected cut."""
from collections import defaultdict
from functools import lru_cache
from longvideoharness.memory.l4_transcripts.store import unpack
from longvideoharness.memory.l1_context.reference_selection import fingerprint
from longvideoharness.repair.detection.native import digest


class Events:
    def __init__(self, store):
        self.path = str(store.path.resolve())
        with store.connect() as db:
            rows = db.execute("SELECT * FROM events ORDER BY seq")
            self.by_id = {r["seq"]:unpack(r) for r in rows}
        self.kinds = defaultdict(list)
        for event in self.by_id.values():
            self.kinds[event["kind"]].append(event)
        self.lineage = lru_cache(maxsize=None)(self._lineage)

    def _lineage(self, seq):
        seen, stack = set(), [seq]
        while stack:
            n = stack.pop()
            if n not in seen:
                seen.add(n)
                stack.extend(self.by_id[n]["inputs"])
        return seen


def source_segments(log, episode):
    scopes = defaultdict(set)
    originals = {}
    if episode["kind"]=="external_episode":
        for event in log.by_id.values():
            if episode["seq"] in event["inputs"] and event["kind"].startswith("external_"):
                bits = event["key"].split("/",1)
                if len(bits)==2:
                    sid = bits[1].rsplit("/",1)[0] if event["kind"]=="external_attachment" else bits[1]
                    scopes[event["seq"]].add(sid)
        return scopes, originals
    for clip in episode["inputs"]:
        parents = log.lineage(clip)
        reqs = [e for e in log.kinds["submitted_request"]+log.kinds["video_attempt"] if e["seq"] in parents]
        if not reqs:
            continue
        req = max(reqs,key=lambda e:e["seq"])
        boards = [log.by_id[n] for n in log.lineage(req["seq"]) if log.by_id[n]["kind"] in
                  ("storyboard_saved","storyboard_input","storyboard_reviewed")]
        if not boards:
            continue
        board = max(boards,key=lambda e:e["seq"])
        sid = board["key"]
        originals[sid] = board,req
        for n in parents:
            scopes[n].add(sid)
    return scopes, originals


def submissions(prod, decision, sid, predicate):
    records = []
    for attempt in prod.kinds["video_attempt"]:
        if decision["seq"] not in prod.lineage(attempt["seq"]) or not predicate(attempt["data"]):
            continue
        receipts = [r for r in prod.kinds["video_accepted"] if attempt["seq"] in r["inputs"]]
        results = [r for r in prod.kinds["video_result"] if r["key"]==sid and attempt["seq"] in prod.lineage(r["seq"])]
        records.append(dict(segment=sid,attempt=attempt["seq"],receipts=[r["seq"] for r in receipts],
                results=[r["seq"] for r in results],prompt=attempt["data"]["prompt"],
                attachments=attempt["data"].get("reference_image_paths") or [],
                status="rendered" if results else "accepted" if receipts else "attempt_only"))
    return records


def reviews(prod, parent, attempts, look, requirement):
    result_ids = {seq for a in attempts for seq in a["results"]}
    out = []
    for event in prod.kinds["cue_output_review"]:
        if parent not in event["inputs"] or not result_ids.intersection(prod.lineage(event["seq"])):
            continue
        targets = {t["id"] for t in event["data"]["targets"] if t["scope"]==look and t["requirement"]==requirement}
        for r in event["data"]["results"]:
            if r["id"] in targets:
                out.append(dict(event=event["seq"],verdict=r,frames=[f for f in event["data"]["frames"] if f["id"] in r["frame_ids"]]))
    return out


def production_targets(log, episode, originals, prod):
    """Cross-store candidates require the same script plus the actual old field or reference version."""
    selected = log.lineage(episode["seq"])
    scripts = {digest(e["data"]) for e in log.kinds["script"] if e["seq"] in selected}
    # Historical replay stores script separately from board ancestry.
    if not scripts and len(log.kinds["script"])==1:
        scripts = {digest(log.kinds["script"][0]["data"])}
    if not originals or not prod.kinds["script"]:
        return {}
    if not scripts.intersection(digest(e["data"]) for e in prod.kinds["script"]):
        if prod.path != log.path:
            raise ValueError("Production session has a different source script")
        return {}
    targets = {}
    for patch in prod.kinds["cue_text_patch"]:
        sid = patch["data"]["segment"]
        if sid not in originals:
            continue
        board,req = originals[sid]
        for e in patch["data"]["edits"]:
            shot = next((s for s in board["data"]["shots"] if s["unit_id"]==e["unit"]),None)
            before,after = e["before"],e["after"]
            if not shot or before not in shot["content"] or before not in req["data"].get("prompt",""):
                continue
            if not any(b["look_id"]==e["look"] for b in board["data"]["visual_plan"]["sources"]):
                continue
            ready = [prod.by_id[n]["data"] for n in prod.lineage(patch["seq"])
                     if prod.by_id[n]["kind"]=="cue_artifact_ready"]
            if not any(isinstance(r,list) and r and isinstance(r[-1],dict)
                       and any(s.get("unit_id")==e["unit"] and s.get("source_text")==shot.get("source_text")
                               and s.get("content")==shot["content"] for s in r[-1].get("shots",[]))
                       for r in ready):
                continue
            field = f"shots[{board['data']['shots'].index(shot)}].content"
            key = digest([sid,field,e["look"],before,e["evidence"]])
            target = targets.setdefault(key,dict(field=field,scope=[sid],look=e["look"],originals=[dict(segment=sid,board=board["seq"],
                request=req["seq"],field=field,source=shot.get("source_text"),before=before)],requirement=e["evidence"],history=[]))
            attempts = []
            for dec in prod.kinds["injected_context"]:
                if dec["key"]!=sid or dec["seq"]<patch["seq"]: continue
                boards = [prod.by_id[n] for n in prod.lineage(dec["seq"]) if prod.by_id[n]["kind"].startswith("storyboard_")]
                if any(fingerprint(b["data"])==patch["key"] for b in boards):
                    attempts.extend(submissions(prod,dec,sid,lambda d: after in d["prompt"] and before not in d["prompt"]))
            target["history"].append(dict(action="replace_text",event=patch["seq"],before=before,after=after,reason=e["reason"],
                        submissions=attempts,output_reviews=reviews(prod,patch["seq"],attempts,e["look"],e["evidence"])))
    for finished in prod.kinds["cue_finished"]:
        d = finished["data"]
        if not d.get("command"): continue
        cmd = prod.by_id[d["command"]]
        src = prod.by_id[cmd["data"]["source"]]
        look = src["entities"][0]
        requirement = cmd["data"]["requirement"]
        check = prod.by_id[cmd["inputs"][0]]
        note = prod.by_id[check["inputs"][1]]
        scene_sources = prod.by_id[note["inputs"][0]]
        unit = note["data"].get("unit","")
        scene_unit = scene_sources["data"].get(unit)
        grounded = any(f"{sid}/{s['unit_id']}"==unit and s.get("source_text")==scene_unit
                       for sid,(board,_) in originals.items() for s in board["data"]["shots"])
        if not grounded or not scene_unit or requirement not in scene_unit: continue
        matches = []
        for sid,(board,req) in originals.items():
            media = req["data"].get("params",req["data"]).get("reference_image_paths") or []
            bindings = board["data"]["visual_plan"]["sources"]
            if scene_sources["key"]!=board["data"]["scene_id"]+"/"+look: continue
            for i,(p,b) in enumerate(zip(media,bindings)):
                if p!=src["data"]["path"] or b["look_id"]!=look: continue
                # Verify historical image bytes using the hash already captured by discovery.
                matching = any(row.get("sha256")==src["data"]["sha256"] and row["id"]==f"{sid}-attachment-{i+1}"
                       for ev in log.kinds["diagnostic_scan"] for row in ev["data"]["items"]
                       if row["seq"] in log.lineage(req["seq"]))
                if matching:
                    matches.append(dict(segment=sid,board=board["seq"],request=req["seq"],field=f"reference_image_paths[{i}]",
                                        before=p,sha256=src["data"]["sha256"]))
        if not matches: continue
        key = digest([scene_sources["key"],look,requirement,src["data"]["sha256"]])
        target = targets.setdefault(key,dict(field="reference_image_paths",scope=[m["segment"] for m in matches],look=look,
                    originals=matches,requirement=requirement,source_unit=unit,source_quote=requirement,history=[]))
        attempts,blocked = [],[]
        for dec in prod.kinds["injected_context"]:
            sid = dec["key"]
            if sid not in target["scope"]: continue
            if d.get("path") and any(c["look"]==look and c["path"]==d["path"] for c in dec["data"]["choices"]):
                attempts.extend(submissions(prod,dec,sid,lambda v:d["path"] in (v.get("reference_image_paths") or [])))
            if d["status"]=="unresolved" and set(cmd["inputs"])<=set(dec["inputs"]) and any(
                    m["look"]==look and m["requirement"]==requirement for m in dec["data"]["missing"]):
                blocked.append(dict(segment=sid,decision=dec["seq"]))
        checks=[dict(event=n,**{k:prod.by_id[n]["data"].get(k) for k in ("status","observation")}) for n in d["checks"]]
        final_check=prod.by_id[d["checks"][-1]]
        candidate=prod.by_id[final_check["inputs"][0]]["data"] if d["checks"][-1] not in cmd["inputs"] else {}
        target["history"].append(dict(event=cmd["seq"],action="edit_reference",result=finished["seq"],prompt=cmd["data"]["prompt"],
            checks=checks,candidate=candidate,paired_review=prod.by_id[d["paired_review"]]["data"] if d.get("paired_review") else None,
            blocked=blocked,submissions=attempts,output_reviews=reviews(prod,finished["seq"],attempts,look,requirement)))
    return targets
