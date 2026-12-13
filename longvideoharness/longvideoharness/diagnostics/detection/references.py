"""Supplemental checks for selected assets and the inputs of a specific production version."""
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from longvideoharness.diagnostics.detection.native import item

_worker = ThreadPoolExecutor(max_workers=1,thread_name_prefix="lvh-reference")


def reference_scope(role, brief=None, *, asset=None, metadata=None):
    """Describe a reference's responsibility from recorded types and bindings only."""
    metadata = metadata or {}
    binding = brief if isinstance(brief,dict) else {}
    recorded = metadata.get("reference_scope") or binding.get("reference_scope")
    scope = dict(recorded) if isinstance(recorded,dict) else {}
    data = asset["data"] if asset else {}
    group = data.get("group") or metadata.get("group")
    if isinstance(scope.get("kind"),str) and scope["kind"].strip():
        scope["basis"] = "explicit_reference_scope"
    elif role in ("grid","first_frame","last_frame","keyframe"):
        scope.update(kind="shot_composition",basis="recorded_material_role")
    elif group in ("characters","settings","props"):
        kind = {"characters":"character_identity","settings":"environment","props":"prop"}[group]
        scope.update(kind=kind,basis="recorded_asset_group")
    else:
        scope.update(kind="unknown",basis="unrecorded")
    if not scope.get("purpose"):
        scope["purpose"] = (binding.get("purpose") or metadata.get("purpose")
                            or (brief if isinstance(brief,str) else "") or data.get("summary", ""))
    if group:
        scope["asset_group"] = group
    look = binding.get("look_id") or (asset["key"] if asset else None)
    if look:
        scope["look_id"] = look
    if data.get("entity"):
        scope["entity_id"] = data["entity"]
    if asset:
        scope["asset_seq"] = asset["seq"]
    return scope


def bound_asset(chain, brief):
    look = brief.get("look_id") if isinstance(brief,dict) else None
    return next((event for event in chain if look and event["kind"]=="asset" and event["key"]==look),None)


def selected_job(event, root):
    from longvideoharness.diagnostics.detection.scanner import job
    seq, data = event["seq"], event["data"]
    path = data.get("media")
    if not path:
        return None
    row = data.get("native",{})
    scope = reference_scope("selected_asset",data.get("summary",""),asset=event,metadata=row)
    packet = [item(f"asset-brief-{seq}","asset_brief",seq,text=data.get("summary",""),reference_scope=scope)]
    if Path(path).is_file():
        packet.append(item(f"asset-{seq}","selected_asset",seq,image=path,binding=event["key"],reference_scope=scope))
    record = row.get("records",{}).get(row.get("selected"),{})
    for i,p in enumerate(record.get("sources",[])):
        src = Path(root)/p
        if src.is_file():
            packet.append(item(f"asset-{seq}-source-{i}","asset_source",seq,image=src,
                source_for=f"asset-{seq}",reference_scope=reference_scope("asset_source")))
    task = job("REF_ASSET",f"asset-{seq}",packet)
    if not Path(path).is_file():
        task["unavailable"] = "缺少该版已选参考图"
    return task


def source_rows(record, root, target):
    sources = []
    for n,p in enumerate(record.get("sources",[])):
        path = Path(root)/p
        if not path.is_file():
            continue
        origin = item(f'{target["id"]}-source-{n}',"material_source",target["seq"],image=path,
                      segment=target["segment"],source_for=target["id"],
                      reference_scope=reference_scope("material_source"))
        expected = record.get("source_hashes",{}).get(p)
        if expected is None or expected==origin["sha256"]:
            origin["provenance"] = "recorded_hash" if expected else "recorded_version_path"
            sources.append(origin)
    return sources


def material_job(store,seq,root,board_seq):
    from longvideoharness.diagnostics.detection.native import ancestors
    event = store.get(seq)
    data = event["data"]
    mat = data["native"]
    sid = mat["segment_id"]
    target = item(f'{mat["id"]}-version-{seq}',mat["role"],seq,image=data["media"],
                  segment=sid,brief=mat.get("brief"))
    target["reference_scope"] = reference_scope(mat["role"],mat.get("brief"),
        asset=bound_asset(ancestors(store,seq),mat.get("brief")),metadata=mat)
    record = mat.get("records",{}).get(mat["selected"],{})
    board = store.get(board_seq)["data"]
    context = [item(f"board-{board_seq}","storyboard",board_seq,text=board["shots"])]
    return use_job(target,source_rows(record,root,target),context,len(record.get("sources",[])))


