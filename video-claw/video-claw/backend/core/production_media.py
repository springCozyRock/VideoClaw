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
from core.production_speech import clean_old_visual, narrative_text, render_speech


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
            transient = isinstance(exc, json.JSONDecodeError) or any(
                term in str(exc).lower() for term in ("rate", "throttl", "429", "timeout", "timed out")
            )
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


def project_style(data):
    script = data.get("_session_artifacts", {}).get("script_generation", {})
    planned = data.get("_session_artifacts", {}).get("character_design", {}).get("asset_plan", {})
    return data.get("_asset_style") or planned.get("visual_style") or script.get("visual_style") or data.get("style") or ""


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
        selection_brief = brief
        if evaluator == "eval_asset":
            selection_brief = render(category,template,style=project_style(data),brief=brief,
                                     sources=[s.get("purpose",s["name"]) for s in sources],feedback="")
        prompt = render("reference","eval_candidates", purpose=category, brief=selection_brief,
                        sources=[s.get("purpose",s["name"]) for s in sources], count=len(candidates), reviews=reviews, style=project_style(data))
        try:
            assessment = (row.get("selection_review") if row.get("assessed_versions") == candidates else None) or review_json(prompt, paths + candidates, data)
            index = assessment.get("candidate")
            if type(index) is not int or not 1 <= index <= len(candidates) or type(assessment.get("usable")) is not bool:
                raise ValueError("候选素材复核结果无效")
        except Exception as exc:
            row["selection_error"] = str(exc)
            if data.get("image_budget_fallback", "best_available") == "best_available":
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
        row.update(selection_review=assessment, assessed_versions=candidates, budget_exhausted=attempts >= 3)
        if assessment["usable"] or data.get("image_budget_fallback", "best_available") == "best_available":
            row.update(selected=candidates[index-1],status="done",
                       selection_reason="usable_after_comparison" if assessment["usable"] else "best_available_with_issues")
        save_record(state,row)



def _draw(agent,data,client,row,category,template,evaluator,brief,sources,force,folder,state):
    sid = data["session_id"]
    style = project_style(data) or agent._get_style_prompt(data.get("style") or "realistic")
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
    feedback=row.get("style_fix", "")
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
                             brief=prompt if evaluator=="eval_asset" else brief,sources=descriptions,style=style)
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


def source_bindings(agent, data, catalog, folder):
    refs = {}
    for key, asset in catalog.items():
        items = list(asset.get("source_refs", []))
        if not items and asset.get("reference_file") and not asset["base"]:
            items = [dict(path=asset["reference_file"], sha256=asset["reference_sha256"], purpose=asset["name"])]
        for item in items:
            if hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest() != item["sha256"]:
                raise ValueError("用户参考图内容与记录不符")
        refs[key] = items
    paths = agent._session_meta(data).get("reference_files", [])
    if not paths:
        return refs
    entities = {a["entity_id"]: a for a in catalog.values() if not a["base"]}
    prompt = render("character", "legacy_bind_sources", names=[Path(p).name for p in paths],
                    entities=[{k:a[k] for k in ("entity_id", "name", "description")} for a in entities.values()])
    record = folder / ("bindings_" + signature([prompt, paths, data["vlm_model"]]) + ".json")
    answer = json.loads(record.read_text()) if record.exists() else review_json(prompt, paths, data)
    for pair in answer["bindings"]:
        index = pair["image"]
        if type(index) is not int or not 1 <= index <= len(paths) or not pair["purpose"].strip():
            raise ValueError("参考图归属无效")
        path = paths[index - 1]
        key = entities[pair["entity_id"]]["id"]
        item = dict(path=path, sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(), purpose=pair["purpose"])
        if item not in refs[key]:
            refs[key].append(item)
    if not record.exists():
        save_record(record, answer)
    return refs


