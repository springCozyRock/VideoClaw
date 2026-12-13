"""Build an executable repair strategy and the text or media it changes."""
import json
import re
from copy import deepcopy
from pathlib import Path

from longvideoharness.adaptive import fingerprint
from longvideoharness.diagnostics import read_prompt
from longvideoharness.diagnostics.detection.native import filehash
from longvideoharness.diagnostics.learning import experience as repair_experience
from longvideoharness.diagnostics.repair.plan import steps
from longvideoharness.transcripts import encode


def live_strategy(memory,seg,native,review,observed,target,*,boundary_rows=()):
    from longvideoharness.diagnostics.repair import video_choices as api
    from longvideoharness.diagnostics.diagnosis.review import recheck, decide
    from longvideoharness.diagnostics.detection.native import ancestors, item
    from longvideoharness.diagnostics.detection.references import bound_asset, reference_scope
    store=memory.store
    sid=seg["segment_id"]
    cited=next(r for r in observed["results"] if r["id"]==target["id"])
    labels=set(cited.get("frame_ids",[]))
    images=[dict(r,seq=review,role="output_frame",segment=sid) for r in observed.get("frames",[]) if r["id"] in labels]
    from longvideoharness.diagnostics.diagnosis.repair_context import source_context, previous_attempts, record_context, output_windows
    from longvideoharness.diagnostics.diagnosis.provider import measured_judge, ContextOverflow
    clip_versions=[seq for seq in store.get(review)["inputs"] if store.get(seq)["kind"]=="clip_version"]
    chain=list(ancestors(store,clip_versions[0])) if len(clip_versions)==1 else []
    originals, missing = source_context(chain,seg)
    expectation=item("requirement","review_requirement",review,text=target["requirement"],segment=sid)
    for label in sorted(labels):
        evidence=next((r for r in images if r["id"]==label),{})
        path=Path(evidence.get("image") or "")
        if (not path.is_file() or evidence.get("sha256") and filehash(path)!=evidence["sha256"]):
            missing.append("output_frame/"+label)
    question=dict(dimension=target.get("dimension","render_requirement"),
                  subject=target.get("scope"),observation=cited["observation"])
    windows=[]
    dimension=question["dimension"]
    if dimension=="render_requirement" or dimension.startswith(("V-D","V-E","V-F","MV-")):
        windows,absent=output_windows(store,review,sid,target.get("interval"))
        missing.extend(absent)
    if dimension.startswith("MV-") and not boundary_rows:
        missing.append("adjacent_selected_clip_for_cross_shot_comparison")
    boundary_ids={r["id"] for r in boundary_rows}
    intent=[expectation,*originals,*images,*(r for r in windows if r["id"] not in boundary_ids),*boundary_rows]
    from longvideoharness.learning import submitted_request
    request_seq=review
    if len(clip_versions)==1:
        try:
            request_seq=submitted_request(store,clip_versions[0])
            actual=store.get(request_seq)["data"]
            actual_params=actual.get("params",actual)
            if actual.get("prompt")!=native["submitted_prompt"]:
                missing.append("version_matched_submitted_text")
            for field in ("reference_image_paths","image_path","last_image_path","reference_audio_paths"):
                if actual_params.get(field)!=native["params"].get(field) and (actual_params.get(field) or native["params"].get(field)):
                    missing.append("version_matched_"+field)
        except (ValueError,KeyError):
            missing.append("submitted_request_version")
    else:
        missing.append("selected_clip_version")
    req=item("submitted","submitted_prompt",request_seq,text=native["submitted_prompt"],segment=sid)
    shots=[{k:v for k,v in shot.items() if k!="source_text"} for shot in seg.get("shots",[])]
    board_event=next((e for e in chain if e["kind"].startswith("storyboard_") and e["key"]==sid
                      and e["data"].get("shots")==seg.get("shots")),None)
    board=item("board","storyboard",board_event["seq"] if board_event else review,text=shots,segment=sid,
               basis="storyboard_version" if board_event else "reviewed_segment_snapshot")
    rows=[*intent,board,req]
    materials={Path(memory.media(m["selected"])).resolve():m for m in native.get("materials",[]) if m.get("selected")}
    for i,path in enumerate(native["params"].get("reference_image_paths") or []):
        path=memory.media(path)
        if not path or not Path(path).is_file():
            missing.append(f"submitted_attachment/{i}")
        else:
            material=materials.get(Path(path).resolve(),{})
            brief=material.get("brief")
            scope=reference_scope(material.get("role","attachment"),brief,
                                  asset=bound_asset(chain,brief),metadata=material)
            rows.append(item(f"ref-{i}","reference_image",request_seq,image=path,segment=sid,
                             slot=f"reference_image_paths[{i}]",brief=brief,reference_scope=scope))
    for field,role in (("image_path","first_frame"),("last_image_path","last_frame")):
        path=native["params"].get(field)
        if path:
            path=memory.media(path)
            if Path(path).is_file():
                rows.append(item(field,role,request_seq,image=path,segment=sid,
                                 slot=field,reference_scope=reference_scope(role,None)))
            else:
                missing.append("submitted_"+field)
    if native["params"].get("reference_audio_paths") or native["params"].get("first_clip_path"):
        missing.append("submitted_audio_or_video_reference_review")
    if not images and not boundary_rows:
        missing.append("cited_output_frames")
    if missing:
        strategy=dict(action="collect_evidence",reason="缺少可定位的原文、附件或画面证据",missing=missing)
        record_context(store,review,"incomplete",rows,missing)
        seq=store.record("best3_strategy",fingerprint([review,target]),
                         dict(target=target,decision=dict(strategy=strategy),items=rows),inputs=[review])
        return seq,dict(strategy,impact="unknown")
    history=previous_attempts(store,review,sid,target)
    context_question=dict(question,pre_repair_decision=True)
    if history:
        context_question["previous_attempts"]=history
        context_question["history_use"]="Previous attempts are hypotheses and outcomes, not original requirements or causal proof."
    try:
        # The visual comparison needs the selected references and their binding scope.
        # Derived board and request text are reserved for attribution.
        references = [row for row in rows if row["role"] in ("reference_image", "first_frame", "last_frame")]
        recheck_rows = [*intent, *references]
        record_context(store,review,"recheck",recheck_rows,[])
        verified=recheck(measured_judge(store,review,"recheck",api.judge),question,recheck_rows)
        record_context(store,review,"attribution",rows,[],history)
        def select_strategy(diagnosis, options, valid):
            return repair_experience.consult(store,review,seg,native,target,diagnosis,rows,options,valid,api.judge)
        verdict=decide(measured_judge(store,review,"attribution",api.judge),context_question,verified,rows,
                       retry_eligible=native["params"].get("seed") in (None,-1), select_strategy=select_strategy)
    except ContextOverflow as exc:
        record_context(store,review,"incomplete",rows,["context_budget"],history)
        verdict=dict(review=dict(impact="unknown"), strategy=dict(action="collect_evidence",reason=str(exc)))
    seq=store.record("best3_strategy",fingerprint([review,target]),dict(target=target,decision=verdict,items=rows),inputs=[review])
    return seq,dict(verdict["strategy"],impact=verdict["review"].get("impact","unknown"))