def request_inputs(chain, root):
    req = chain[0]
    board = next(x for x in chain if x["kind"] in ("storyboard_input","storyboard_saved","storyboard_reviewed"))
    b, rid = board["data"], req["seq"]
    sid = b["segment_id"]
    shots = [{k:v for k,v in s.items() if k in ("unit_id","duration","content","shot_type","spoken_line","speech")}
             for s in b["shots"]]
    source = [item(f'source-{x["seq"]}',"source",x["seq"],text=x["data"]["text"],unit=x["key"].split("/",1)[-1],segment=sid) for x in chain
              if x["kind"]=="source" and x["key"].startswith(sid+"/")]
    if not source:
        source = [item(f"{sid}-source-{i}","source",board["seq"],text=s["source_text"],unit=s.get("unit_id"),segment=sid)
                  for i,s in enumerate(b["shots"]) if s.get("source_text")]
    storyboard = item(f'board-{board["seq"]}',"storyboard",board["seq"],text=shots,segment=sid,scene=b.get("scene_id"))
    params = req["data"].get("params",req["data"])
    prompt = item(f"request-{rid}","submitted_prompt",rid,text=req["data"].get("prompt",""),segment=sid)
    material = {Path(x["data"]["media"]).resolve():x for x in reversed(chain)
                if x["kind"]=="material" and x["data"].get("media")}
    paths = [params.get("image_path"),params.get("last_image_path"),*(params.get("reference_image_paths") or [])]
    images, origins, uses = [], {}, []
    image_prompts = {}
    slots=["image_path","last_image_path",*[f"reference_image_paths[{n}]" for n in range(len(paths)-2)]]
    for i,(slot,name) in enumerate((k,v) for k,v in zip(slots,paths) if v):
        path = (Path(root)/name).resolve()
        m = material.get(path)
        native = m["data"]["native"] if m else {}
        role = native.get("role") or {"image_path":"first_frame","last_image_path":"last_frame"}.get(slot,"attachment")
        info = native.get("brief") or {}
        uid = f"{sid}-attachment-{i+1}"
        seq = m["seq"] if m else rid
        target = item(uid,"reference_image" if role=="entity" else role,seq,image=path,scene=b.get("scene_id"),
                      binding=info.get("look_id","") if isinstance(info,dict) else "",
                      brief=info,request=rid,segment=sid,slot=slot,request_image_number=i+1,
                      reference_scope=reference_scope(role,info,asset=bound_asset(chain,info),metadata=native))
        images.append(target)
        record = native.get("records",{}).get(native.get("selected"),{})
        upstream = source_rows(record,root,target)
        if isinstance(record.get("prompt"), str) and record["prompt"].strip():
            image_prompts[uid] = item(uid+"-image-prompt", "image_prompt", seq,
                                      segment=sid, text=record["prompt"])
        origins[uid] = upstream
        uses.append(use_job(target,upstream,[*source,storyboard,prompt],len(record.get("sources",[]))))
    return dict(id=sid,scene=b.get("scene_id"),entities=b.get("characters",[]),source=source,
                board=storyboard,request=prompt,randomized_request=params.get("seed") in (None,-1),images=images,origins=origins,uses=uses,image_prompts=image_prompts)


def use_job(target, origins, context, expected=None):
    from longvideoharness.diagnostics.detection.scanner import job
    if not target.get("reference_scope"):
        target = dict(target,reference_scope=reference_scope(target["role"],target.get("brief"),metadata=target))
    task = job("REF_USE",target["id"],[*context,*origins,target])
    if target["role"] in ("grid","first_frame","last_frame","keyframe") and (
            not origins or expected is not None and len(origins)!=expected):
        task["unavailable"] = "缺少该版镜头图实际使用的完整来源图"
    return task


def schedule(store, kind, seqs, root, *, board=None):
    from longvideoharness.diagnostics.detection.native import ancestors
    from longvideoharness.diagnostics.detection.scanner import run_job
    from longvideoharness.diagnostics.detection.registry import register_findings
    from longvideoharness.diagnostics.diagnosis.provider import judge
    def run(seq):
        try:
            if kind=="asset":
                tasks = [selected_job(store.get(seq),root)]
            elif kind=="material":
                tasks = [material_job(store,seq,root,board)]
            else:
                tasks = request_inputs(list(ancestors(store,seq)),root)["uses"]
            for task in filter(None,tasks):
                register_findings(store,run_job(store,task,judge))
        except Exception:
            logging.getLogger(__name__).exception("Reference check failed for %s %s",kind,seq)
    return [_worker.submit(run,seq) for seq in seqs]