def review_asset_set(data, rows, folder):
    from PIL import Image, ImageDraw, ImageOps
    entries = []
    paths = []
    for row in rows:
        for version in row["versions"]:
            if not Path(version).is_file():
                continue
            paths.append(version)
            entries.append(dict(number=len(paths), id=row["id"], name=row["name"],
                                description=row["description"], selected=version == row["selected"]))
    if len(rows) < 2:
        return {}
    prompt = render("character", "eval_style_set", style=project_style(data), entries=entries)
    key = signature([prompt, paths, data["vlm_model"]])
    record = folder / ("style_" + key + ".json")
    if record.exists():
        return json.loads(record.read_text())
    with tempfile.TemporaryDirectory() as tmp:
        sheets = []
        for offset in range(0, len(paths), 6):
            sheet = Image.new("RGB", (1440, 2 * 400), "white")
            labels = ImageDraw.Draw(sheet)
            for i, path in enumerate(paths[offset:offset + 6]):
                x, y = i % 3 * 480, i // 3 * 400
                with Image.open(path) as source:
                    thumb = ImageOps.exif_transpose(source).convert("RGB")
                    thumb.thumbnail((476, 372))
                    sheet.paste(thumb, (x, y + 22))
                labels.text((x + 4, y + 3), str(offset + i + 1), fill="black")
            file = str(Path(tmp) / f"{offset}.jpg")
            sheet.save(file, quality=90)
            sheets.append(file)
        for attempt in range(3):
            answer = review_json(prompt, sheets, data)
            if isinstance(answer, list):
                if len(answer) == 1 and isinstance(answer[0], dict) and "issues" in answer[0]:
                    answer = answer[0]
                else:
                    answer = {"issues": answer}
            if isinstance(answer, dict) and isinstance(answer.get("issues"), list) and all(
                isinstance(item, dict) and {"id", "best", "fix"} <= item.keys() for item in answer["issues"]
            ):
                break
        else:
            raise ValueError("资产联合评审未返回可定位的问题列表")
    issues = {}
    for issue in answer["issues"]:
        index = issue["best"]
        if (type(index) is not int or not 1 <= index <= len(entries)
                or entries[index-1]["id"] != issue["id"] or not isinstance(issue["fix"], str)):
            raise ValueError("资产联合评审返回了无效候选")
        issues[issue["id"]] = dict(best=paths[index-1], fix=issue["fix"].strip())
    save_record(record, issues)
    return issues


def assets(agent,data,client,iv):
    art = agent._session_artifacts(data)
    script = art["script_generation"]
    plan = None
    groups = ("characters", "settings", "props")
    previous = prior_rows(art.get("character_design", {}), groups)
    folder = Path("code/result/image") / safe_key(data["session_id"]) / "production"
    with exclusive(folder):
        if script.get("asset_planning_pending") or not script.get("asset_catalog"):
            from core.asset_plan import plan_assets
            plan = plan_assets(agent, data, script, folder)
            catalog = plan["asset_catalog"]
            data = dict(data, _asset_style=plan["visual_style"])
            refs = {key:asset.get("source_refs", []) for key,asset in catalog.items()}
        else:
            catalog = script["asset_catalog"]
            refs = source_bindings(agent, data, catalog, folder)
        prior_plan = art.get("character_design", {}).get("asset_plan", {})
        prior_scope = prior_plan.get("episode_versions", {})
        extended = bool(prior_scope and plan and prior_scope.items() < plan.get("episode_versions", {}).items())
        originals = {r["path"] for items in refs.values() for r in items}
        done = {}
        pinned = {}
        for key, asset in sorted(catalog.items(), key=lambda pair: bool(pair[1]["base"])):
            group = asset["group"]
            saved = previous.get(key, {})
            # Original inputs in old projects are not generated candidates.
            if originals.intersection(saved.get("versions", [])):
                saved = {}
            row = dict(saved, id=key, name=asset["name"] + " · " + asset["look"],
                       description=saved.get("description") or asset["description"],
                       look=asset["look"], entity_id=asset["entity_id"], source_refs=refs[key])
            done[key] = row
            if (extended and saved.get("selected") and Path(saved["selected"]).is_file()
                    and key not in iv.get("regenerate_" + group, [])
                    and prior_plan["asset_catalog"].get(key) == asset):
                pinned[key] = saved["selected"]
            choice = iv.get("select_" + group, {}).get(key)
            if choice:
                pinned[key] = choice

        def draw(key, force=False):
            asset, row = catalog[key], done[key]
            base = done.get(asset["base"])
            if base and not base.get("selected"):
                row.update(selected="", status="waiting")
                return
            sources = ([dict(base, purpose="Selected base image for this entity: preserve identity, proportions or spatial layout.")] if base else []) + [
                dict(selected=r["path"], name=asset["name"], purpose=r["purpose"]) for r in refs[key]]
            category = {"characters":"character", "settings":"setting", "props":"prop"}[asset["group"]]
            template = category + "_variant" if base else ("prop" if category == "prop" else "production_base")
            make_image(agent, data, client, row, category, template, "eval_asset",
                       dict(group=asset["group"], name=row["name"], description=row["description"], species=asset.get("species", "")),
                       sources, force)
            if key in pinned:
                if pinned[key] not in row.get("versions", []):
                    raise ValueError("未知素材版本")
                row.update(selected=pinned[key], status="done")

        for key in done:
            draw(key, key in iv.get("regenerate_" + catalog[key]["group"], []))
        issues = {}
        while done and all(row.get("selected") for row in done.values()):
            issues = review_asset_set(data, done.values(), folder)
            changed = set()
            redrawn = False
            for key, row in done.items():
                issue = issues.get(key)
                prior = row["selected"]
                if issue and key not in pinned:
                    row["selected"] = issue["best"]
                fix = issue["fix"] if issue else ""
                row["style_fix"] = fix
                budget = folder / key / "draw_budget.json"
                attempts = json.loads(budget.read_text())["attempts"] if budget.is_file() else len(row["versions"])
                if (fix or catalog[key]["base"] in changed) and key not in pinned and attempts < 3:
                    draw(key, True)
                    redrawn = True
                if row.get("selected") != prior:
                    changed.add(key)
                save_record(folder / key / "material.json", row)
            if not redrawn:
                break
        rows = {group:[row for key,row in done.items() if catalog[key]["group"] == group] for group in groups}
        from core.harness_hooks import adapter_for
        memory = adapter_for(data)
        if memory:
            memory.assets(rows)
        return result(data, rows, style_issues=issues, **({"asset_plan":plan} if plan else {}))


