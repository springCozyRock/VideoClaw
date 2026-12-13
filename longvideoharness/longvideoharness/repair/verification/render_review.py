from longvideoharness.prompts import read_prompt
import json
from pathlib import Path
from longvideoharness.memory.l1_context.reference_selection import fingerprint
from longvideoharness.background_jobs import ready_version, cue
from longvideoharness.repair.detection.protocol import MODEL
from longvideoharness.repair.attribution.provider import judge

OUTCOME = read_prompt("verification", "render_review_outcome")

def review_render(memory, segment, clip_version, edits, reference_jobs, decision, *, repaired_requirements=()):
    from longvideoharness.memory.l1_context.reference_checks import _items
    from longvideoharness.repair.detection.native import contact_sheet, filehash, frames
    store = memory.store
    patch = store.latest("cue_text_patch",fingerprint(segment))
    targets = []
    parents = [clip_version,decision["seq"]]
    if patch:
        parents.append(patch)
        edits = store.get(patch)["data"]["edits"]
    start = 0.
    intervals = {}
    for shot in segment["shots"]:
        end = start + float(shot["duration"])
        intervals[shot["unit_id"]] = [start,end]
        start = end
    for e in edits:
        targets.append(dict(id="t"+str(len(targets)),scope=e["look"],requirement=e["evidence"],
                            interval=intervals[e["unit"]]))
    choices = {c["slot"]:c for c in decision["choices"]}
    for slot,ticket in reference_jobs.items():
        observed = ready_version(store,ticket)
        if not observed:
            continue
        seq,d = observed["seq"],observed["data"]
        if d.get("status") in ("repaired","partial") and choices[slot]["path"]==d["path"]:
            edit = store.get(d["command"])["data"]
            targets.append(dict(id="t"+str(len(targets)),scope=choices[slot]["look"],requirement=edit["requirement"]))
            parents.append(seq)
    for repair in repaired_requirements:
        targets.append(dict(id="t"+str(len(targets)),scope=repair["look"],requirement=repair["requirement"]))
    if not targets:
        return
    path = Path(store.get(clip_version)["data"]["media"])
    stat = path.stat()
    def observe(key):
        samples = frames(path,store.path.parent/"cue-frames")
        rows = [dict(id=f"{t:.3f}s",image=str(p),sha256=filehash(p)) for t,p in samples]
        sheets = [contact_sheet(rows[i:i+6]) for i in range(0,len(rows),6)]
        result = _items(judge(OUTCOME+"\n"+json.dumps(targets,ensure_ascii=False),sheets),"results")
        if sorted(r.get("id","") for r in result)!=sorted(t["id"] for t in targets):
            raise ValueError("Missing or duplicate output verdict")
        labels = {r["id"] for r in rows}
        for verdict in result:
            if verdict.get("decision") is None:
                verdict["decision"]=dict(action="keep",reason="No explicit intervention decision")
            cited = verdict.get("frame_ids")
            if verdict.get("status") not in ("match","conflict","unclear") or not isinstance(cited,list) or not set(cited)<=labels:
                raise ValueError("Invalid output evidence")
            if not cited:
                verdict["status"]="unclear"
        evidence = store.record("cue_output_review",key,dict(targets=targets,results=result,frames=rows,model=MODEL),inputs=parents)
        # A visible result in one clip is evidence only for this version, never a general causal rule.
        note = store.record("note","cue_outcome/"+key,dict(task="cue_outcome",scope="single_clip",
                    segment=segment["segment_id"],results=result,targets=targets),inputs=[evidence])
        return dict(note=note,review=evidence)
    return cue(store,"readout",[OUTCOME,MODEL,parents,targets,stat.st_size,stat.st_mtime_ns],observe)