def original_request(store,version,native):
    from core.harness_hooks import media_snapshot
    from longvideoharness.learning import submitted_request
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
        current=media_snapshot(params)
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
    from longvideoharness.diagnostics.repair import video_choices as api
    params=native["params"]
    for edit in steps(strategy):
        if edit["target"]["field"].startswith("reference_image_paths["):
            params=api.revised_reference(store,command,dict(native,params=params),dict(edit,fixed=strategy["fixed"]),data,path)
            if params is None: return None
    return params


def revised_reference(store,command,native,strategy,data,path):
    from longvideoharness.diagnostics.repair import video_choices as api
    """Only the fresh reservation may launch this edit. The edited attachment is verified before video submission."""
    from models.image_client import ImageClient
    from core.production_media import allowed_reference
    from config import project_dashscope_key
    index=int(strategy["target"]["field"].split("[")[1][:-1])
    original=native["params"]["reference_image_paths"][index]
    folder=Path(path).with_suffix(".refs")/str(index)
    folder.mkdir(parents=True,exist_ok=True)
    change=strategy["change"]
    result=ImageClient(dashscope_api_key=project_dashscope_key()).generate_image(
        prompt="Edit the requested property. Preserve other visible content. "+encode(
            dict(change=change,preserve=strategy["fixed"])),image_paths=[original],model=data["image_it2i_model"],
        save_dir=str(folder),session_id=data.get("session_id"),video_ratio=data.get("video_ratio","16:9"))
    if not result or not Path(result[0]).is_file(): return None
    if data.get("non_graphic") and not allowed_reference(result[0],data): return None
    verdict=api.judge(read_prompt("repair", "video_choices_revised_reference_request", context=encode(dict(change=change,fixed=strategy["fixed"]))),[original,result[0]])
    accepted=verdict.get("improved") is True and verdict.get("preserved") is True and bool(verdict.get("reason"))
    store.record("best3_reference_edit",f"{command}/{index}",dict(original=original,candidate=result[0],
        original_sha256=filehash(original),candidate_sha256=filehash(result[0]),verdict=verdict,accepted=accepted),inputs=[command])
    if not accepted: return None
    refs=list(native["params"]["reference_image_paths"])
    refs[index]=result[0]
    return dict(native["params"],reference_image_paths=refs)