def slots(seg):
    mode,p=seg["generation_mode"],seg["visual_plan"]
    visual_shots = [{k:v for k,v in shot.items() if k not in ("source_text","spoken_line","speech_separated","speech")}
                    if "spoken_line" in shot else shot for shot in seg["shots"]]
    if mode=="fflf2v":
        return [(r,dict(role=r,state=p[r],shot=visual_shots[i])) for r,i in (("first_frame",0),("last_frame",-1))]
    if mode=="keyframe2v":
        shots={s["unit_id"]:s for s in visual_shots}
        return [("keyframe",dict(k,shot=shots[k["unit_id"]])) for k in p["keyframes"]]
    if mode=="grid2v":
        return [("grid",dict(reading_order=p["reading_order"],panels=p["panels"],shots=visual_shots))]
    return [("entity",s) for s in p["sources"]]


def frame_sources(brief, sources):
    if "shot" in brief:
        shots = [brief["shot"]]
    elif "panels" in brief:
        units = {p["unit_id"] for p in brief["panels"]}
        shots = [s for s in brief["shots"] if s["unit_id"] in units]
    else:
        return sources
    if not shots or any("visible_cast" not in s for s in shots):
        return sources
    cast = {c["entity_id"] for s in shots for c in s["visible_cast"]}
    return [r for r in sources if not r.get("character_id") or r["character_id"] in cast]


