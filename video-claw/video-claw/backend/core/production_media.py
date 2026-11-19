"""Prepare versioned visual inputs and render a single selected segment."""
import hashlib
import os
import re
from contextlib import contextmanager
import fcntl
import json
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from core.production import capabilities, read_json, render


def safe_key(key):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", str(key)):
        raise ValueError("Invalid media identifier")
    return str(key)


def save_record(path,value):
    tmp=path.with_name(path.name+"."+uuid4().hex+".tmp")
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2))
    os.replace(tmp,path)


@contextmanager
def exclusive(folder):
    folder.mkdir(parents=True,exist_ok=True)
    with (folder/"generation.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def prior_rows(art, groups):
    return {r["id"]:r for group in groups for r in art.get(group,[])}


def result(data, rows, **extra):
    payload = dict(session_id=data["session_id"], **rows, **extra)
    ready = all(r.get("selected") for group in rows.values() for r in group)
    return dict(payload=payload, stage_completed=bool(ready), requires_intervention=not ready)


def review_json(prompt, images, data):
    from time import sleep
    from models.vlm_client import VLM
    for attempt in range(3):
        try:
            return read_json(VLM().query(prompt, image_paths=images, model=data["vlm_model"], session_id=data["session_id"]))
        except Exception as exc:
            transient = any(term in str(exc).lower() for term in ("rate", "throttl", "429", "timeout", "timed out"))
            if not transient or attempt == 2:
                raise
            sleep(10 * (attempt + 1))


def allowed_reference(path, data):
    """Cache visual inspection by image content, prompt and model within this project."""
    prompt = render("reference","non_graphic_check")
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    key = signature([digest, prompt, data["vlm_model"]])
    folder = Path("code/result/image") / safe_key(data["session_id"]) / "reference_checks"
    folder.mkdir(parents=True,exist_ok=True)
    record = folder / (key + ".json")
    if record.exists():
        return json.loads(record.read_text())["allowed"] is True
    try:
        review = review_json(prompt, [path], data)
    except (ValueError, RuntimeError, TypeError):
        return False
    if not isinstance(review,dict) or type(review.get("allowed")) is not bool:
        return False
    save_record(record,dict(review,path=path,sha256=digest))
    return review["allowed"]


def make_image(agent, data, client, row, category, template, evaluator, brief, sources, force=False):
    folder=Path("code/result/image")/safe_key(data["session_id"])/"production"/safe_key(row["id"])
    with exclusive(folder):
        state=folder/"material.json"
        if state.exists():
            saved=json.loads(state.read_text())
            if len(saved.get("versions",[]))>len(row.get("versions",[])) or not row.get("signature"):
                row.update(saved)
        restricted = category == "reference" and data.get("non_graphic")
        if restricted and row.get("selected") and (not Path(row["selected"]).is_file() or not allowed_reference(row["selected"],data)):
            row.update(selected="",status="waiting")
        _draw(agent,data,client,row,category,template,evaluator,brief,sources,force,folder,state)
        versions = row.get("versions", [])
        budget = folder / "draw_budget.json"
        attempts = json.loads(budget.read_text())["attempts"] if budget.exists() else len(versions)
        missing_review = bool(versions and row.get("records",{}).get(versions[-1],{}).get("review",{}).get("review_error"))
        if row.get("selected") or not versions or (attempts < 3 and not missing_review):
            return
        paths = [source["selected"] for source in sources]
        candidates = [file for file in versions if Path(file).is_file()]
        if restricted:
            candidates = [file for file in candidates if allowed_reference(file,data)]
            if row.get("ranked_candidates") != candidates:
                row.pop("selection_review",None)
            row["ranked_candidates"] = candidates
        if not candidates:
            row.update(selected="",status="waiting",selection_reason="no_eligible_candidate")
            save_record(state,row)
            return
        reviews = [row["records"][file]["review"] for file in candidates]
        prompt = render("reference","eval_candidates", purpose=evaluator, brief=brief,
                        sources=[s["name"] for s in sources], count=len(candidates), reviews=reviews)
        try:
            assessment = row.get("selection_review") or review_json(prompt, paths + candidates, data)
            index = assessment.get("candidate")
            if type(index) is not int or not 1 <= index <= len(candidates) or type(assessment.get("usable")) is not bool:
                raise ValueError("候选素材复核结果无效")
        except Exception as exc:
            row["selection_error"] = str(exc)
            if data.get("image_budget_fallback") == "best_available":
                from PIL import Image
                for file in reversed(candidates):
                    try:
                        with Image.open(file) as image:
                            image.verify()
                    except (OSError, ValueError):
                        continue
                    row.update(selected=file,status="done",selection_reason="latest_decodable_after_review_error",
                               budget_exhausted=attempts >= 3)
                    break
            save_record(state,row)
            return
        row.update(selection_review=assessment, budget_exhausted=attempts >= 3)
        if assessment["usable"] or data.get("image_budget_fallback") == "best_available":
            row.update(selected=candidates[index-1],status="done",
                       selection_reason="usable_after_comparison" if assessment["usable"] else "best_available_with_issues")
        save_record(state,row)



def _draw(agent,data,client,row,category,template,evaluator,brief,sources,force,folder,state):
    sid = data["session_id"]
    style = agent._get_style_prompt(data.get("style","realistic"))
    ratio=data.get("video_ratio","16:9")
    paths = [s["selected"] for s in sources]
    descriptions = [s.get("purpose",s["name"]) for s in sources]
    if any(not p or not Path(p).is_file() for p in paths):
        raise ValueError(f"缺少已选素材 {row['name']}")
    model = data["image_it2i_model" if paths else "image_t2i_model"]
    key = signature([category,template,brief,paths,style,ratio,model,row.get("user_visual_prompt")])
    if row.get("signature")==key and row.get("selected") and Path(row["selected"]).is_file() and not force:
        return
    budget_file=folder/"draw_budget.json"
    used=json.loads(budget_file.read_text())["attempts"] if budget_file.exists() else len(row.get("versions",[]))
    if used>=3:
        if key!=row.get("signature"):
            row.update(selected="",status="waiting")
        row["budget_exhausted"]=True
        return
    row.update(signature=key, selected="", status="waiting")
    feedback=""
    for attempt in range(used+1,4):
        agent._check_cancel()
        prompt=render(category,template,style=style,brief=row.get("user_visual_prompt") or brief,sources=descriptions,feedback=feedback)
        restricted = category == "reference" and data.get("non_graphic")
        if restricted:
            prompt += "\n" + render("storyboard","non_graphic")
        save_record(budget_file,dict(attempts=attempt,limit=3))
        try:
            file=client.generate_image(prompt=prompt,model=model,image_paths=paths or None,save_dir=str(folder),
                                       session_id=sid,video_ratio=ratio,resolution="2K")[0]
        except Exception as exc:
            error = str(exc)
            if not any(token in error.lower() for token in ("timed out", "timeout", "connection reset", "connection aborted")):
                raise
            row.setdefault("failed_attempts", []).append(dict(attempt=attempt,error=error))
            save_record(state,row)
            continue
        if not Path(file).is_file():
            raise ValueError("生成图片不存在")
        review_prompt=render("character" if evaluator=="eval_asset" else "reference", evaluator,
                             brief=brief,sources=descriptions)
        try:
            review=review_json(review_prompt, paths+[file], data)
            if type(review.get("is_acceptable")) is not bool:
                raise ValueError("评审缺少合格标记")
        except Exception as exc:
            review=dict(is_acceptable=False,issues=[str(exc)],review_error=str(exc),suggested_fix="")
        if restricted and not allowed_reference(file,data):
            review.update(is_acceptable=False,visual_constraint_failed=True,suggested_fix=render("storyboard","non_graphic"))
        row.setdefault("versions",[]).append(file)
        row.setdefault("records",{})[file]=dict(prompt=prompt,model=model,sources=paths,review=review)
        row["visual_prompt"]=prompt
        if review["is_acceptable"]:
            row.update(selected=file,status="done")
            save_record(state,row)
            return
        save_record(state,row)
        if review.get("review_error"):
            return
        feedback=review.get("suggested_fix") or review.get("issues") or brief


def assets(agent,data,client,iv):
    art=agent._session_artifacts(data)
    catalog=art["script_generation"]["asset_catalog"]
    groups=("characters","settings","props")
    previous=prior_rows(art.get("character_design",{}),groups)
    rows={k:[] for k in groups}
    done={}
    for key,a in sorted(catalog.items(),key=lambda pair: bool(pair[1]["base"])):
        group=a["group"]
        saved=previous.get(key,{})
        row=dict(saved,id=key,name=a["name"]+" · "+a["look"],entity_id=a["entity_id"],
                 description=saved.get("description") or a["description"],look=a["look"])
        base=done.get(a["base"])
        category={"characters":"character","settings":"setting","props":"prop"}[group]
        template=(category+"_variant" if base else "prop" if group=="props" else "production_base")
        refs=[base] if base else []
        if base and not base.get("selected"):
            row.update(selected="",status="waiting")
        elif (official := a.get("reference_file")):
            if hashlib.sha256(Path(official).read_bytes()).hexdigest()!=a["reference_sha256"]:
                raise ValueError("官方角色参考图哈希不匹配")
            row.update(selected=official,versions=[official],status="done")
        else:
            make_image(agent,data,client,row,category,template,"eval_asset",dict(a,description=row["description"]),
                       refs,key in iv.get("regenerate_"+group,[]))
        selected=iv.get("select_"+group,{}).get(key)
        if selected:
            if selected not in row["versions"]:
                raise ValueError("未知素材版本")
            row.update(selected=selected,status="done")
        rows[group].append(row)
        done[key]=row
    return result(data,rows)


def slots(seg):
    mode,p=seg["generation_mode"],seg["visual_plan"]
    visual_shots = [{k:v for k,v in shot.items() if k not in ("source_text","spoken_line")}
                    if "spoken_line" in shot else shot for shot in seg["shots"]]
    if mode=="fflf2v":
        return [(r,dict(role=r,state=p[r],shot=visual_shots[i])) for r,i in (("first_frame",0),("last_frame",-1))]
    if mode=="keyframe2v":
        shots={s["unit_id"]:s for s in visual_shots}
        return [("keyframe",dict(k,shot=shots[k["unit_id"]])) for k in p["keyframes"]]
    if mode=="grid2v":
        return [("grid",dict(reading_order=p["reading_order"],panels=p["panels"],shots=visual_shots))]
    return [("entity",s) for s in p["sources"]]


def materials(agent,data,client,iv):
    art=agent._session_artifacts(data)
    images=prior_rows(art["character_design"],("characters","settings","props"))
    previous=prior_rows(art.get("reference_generation",{}),("scenes",))
    items=[]
    for ep in art["storyboard"]["episodes"]:
        for seg in ep["segments"]:
            sources=[dict(images[s["look_id"]],purpose=s["purpose"]) for s in seg["visual_plan"]["sources"]]
            if data.get("non_graphic"):
                for source in sources:
                    candidates = dict.fromkeys([source["selected"],*source.get("versions",[])])
                    source["selected"] = next((f for f in candidates if f and Path(f).is_file() and allowed_reference(f,data)),"")
            for n,(role,brief) in enumerate(slots(seg),1):
                key=f"{seg['segment_id']}_{role}_{n}"
                row=dict(previous.get(key,{}),id=key,segment_id=seg["segment_id"],role=role,
                         name=f"{seg['segment_id']} · {role} {n}", description=json.dumps(brief,ensure_ascii=False),
                         brief=brief, index=len(items)+1, mode=seg["generation_mode"])
                if any(not s.get("selected") for s in sources):
                    row.update(selected="",status="waiting",selection_reason="no_eligible_source")
                    items.append(row)
                    continue
                if role=="entity":
                    source=sources[n-1]
                    if not source.get("selected") or not Path(source["selected"]).is_file():
                        raise ValueError(f"缺少素材 {source['name']}")
                    row.update(selected=source["selected"],versions=[source["selected"]],status="done")
                else:
                    make_image(agent,data,client,row,"reference","storyboard_grid" if role=="grid" else "frame_visual",
                               "eval_grid" if role=="grid" else "eval_frame",brief,sources,
                               key in iv.get("regenerate_scenes",[]))
                if row.get("user_visual_prompt"):
                    row["description"]=row["user_visual_prompt"]
                items.append(row)
    return result(data,dict(scenes=items),**({"non_graphic_checked":True} if data.get("non_graphic") and all(r.get("selected") for r in items) else {}))


def timeline(seg):
    lines=[]
    elapsed=0
    for shot in seg["shots"]:
        end=elapsed+shot["duration"]
        source = shot.get("spoken_line", shot.get("source_text", ""))
        content = shot["content"]
        if source and source not in content:
            content = source + "\n" + content
        lines.append(f"镜头{shot['shot_number']} [{elapsed:g}–{end:g}s] {content}")
        elapsed=end
    return "\n".join(lines)


def video_request(seg, rows, data, edit=None):
    caps=capabilities(data)
    expected=slots(seg)
    if len(rows)!=len(expected) or any(r["mode"]!=seg["generation_mode"] or r["role"]!=role or r["brief"]!=brief
        for r,(role,brief) in zip(rows,expected)):
        raise ValueError("素材与当前分镜不同，请重新准备本段素材")
    media=[r["selected"] for r in rows]
    if not media or any(not p or not Path(p).is_file() for p in media):
        raise ValueError("缺少已选素材")
    if len(media)>caps["max_images"] or not caps["min_seconds"]<=seg["total_duration"]<=caps["max_seconds"]:
        raise ValueError("片段超出当前模型能力")
    mode=seg["generation_mode"]
    label="@图片" if "seedance" in caps["model"] else "图"
    bindings=[]
    for i,row in enumerate(rows,1):
        b=row["brief"]
        if mode=="keyframe2v":
            desc=f"镜头{b['shot']['shot_number']}，{b['moment']}，{b['visible_state']}"
        elif mode=="grid2v":
            desc=b["reading_order"]+"；"+"；".join(p["visual_beat"] for p in b["panels"])
        else:
            desc=b.get("purpose") or b.get("state")
        bindings.append(f"{label}{i}：{desc}")
    prompt=render("video",mode,bindings="\n".join(bindings),timeline=edit or timeline(seg),
                  style=data.get("style",""),continuity=seg.get("continuity_note",""))
    return prompt,dict(model=caps["model"],duration=seg["total_duration"],video_ratio=data.get("video_ratio","16:9"),
                       resolution=data.get("video_resolution","720P"),image_path=media[0] if mode=="fflf2v" else None,
                       last_image_path=media[1] if mode=="fflf2v" else None,
                       reference_image_paths=media if mode!="fflf2v" else None)


def observe(agent,data,file,duration,question):
    from models.vlm_client import VLM
    times=[round((duration-.15)*i/5,2) for i in range(6)]
    with tempfile.TemporaryDirectory() as tmp:
        pictures=[]
        for i,t in enumerate(times):
            dest=str(Path(tmp)/f"{i}.jpg")
            subprocess.run(["ffmpeg","-nostdin","-v","error","-ss",str(t),"-i",file,"-frames:v","1",dest],check=True)
            if Path(dest).is_file():
                pictures.append((t,dest))
        if not pictures:
            raise ValueError("没有可观察画面")
        prompt=render("video","observe_continuity",times=[p[0] for p in pictures],question=question)
        return read_json(VLM().query(prompt,image_paths=[p[1] for p in pictures],model=data["vlm_model"]))


def videos(agent,data,iv):
    from models.video_client import VideoClient
    art=agent._session_artifacts(data)
    previous=prior_rows(art.get("video_generation",{}),("clips",))
    rows=art["reference_generation"]["scenes"]
    jobs = [(ep["episode_number"],seg) for ep in art["storyboard"]["episodes"] for seg in ep["segments"]]
    def render_one(job):
        ep_n,seg = job
        key=safe_key(seg["segment_id"])
        clip=dict(previous.get(key,{}),id=key,episode=ep_n,index=seg["segment_number"],
                  name=key,scene_id=seg["scene_id"],duration=seg["total_duration"])
        folder=Path(agent._video_base(safe_key(data["session_id"])))
        folder.mkdir(parents=True,exist_ok=True)
        state=folder/(key+".json")
        if state.is_file() and not clip.get("signature"):
            clip.update(json.loads(state.read_text()))
        selected=iv.get("selected_clips",{}).get(key)
        if selected:
            if selected not in clip["versions"]:
                raise ValueError("未知视频版本")
            clip["selected"]=selected
        materials=[r for r in rows if r["segment_id"]==key]
        prompt,params=video_request(seg,materials,data,clip.get("description"))
        sig=signature([prompt,params,seg.get("observation_question")])
        if key in iv.get("regenerate_clips",[]) or not clip.get("selected") or sig!=clip.get("signature"):
            agent._check_cancel()
            folder=Path(agent._video_base(data["session_id"]))
            folder.mkdir(parents=True,exist_ok=True)
            path=str(folder/f"{key}_{uuid4().hex}.mp4")
            receipt=folder/(key+"_"+sig+".pending")
            with receipt.open("x") as stream:
                stream.write(path)
            used,_,rewrite=agent._generate_video_with_doctor(VideoClient(),prompt=prompt,model=params["model"],
                llm_model=data["llm_model"],context=dict(segment_id=key,mode=seg["generation_mode"]),
                save_path=path,**{k:v for k,v in params.items() if k!="model"})
            record=dict(segment_id=key,scene_id=seg["scene_id"],mode=seg["generation_mode"],params=params,
                        original_prompt=prompt,submitted_prompt=used,rewrite=rewrite,
                        materials=[dict(id=r["id"],role=r["role"],selected=r["selected"],brief=r["brief"]) for r in materials])
            if seg.get("continuity_note") and seg.get("observation_question"):
                try:
                    record["observation"]=observe(agent,data,path,seg["total_duration"],seg["observation_question"])
                except Exception as exc:
                    record["observation"]=dict(visible=False,error=str(exc))
            clip.setdefault("versions",[]).append(path)
            clip.setdefault("records",{})[path]=record
            clip.update(selected=path,signature=sig,status="done")
            save_record(state,clip)
            receipt.unlink()
        clip.setdefault("description",timeline(seg))
        agent._report_progress("视频生成",key,None,data={"asset_complete":dict(type="clips",**clip)})
        return clip

    count = min(3, max(1, int(data.get("video_workers",1))))
    if count == 1:
        clips = [render_one(job) for job in jobs]
    else:
        from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
        from itertools import islice
        clips = [None] * len(jobs)
        remaining = iter(enumerate(jobs))
        with ThreadPoolExecutor(max_workers=count) as pool:
            pending = {pool.submit(render_one,job):i for i,job in islice(remaining,count)}
            while pending:
                done,_ = wait(pending,return_when=FIRST_COMPLETED)
                for task in done:
                    clips[pending.pop(task)] = task.result()
                for _ in done:
                    item = next(remaining,None)
                    if item is not None:
                        i,job = item
                        pending[pool.submit(render_one,job)] = i
    return result(data,dict(clips=clips))
