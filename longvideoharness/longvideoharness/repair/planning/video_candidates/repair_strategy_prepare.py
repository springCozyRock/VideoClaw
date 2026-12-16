"""Build an executable repair strategy and the text or media it changes."""
import re
from copy import deepcopy
from pathlib import Path

from longvideoharness.adapters.production import production_host
from longvideoharness.memory.l1_context.reference_selection import fingerprint
from longvideoharness.prompts import read_prompt
from longvideoharness.repair.detection.native import filehash
from longvideoharness.repair.attribution.clip_evidence import live_strategy
from longvideoharness.repair.planning.plan import steps
from longvideoharness.memory.l4_transcripts.store import encode


def original_request(store,version,native):
    from longvideoharness.repair.verification.cut_observation import submitted_request
    try:
        rid=submitted_request(store,version)
    except ValueError:
        return None
    event=store.get(rid)
    if event["kind"]!="video_attempt": return None
    params=dict(event["data"])
    prompt=params.pop("prompt",None)
    params.pop("save_path",None)
    if not prompt or params.get("seed") not in (None,-1): return None
    snapshot=store.latest("submitted_media_snapshot",str(rid))
    try:
        current=production_host().media_snapshot(params)
    except OSError:
        return None
    if current is None or (current or snapshot) and (
        not snapshot or store.get(snapshot)["data"]["hashes"]!=current):
        return None
    return dict(params=params,prompt=prompt)


def editable(strategy,data):
    return bool(steps(strategy)) and all(
        e["target"]["field"]=="prompt" or re.fullmatch(r"shots\[unit_id=[^\]]+\]\.content",e["target"]["field"])
        or data.get("image_it2i_model") and re.fullmatch(r"reference_image_paths\[\d+\]",e["target"]["field"])
        for e in steps(strategy))


def prepare_text(seg,native,strategy):
    """Apply version-bound replacements to a private board and its submitted text projection."""
    board=deepcopy(seg)
    original=native["submitted_prompt"]
    replacements=[]
    for edit in steps(strategy):
        t=edit["target"]
        if t.get("segment") and t["segment"]!=seg["segment_id"]:
            raise ValueError("Plan includes another segment; stage the complete affected set")
        field=t["field"]
        if field.startswith("reference_image_paths["): continue
        if field=="prompt" and "before" not in edit and "edits" not in strategy:
            return board,original+"\n<correction>"+encode(dict(change=edit["change"],fixed=strategy["fixed"]))+"</correction>"
        before,after=edit["before"],edit["after"]
        if field!="prompt":
            if seg.get("generation_mode","multiref2v")!="multiref2v":
                raise ValueError("Storyboard change needs fresh native keyframes before rendering")
            shot=next((r for r in board["shots"] if f'shots[unit_id={r["unit_id"]}].content'==field),None)
            if not shot or shot["content"].count(before)!=1:
                raise ValueError("Source storyboard no longer matches")
            shot["content"]=shot["content"].replace(before,after)
        if original.count(before)!=1:
            raise ValueError("Cannot uniquely project source edit into this submitted request")
        start=original.index(before)
        replacements.append((start,start+len(before),after))
    prompt=original
    end=len(original)
    for a,b,value in sorted(replacements,reverse=True):
        if b>end: raise ValueError("Conflicting text patches")
        prompt=prompt[:a]+value+prompt[b:]
        end=a
    return board,prompt


def prepare_media(store,command,native,strategy,data,path):
    from longvideoharness.repair.planning import video_candidates as api
    params=native["params"]
    for edit in steps(strategy):
        if edit["target"]["field"].startswith("reference_image_paths["):
            params=api.revised_reference(store,command,dict(native,params=params),dict(edit,fixed=strategy["fixed"]),data,path)
            if params is None: return None
    return params


def revised_reference(store,command,native,strategy,data,path):
    from longvideoharness.repair.planning import video_candidates as api
    """Only the fresh reservation may launch this edit. The edited attachment is verified before video submission."""
    index=int(strategy["target"]["field"].split("[")[1][:-1])
    original=native["params"]["reference_image_paths"][index]
    folder=Path(path).with_suffix(".refs")/str(index)
    folder.mkdir(parents=True,exist_ok=True)
    change=strategy["change"]
    from ..attempt_budget import reserve, close
    material = next((m for m in native.get("materials",[]) if m.get("selected")==original),{})
    brief = material.get("brief") or {}
    target = (brief.get("look_id") if isinstance(brief,dict) else None) or material.get("id")
    if not target:
        target = "reference/" + filehash(original)
    op = f"edit/{command}/{index}"
    slot, fresh = reserve(store,"image",target,op,origin="edit_reference",limit=3,history=1,
                          change=fingerprint([filehash(original),change]),inputs=[command])
    render_key = f"{command}/{index}"
    if fresh:
        result=production_host().generate_image(
            prompt="Edit the requested property. Preserve other visible content. "+encode(
                dict(change=change,preserve=strategy["fixed"])),image_paths=[original],model=data["image_it2i_model"],
            save_dir=str(folder),session_id=data.get("session_id"),video_ratio=data.get("video_ratio","16:9"))
        if not result or not Path(result[0]).is_file():
            return None
        store.record("best3_reference_render",render_key,
                     dict(path=str(result[0]),sha256=filehash(result[0])),inputs=[slot])
    else:
        saved = store.latest("best3_reference_edit",render_key)
        if saved:
            edit = store.get(saved)["data"]
            if (not edit["accepted"] or filehash(original)!=edit["original_sha256"]
                    or filehash(edit["candidate"])!=edit["candidate_sha256"]):
                return None
            refs = list(native["params"]["reference_image_paths"])
            refs[index] = edit["candidate"]
            return dict(native["params"], reference_image_paths=refs)
        rendered = store.latest("best3_reference_render",render_key)
        if not rendered or store.get(rendered)["inputs"] != [slot]:
            return None
        recovered = store.get(rendered)["data"]
        result = [recovered["path"]]
        if not Path(result[0]).is_file() or filehash(result[0]) != recovered["sha256"]:
            return None
    close(store, slot, path=result[0])
    if data.get("non_graphic") and not production_host().allowed_reference(result[0],data): return None
    verdict=api.judge(read_prompt("repair", "video_choices_revised_reference_request", context=encode(dict(change=change,fixed=strategy["fixed"]))),[original,result[0]])
    accepted=verdict.get("improved") is True and verdict.get("preserved") is True and bool(verdict.get("reason"))
    store.record("best3_reference_edit",f"{command}/{index}",dict(original=original,candidate=result[0],
        original_sha256=filehash(original),candidate_sha256=filehash(result[0]),verdict=verdict,accepted=accepted),inputs=[command])
    if not accepted: return None
    refs=list(native["params"]["reference_image_paths"])
    refs[index]=result[0]
    return dict(native["params"],reference_image_paths=refs)