def materials(agent,data,client,iv):
    art=agent._session_artifacts(data)
    images=prior_rows(art["character_design"],("characters","settings","props"))
    previous=prior_rows(art.get("reference_generation",{}),("scenes",))
    items=[]
    from core.harness_hooks import adaptive_enabled, adapter_for
    memory = adapter_for(data) if adaptive_enabled(data) else None
    if memory:
        from core.harness_cues import forecast, scoped_notes, reference_tickets, text_ticket
    for ep in art["storyboard"]["episodes"]:
        notes = scoped_notes(memory,forecast(memory,ep["segments"],art,data),ep["episode_number"]) if memory else {}
        for seg in ep["segments"]:
            if memory:
                text_ticket(memory,seg,art)
            sources = []
            for binding in seg["visual_plan"]["sources"]:
                source = dict(images[binding["look_id"]], purpose=binding["purpose"])
                if "character_id" in binding:
                    source["character_id"] = binding["character_id"]
                sources.append(source)
            if data.get("non_graphic"):
                for source in sources:
                    candidates = dict.fromkeys([source["selected"],*source.get("versions",[])])
                    source["selected"] = next((f for f in candidates if f and Path(f).is_file() and allowed_reference(f,data)),"")
            for n,(role,brief) in enumerate(slots(seg),1):
                key=f"{seg['segment_id']}_{role}_{n}"
                row=dict(previous.get(key,{}),id=key,segment_id=seg["segment_id"],role=role,
                         name=f"{seg['segment_id']} · {role} {n}", description=json.dumps(brief,ensure_ascii=False),
                         brief=brief, index=len(items)+1, mode=seg["generation_mode"])
                references = frame_sources(brief, sources)
                if any(not s.get("selected") for s in references):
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
                               "eval_grid" if role=="grid" else "eval_frame",brief,references,
                               key in iv.get("regenerate_scenes",[]))
                if row.get("user_visual_prompt"):
                    row["description"]=row["user_visual_prompt"]
                items.append(row)
                if memory and role=="entity":
                    reference_tickets(memory,seg,[row],art,notes,data)
    return result(data,dict(scenes=items),**({"non_graphic_checked":True} if data.get("non_graphic") and all(r.get("selected") for r in items) else {}))


# MSVBench stores a whole published shot inside an action unit. In older
# storyboards the visual description can omit the original quoted line.
def _bench_speech(source, content, *, legacy=False):
    narrative = narrative_text(source)
    # The boundary excludes apostrophes in contractions and quoted terms
    # inside prose (e.g. "end this 'torment.'").
    quotes = re.finditer(
        r"""(?:^|(?<=[,:.!?。！？，：]))\s*(?:"([^"]+)"|“([^”]+)”|'(.+?)'(?!\w)|‘(.+?)’(?!\w))""",
        narrative,
    )
    # Preserve the voice of explicitly attributed inner thoughts, including
    # subsequent quotes from the same script unit.
    inner_voice = re.search(r"\b(?:thinks|thought to (?:himself|herself))\b", narrative, re.I)
    label = "Inner voice" if inner_voice else "Original speech"
    if legacy:
        label = "心声" if inner_voice else "原声"
    lines = []
    for quote in quotes:
        words = next(group for group in quote.groups() if group is not None)
        if words in content:
            continue
        lines.append(f"{label}：“{words}”" if legacy else f"{label}: “{words}”")
    return lines


def _performance_lines(shot):
    lines = []
    for beat in shot.get("performance_beats", []):
        cue = f" ({beat['cue']})" if beat.get("cue") else ""
        lines.append(
            f"{beat['phase'].capitalize()} of the shot{cue}: {beat['actor']} — {beat['action']} "
            f"Visible result: {beat['visible_result']}"
        )
    if shot.get("performance_hold"):
        lines.append(f"Deliberate hold: {shot['performance_hold']}")
    return lines


def _shot_text(shot, *, previous=False, wan_audio=False, performance=False):
    content = shot["content"].strip()
    if performance:
        lines = _performance_lines(shot)
        if lines:
            content += "\nPerformance:\n" + "\n".join(lines)
    if not previous and "speech" in shot:
        lines = [render_speech(item, speaking_verb=wan_audio) for item in shot["speech"]]
        if wan_audio and lines:
            return content + "\nAudio only:\n" + "\n".join(lines)
        return " ".join([content, *lines])
    source = shot.get("source_text", "").strip()
    spoken = shot.get("spoken_line")
    if spoken is None and source.startswith("[MSVBench shot "):
        if previous:
            return " ".join([content, *_bench_speech(source, content, legacy=True)])
        spoken = "\n".join(_bench_speech(source, ""))
    elif spoken is None and source:
        from core.agents.storyboard_agent import StoryboardAgent
        dialogue = StoryboardAgent._dialogue_parts(source)
        if dialogue:
            speaker, _, words = dialogue
            spoken = speaker + "：" + words
    if not spoken:
        return content
    if previous:
        return content if spoken in content else content + " " + spoken
    if not shot.get("speech_separated"):
        content = clean_old_visual(content, spoken)
    if wan_audio:
        return content + "\nAudio only:\n" + spoken
    return " ".join(filter(None,[content, spoken]))


def _legacy_shot_text(shot):
    """Recognize the stored default without overwriting an editor's customized timeline."""
    if "speech" not in shot:
        return _shot_text(shot, previous=True)
    parts = [shot["content"].strip()]
    for item in shot["speech"]:
        kind, speaker = item["kind"], item["speaker"]
        if kind == "thought":
            label = "心声（画外）" if speaker == "心声" else speaker + "的心声（画外）"
        elif kind == "narration":
            label = "旁白（画外）" if speaker in {"画外音", "旁白", "独白"} else speaker + "旁白（画外）"
        else:
            label = speaker + "说"
        direction = item.get("direction")
        if direction and direction not in {"旁白", "画外音", "心声", "独白"}:
            label += "（" + direction + "）"
        parts.append(f"{label}：“{item['text']}”")
    return " ".join(parts)


def timeline(seg, edit=None, *, wan_audio=False, performance=False):
    # The editor stores its default timeline as plain text, including older formats below.
    if (wan_audio or performance) and edit and edit == timeline(seg):
        edit = None
    lines, previous_default, original_default, legacy_default = [], [], [], []
    elapsed = 0
    for shot in seg["shots"]:
        end = elapsed + shot["duration"]
        prefix = f"Shot {shot['shot_number']} [{elapsed:g}–{end:g}s] "
        lines.append(prefix + _shot_text(shot, wan_audio=wan_audio, performance=performance))
        if edit:
            old_prefix = f"镜头{shot['shot_number']} [{elapsed:g}–{end:g}s] "
            previous_default.append(old_prefix + _shot_text(shot, previous=True))
            legacy_default.append(old_prefix + _legacy_shot_text(shot))
            source = shot.get("spoken_line", shot.get("source_text", ""))
            content = shot["content"]
            if source and source not in content:
                content = source + "\n" + content
            original_default.append(old_prefix + content)
        elapsed = end
    if edit and edit not in ("\n".join(previous_default), "\n".join(original_default), "\n".join(legacy_default)):
        return edit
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
    label="@图片" if "seedance" in caps["model"] else "Image "
    bindings=[]
    for i,row in enumerate(rows,1):
        b=row["brief"]
        if mode=="keyframe2v":
            desc=f"Shot {b['shot']['shot_number']}, {b['moment']}, {b['visible_state']}"
        elif mode=="grid2v":
            desc=b["reading_order"]+"; "+"; ".join(p["visual_beat"] for p in b["panels"])
        else:
            desc=b.get("purpose") or b.get("state")
        bindings.append(f"{label}{i}: {desc}")
    wan_audio = caps["model"].startswith("wan3.0")
    shot_timeline = timeline(seg, edit, wan_audio=wan_audio, performance=mode == "multiref2v")
    prompt=render("video",mode,bindings="\n".join(bindings),timeline=shot_timeline,
                  style=project_style(data),continuity=seg.get("continuity_note",""))
    cast_lines = []
    for shot in seg["shots"]:
        if "visible_cast" not in shot:
            continue
        names = []
        for character in shot["visible_cast"]:
            refs = [f"{label}{i}" for i, row in enumerate(rows, 1) if mode == "multiref2v"
                    and row["brief"].get("character_id") == character["entity_id"]]
            names.append(character["name"] + (" (" + ", ".join(refs) + ")" if refs else ""))
        cast_lines.append(f"Shot {shot['shot_number']}: " + (", ".join(names) or "no named characters"))
    if cast_lines:
        prompt += "\n<references>\nVisible named characters by shot. Follow the shot direction for framing and reflections.\n" + "\n".join(cast_lines) + "\n</references>"
    if not edit and all(shot.get("speech") == [] for shot in seg["shots"]):
        prompt += "\n<instructions>\nNo dialogue or narration in this segment. Retain the ambient sound indicated by the shots.\n</instructions>"
    voices = data.get("voice_references") or {}
    spoken = {item["speaker"].strip().casefold() for shot in seg["shots"] for item in (shot.get("speech") or [])}
    samples = {}
    for name, path in voices.items():
        if name.casefold() in spoken:
            samples.setdefault(path, []).append(name)
    extra = {}
    endpoints = mode == "fflf2v"
    if samples:
        import wave
        if not caps["model"].startswith("wan3.0"):
            raise ValueError("Voice references require Wan 3.0")
        seconds = 0.0
        for index, (path, names) in enumerate(samples.items(), 1):
            with wave.open(str(path), "rb") as audio:
                seconds += audio.getnframes() / audio.getframerate()
            prompt += f"\n<references>\n{', '.join(names)}: match the voice timbre in Audio {index}. Speak only the scripted lines.\n</references>"
        if seconds > 15 or len(samples) > 5:
            raise ValueError("The speaking cast in this segment needs at most five WAV samples totaling 15 seconds")
        extra["reference_audio_paths"] = list(samples)
    clips = data.get("video_references") or []
    if clips:
        extra["reference_video_paths"] = [clip["path"] for clip in clips]
        for index, clip in enumerate(clips, 1):
            prompt += f"\n<references>\nVideo {index} reference purpose: {clip['purpose']}\n</references>"
    if endpoints and (samples or clips):
        prompt += "\n<instructions>\nUse Image 1 for the opening composition and Image 2 for the closing composition.\n</instructions>"
        endpoints = False
    if wan_audio:
        prompt += "\n" + render("video", "wan3_text_overlays")
    return prompt,dict(**extra,model=caps["model"],duration=seg["total_duration"],video_ratio=data.get("video_ratio","16:9"),
                       resolution=data.get("video_resolution","720P"),image_path=media[0] if endpoints else None,
                       last_image_path=media[1] if endpoints else None,
                       reference_image_paths=None if endpoints else media)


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


def usable_video(path):
    if not path or not Path(path).is_file():
        return False
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True)
    return probe.returncode == 0 and probe.stdout.strip() == "video"


def videos(agent, data, iv, *, segment_id=None):
    folder = Path(agent._video_base(safe_key(data["session_id"])))
    with exclusive(folder):
        return _videos(agent, data, iv, segment_id=segment_id)


def _videos(agent,data,iv,*,segment_id=None):
    from core.video_submission import Submission, SubmissionUncertain
    from models.video_client import VideoClient
    from core.harness_hooks import adapter_for, adaptive_enabled, TracedClient
    memory = adapter_for(data)
    art=agent._session_artifacts(data)
    adaptive = memory is not None and adaptive_enabled(data)
    previous=prior_rows(art.get("video_generation",{}),("clips",))
    rows=art["reference_generation"]["scenes"]
    clips=[]
    spatial = adaptive and os.getenv("LONGVIDEOHARNESS_SPATIAL") == "1"
    checks = None
    if adaptive:
        from core.harness_cues import SegmentChecks
        checks = SegmentChecks(memory, art.get("script_generation", {}).get("asset_catalog", {}), spatial)
    if adaptive:
        from core.harness_cues import IMAGE, judge, review_render, apply_text, forecast, scoped_notes, reference_tickets, resolve_references, text_ticket, submission_guard
        from longvideoharness.diagnostics.protocol import MODEL
    for ep in art["storyboard"]["episodes"]:
        notes = scoped_notes(memory,forecast(memory,ep["segments"],art,data),ep["episode_number"]) if adaptive else {}
        pending = {}
        if adaptive:
            for planned in ep["segments"]:
                k = planned["segment_id"]
                if segment_id is None or k == segment_id:
                    material = [r for r in rows if r["segment_id"]==k]
                    pending[k] = (text_ticket(memory,planned,art),reference_tickets(memory,planned,material,art,notes,data))
        for seg in ep["segments"]:
            key=safe_key(seg["segment_id"])
            if segment_id is not None and key != segment_id:
                continue
            clip=dict(previous.get(key,{}),id=key,episode=ep["episode_number"],index=seg["segment_number"],
                      name=key,scene_id=seg["scene_id"],duration=seg["total_duration"])
            folder=Path(agent._video_base(safe_key(data["session_id"])))
            folder.mkdir(parents=True,exist_ok=True)
            state=folder/(key+".json")
            if state.is_file():
                saved = json.loads(state.read_text())
                if saved.get("signature") != clip.get("signature") or not clip.get("selected"):
                    clip.update(saved)
            selected=iv.get("selected_clips",{}).get(key)
            if selected:
                if selected not in clip["versions"]:
                    raise ValueError("未知视频版本")
                clip["selected"]=selected
            materials=[r for r in rows if r["segment_id"]==key]
            decision = None
            validate_submission = None
            edit = clip.get("description")
            if adaptive and seg["generation_mode"] == "multiref2v":
                text, references = pending[key]
                original = seg
                seg, edits = apply_text(memory,seg,text)
                if edits and edit and timeline(original,edit)==timeline(original):
                    edit=None
                materials = resolve_references(memory,seg,materials,references)
                decision = memory.select_context(seg,materials,art,notes,
                    lambda path,quote: judge(IMAGE+quote,[path]), MODEL,
                    lambda path: not data.get("non_graphic") or allowed_reference(path,data),protocol=IMAGE)
                if not decision["ready"]:
                    clip.update(status="waiting",missing_references=decision["missing"],harness_decision=decision["seq"])
                    handled = {r["brief"]["look_id"] for r in materials if r["id"] in references}
                    if not any(m["look"] in handled for m in decision["missing"]) and data["video_model"].startswith("wan3.0") and data.get("image_it2i_model"):
                        from core.harness_repair import enqueue
                        if edit == timeline(seg):
                            edit = None
                        loop,request = enqueue(memory,seg,materials,art,notes,data,decision,edit)
                        agent._check_cancel()
                        finished = loop.run(request)
                        outcome = finished["data"]
                        clip.update(repair_request=request,repair_status=outcome["status"],repair_reason=outcome["reason"])
                        if outcome["status"]=="done":
                            result_event=memory.store.get(outcome["result"])["data"]
                            path=result_event.get("path",result_event["media"])
                            if path not in clip.setdefault("versions",[]):
                                clip["versions"].append(path)
                            clip.setdefault("records",{})[path]=result_event["native"]
                            clip["selected"] = path
                            if not usable_video(path):
                                clip.update(status="waiting", selected="", missing_video=path)
                                clips.append(clip)
                                continue
                            clip.update(status="done",description=timeline(seg,edit),
                                        harness_decision=memory.store.get(finished["inputs"][0])["data"]["decision"])
                            clip.pop("missing_references",None)
                            version=memory.store.latest("clip_version",memory.media(clip["selected"]))
                            if version:
                                selection = memory.store.record("clip_selection",key,dict(media=memory.media(path)),inputs=[version])
                                checks.selected(seg,clip,selection)
                                verified = memory.store.get(clip["harness_decision"])["data"]
                                checks.review(clip, review_render(memory,seg,version,edits,{},dict(verified,seq=clip["harness_decision"]),
                                    repaired_requirements=decision["missing"]))
                            save_record(state,clip)
                    clip.setdefault("selected","")
                    agent._report_progress("视频生成",key,None,data={"asset_complete":dict(type="clips",**clip)})
                    clips.append(clip)
                    continue
                clip.pop("missing_references",None)
                clip["harness_decision"] = decision["seq"]
                by_id = {row["id"]:row for row in materials}
                materials = [dict(by_id[c["slot"]],selected=c["path"]) for c in decision["choices"]]
                validate_submission = submission_guard(memory,decision,edits,seg)
                injected, evidence = decision["text"], [decision["seq"]]
            else:
                injected, evidence = memory.video_context(seg,materials) if memory else ([],[])
            prompt,params=video_request(seg,materials,data,edit)
            if injected:
                prompt += "\n<references>\n[Visual references used in this segment]\n" + "\n".join(injected) + "\n</references>"
            if spatial:
                constraints, spatial_inputs = checks.opening(seg,prompt)
                evidence.extend(spatial_inputs)
                if constraints:
                    prompt += "\n<opening_state>\n" + "\n".join(constraints) + "\n</opening_state>"
            if validate_submission:
                validate_submission(dict(params,prompt=prompt))
            sig=signature([prompt,params,seg.get("observation_question")] + (
                [[c["candidate"] for c in decision["choices"]]] if decision else []))
            receipt = folder / (key + "_" + sig + ".pending")
            outstanding = [p for p in folder.glob(key + "_*.pending") if p != receipt]
            if outstanding:
                raise SubmissionUncertain(f"Earlier video submission needs reconciliation: {outstanding[0]}")
            regenerate = key in iv.get("regenerate_clips", [])
            if (not regenerate and not receipt.exists() and sig == clip.get("signature")
                    and (clip.get("selected") or clip.get("missing_video"))
                    and not usable_video(clip.get("selected") or clip["missing_video"])):
                clip.update(status="waiting", missing_video=clip.get("selected") or clip["missing_video"], selected="")
                clips.append(clip)
                continue
            if clip.get("missing_video") and not clip.get("selected") and usable_video(clip["missing_video"]):
                clip.update(selected=clip.pop("missing_video"),status="done")
            if regenerate or receipt.exists() or not clip.get("selected") or sig!=clip.get("signature"):
                agent._check_cancel()
                folder=Path(agent._video_base(data["session_id"]))
                folder.mkdir(parents=True,exist_ok=True)
                path=str(folder/f"{key}_{uuid4().hex}.mp4")
                journal = Submission(receipt, path)
                journal.recover_legacy(memory.store if memory else None)
                path = journal.entry["path"]
                if adaptive and params["model"].startswith("wan"):
                    from config import project_dashscope_key
                    client = VideoClient(dashscope_api_key=project_dashscope_key())
                else:
                    client = VideoClient()
                raw_client = client
                if memory:
                    parents = memory.video_inputs(seg,materials)
                    context_seq = memory.store.record("video_context",key,
                        dict(text=injected,media=[r["selected"] for r in materials]),inputs=parents+evidence)
                    client = TracedClient(client, memory, key, [context_seq],validate_submission)
                def generate(destination):
                    return agent._generate_video_with_doctor(client, prompt=prompt, model=params["model"],
                        llm_model=data["llm_model"], context=dict(segment_id=key,mode=seg["generation_mode"]),
                        save_path=destination, **{k:v for k,v in params.items() if k!="model"})
                used, rewrite = journal.run(raw_client, generate, params["model"])
                if not usable_video(path):
                    journal.save(state="accepted" if journal.entry.get("task_id") else "unknown")
                    raise SubmissionUncertain(f"Rendered video is missing or invalid: {path}")
                record=dict(segment_id=key,scene_id=seg["scene_id"],mode=seg["generation_mode"],params=params,
                            original_prompt=prompt,submitted_prompt=used,rewrite=rewrite,
                            materials=[dict(id=r["id"],role=r["role"],selected=r["selected"],brief=r["brief"]) for r in materials])
                if seg.get("continuity_note") and seg.get("observation_question"):
                    try:
                        record["observation"]=observe(agent,data,path,seg["total_duration"],seg["observation_question"])
                    except Exception as exc:
                        record["observation"]=dict(visible=False,error=str(exc))
                if path not in clip.setdefault("versions",[]):
                    clip["versions"].append(path)
                clip.setdefault("records",{})[path]=record
                clip.update(selected=path,signature=sig,status="done")
                clip.pop("missing_video",None)
                if memory:
                    media = memory.media(path)
                    seq = memory.store.record("video_result",key,dict(media=media,native=record),
                                              inputs=client.success or (
                                                  [journal.entry["attempt"]] if journal.entry.get("store")==str(memory.store.path)
                                                  else [context_seq]))
                    memory.store.record("clip_version",media,dict(media=media),inputs=[seq])
                save_record(state,clip)
                receipt.unlink()
            if memory and clip.get("selected"):
                media = memory.media(clip["selected"])
                version = memory.store.latest("clip_version",media)
                if version is None:
                    version = memory.store.record("clip_version",media,
                        dict(media=media,native=clip.get("records",{}).get(clip["selected"])))
                selection_seq = memory.store.record("clip_selection",key,dict(media=media),inputs=[version])
                if checks:
                    checks.selected(seg,clip,selection_seq)
                if decision and decision["ready"]:
                    checks.review(clip,review_render(memory,seg,version,edits,references,decision))
            clip["description"] = timeline(seg, edit)
            clips.append(clip)
            agent._report_progress("视频生成",key,None,data={"asset_complete":dict(type="clips",**clip)})
    if segment_id is not None and not clips:
        raise ValueError("Unknown segment "+segment_id)
    stage = result(data,dict(clips=clips))
    if checks:
        stage["payload"]["harness_checks"] = checks.finish()
        if checks.requires_review:
            stage.update(stage_completed=False,requires_intervention=True)
    if any(c.get("status")=="waiting" for c in clips):
        stage.update(stage_completed=False,requires_intervention=True)
    return stage
