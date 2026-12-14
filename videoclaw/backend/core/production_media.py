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

from core.media.assets import (
    approved_asset_versions, asset_drawing_prompt, generated_review_prompt,
    image_limit, project_style, source_bindings,
)
from core.media.references import frame_sources, slots
from core.media.video_request import timeline, video_request
from core.production import read_json, render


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


def make_image(agent, data, client, row, category, template, evaluator, brief, sources, force=False, *, variant=False):
    folder=Path("code/result/image")/safe_key(data["session_id"])/"production"/safe_key(row["id"])
    with exclusive(folder):
        state=folder/"material.json"
        if state.exists():
            saved=json.loads(state.read_text())
            if len(saved.get("versions",[]))>len(row.get("versions",[])) or not row.get("signature"):
                edits = {k: row[k] for k in ("description", "user_visual_prompt", "source_refs") if k in row}
                row.update(saved)
                row.update(edits)
        restricted = category == "reference" and data.get("non_graphic")
        if restricted and row.get("selected") and (not Path(row["selected"]).is_file() or not allowed_reference(row["selected"],data)):
            row.update(selected="",status="waiting")
        style = project_style(data) or agent._get_style_prompt(data.get("style") or "realistic")
        purposes = [source.get("purpose",source["name"]) for source in sources]
        spec = None
        if evaluator == "eval_asset":
            spec = asset_drawing_prompt(category, template, style, row.get("user_visual_prompt") or brief, purposes, variant)
        _draw(agent,data,client,row,category,template,evaluator,brief,sources,force,folder,state,style,spec)
        versions = row.get("versions", [])
        if spec is not None:
            versions = [p for p in versions if row.get("records", {}).get(p, {}).get("signature") == row["signature"]]
        budget = folder / "draw_budget.json"
        attempts = json.loads(budget.read_text())["attempts"] if budget.exists() else len(versions)
        missing_review = bool(versions and row.get("records",{}).get(versions[-1],{}).get("review",{}).get("review_error"))
        if row.get("selected") or not versions or (attempts < image_limit(data) and not missing_review):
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
        if spec and not data.get("production_gate"):
            eligible = [file for file in candidates if not row["records"][file]["review"].get("blocking")]
            candidates = eligible or candidates
        reviews = [row["records"][file]["review"] for file in candidates]
        if data.get("production_gate"):
            prompt = generated_review_prompt(category,evaluator,row.get("user_visual_prompt") or brief,style,selection=True)
            attachments = candidates
        else:
            reference_context = "" if spec else "Reference purposes: " + json.dumps(purposes, ensure_ascii=False) + "\nFilm style: " + style
            prompt = render("reference","eval_candidates", purpose=category, brief=spec or brief,
                            count=len(candidates), reviews=reviews, reference_context=reference_context)
            attachments = paths + candidates
        assessment_key = signature([prompt, candidates, data["vlm_model"]])
        try:
            assessment = row.get("selection_review") if row.get("assessment_key") == assessment_key else None
            if not assessment:
                assessment = review_json(prompt,attachments,data)
            index = assessment.get("candidate")
            if type(index) is not int or not 1 <= index <= len(candidates) or type(assessment.get("usable")) is not bool:
                raise ValueError("候选素材复核结果无效")
        except Exception as exc:
            row["selection_error"] = str(exc)
            if data.get("production_gate") and attempts >= image_limit(data):
                from core.production_gate import note
                candidates = [f for f in candidates if Path(f).is_file()]
                if candidates:
                    def penalty(f):
                        review = row["records"][f]["review"]
                        if row["records"][f].get("review_inputs") != [f]:
                            return (True, True, float("inf"))
                        return (bool(review.get("review_error")),bool(review.get("blocking")),
                                len(review.get("issues") or []))
                    best = min(reversed(candidates), key=penalty)
                    row.update(selected=best,status="done",selection_reason="best_available_after_comparison_error",
                               budget_exhausted=True)
                    note(data,"image_selection",row["id"],dict(selected=best,reason=row["selection_reason"],
                         remaining=row["records"][best]["review"],comparison_error=str(exc)))
            elif spec:
                row.update(selected="", status="waiting", selection_reason="review_error")
            elif data.get("image_budget_fallback", "best_available") == "best_available":
                from PIL import Image
                for file in reversed(candidates):
                    try:
                        with Image.open(file) as image:
                            image.verify()
                    except (OSError, ValueError):
                        continue
                    row.update(selected=file,status="done",selection_reason="latest_decodable_after_review_error",
                               budget_exhausted=attempts >= image_limit(data))
                    break
            save_record(state,row)
            return
        if spec and not data.get("production_gate") and reviews[index-1].get("blocking"):
            assessment = dict(assessment, usable=False,
                              remaining_issues=reviews[index-1].get("issues") or assessment.get("remaining_issues", []))
        row.update(selection_review=assessment, assessed_versions=candidates, assessment_key=assessment_key,
                   budget_exhausted=attempts >= image_limit(data))
        if spec:
            row["recommended_candidate"] = candidates[index-1]
            if not assessment["usable"] and not data.get("production_gate"):
                row.update(selected="", status="waiting", selection_reason="no_usable_candidate")
                save_record(state,row)
                return
        if assessment["usable"] or data.get("image_budget_fallback", "best_available") == "best_available":
            row.update(selected=candidates[index-1],status="done",
                       selection_reason="usable_after_comparison" if assessment["usable"] else "best_available_with_issues")
            if data.get("production_gate"):
                from core.production_gate import note
                note(data,"image_selection",row["id"],dict(selected=row["selected"],reason=row["selection_reason"],
                     review_inputs=candidates, remaining=assessment.get("remaining_issues",[]),comparison=assessment))
        save_record(state,row)



def _draw(agent,data,client,row,category,template,evaluator,brief,sources,force,folder,state,style,spec):
    sid = data["session_id"]
    ratio=data.get("video_ratio","16:9")
    paths = [s["selected"] for s in sources]
    source_hashes = {p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in paths if p and Path(p).is_file()}
    descriptions = [s.get("purpose",s["name"]) for s in sources]
    if any(not p or not Path(p).is_file() for p in paths):
        raise ValueError(f"缺少已选素材 {row['name']}")
    model = data["image_it2i_model" if paths else "image_t2i_model"]
    key = signature([category,template,brief,paths,style,ratio,model,row.get("user_visual_prompt")])
    if spec:
        key = signature([spec, [(p, source_hashes[p]) for p in paths], ratio, model])
    if row.get("signature")==key and row.get("selected") and Path(row["selected"]).is_file() and not force:
        return
    budget_file=folder/"draw_budget.json"
    budget = json.loads(budget_file.read_text()) if budget_file.exists() else {}
    used = budget.get("attempts", len(row.get("versions", [])))
    history = budget.get("attempts_by_spec", {})
    if spec and budget.get("signature") != key:
        if budget.get("signature"):
            history[budget["signature"]] = used
        used = used if data.get("production_gate") else history.get(key, 0)
        save_record(budget_file,dict(attempts=used,limit=image_limit(data),signature=key,attempts_by_spec=history))
    if spec and row.get("signature") != key:
        for field in ("style_fix", "selection_review", "assessment_key", "recommended_candidate",
                      "assessed_versions", "selection_error", "selection_reason", "budget_exhausted"):
            row.pop(field, None)
        row.update(signature=key, selected="", status="waiting")
        save_record(state, row)
    if used>=image_limit(data):
        if key!=row.get("signature"):
            row.update(selected="",status="waiting")
        row["budget_exhausted"]=True
        return
    row.update(signature=key, selected="", status="waiting")
    feedback=row.get("style_fix", "")
    for attempt in range(used+1,image_limit(data)+1):
        agent._check_cancel()
        if spec:
            prompt = spec + ("\n<feedback>\n" + str(feedback) + "\n</feedback>" if feedback else "")
        else:
            prompt = render(category,template,style=style,brief=row.get("user_visual_prompt") or brief,sources=descriptions,feedback=feedback)
        restricted = category == "reference" and data.get("non_graphic")
        if restricted:
            prompt += "\n" + render("storyboard","non_graphic")
        save_record(budget_file,dict(attempts=attempt,limit=image_limit(data),signature=key,attempts_by_spec=history))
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
        if data.get("production_gate"):
            review_prompt = generated_review_prompt(category,evaluator,row.get("user_visual_prompt") or brief,style)
            attachments = [file]
        else:
            review_prompt=render("character" if evaluator=="eval_asset" else "reference", evaluator,
                                 brief=spec or brief,sources=descriptions,style=style)
            attachments = paths + [file]
        try:
            review=review_json(review_prompt,attachments,data)
            if type(review.get("is_acceptable")) is not bool:
                raise ValueError("评审缺少合格标记")
            if spec and "blocking" in review:
                if type(review["blocking"]) is not bool:
                    raise ValueError("评审的 blocking 必须是布尔值")
                if review["blocking"]:
                    review["is_acceptable"] = False
        except Exception as exc:
            review=dict(is_acceptable=False,issues=[str(exc)],review_error=str(exc),suggested_fix="")
        if restricted and not allowed_reference(file,data):
            review.update(is_acceptable=False,visual_constraint_failed=True,suggested_fix=render("storyboard","non_graphic"))
        row.setdefault("versions",[]).append(file)
        row.setdefault("records",{})[file]=dict(prompt=prompt,model=model,sources=paths,source_hashes=source_hashes,review=review,signature=key)
        if data.get("production_gate"):
            from core.production_gate import note
            row["records"][file]["review_inputs"] = [file]
            note(data,"reference" if category=="reference" else "design",row["id"],
                 dict(attempt=attempt,limit=image_limit(data),artifact_version=file,
                      evaluator=evaluator,expected=brief,generation_sources=paths,review_inputs=[file],review=review))
        row["visual_prompt"]=prompt
        if review["is_acceptable"]:
            row.update(selected=file,status="done")
            if spec:
                for field in ("selection_review", "assessment_key", "assessed_versions", "selection_error", "recommended_candidate", "selection_reason"):
                    row.pop(field, None)
            save_record(state,row)
            return
        save_record(state,row)
        if review.get("review_error"):
            return
        feedback=review.get("suggested_fix") or review.get("issues") or brief


def review_asset_set(data, rows, folder):
    if len(rows) < 2:
        return {}
    issues = _review_asset_versions(data, rows, folder, {})
    alternatives = {}
    for row in rows:
        if row["id"] not in issues:
            continue
        approved = set(approved_asset_versions(row))
        versions = [v for v in row["versions"] if v in approved and Path(v).is_file()]
        if len(versions) > 1:
            alternatives[row["id"]] = versions
    if alternatives:
        reconsidered = _review_asset_versions(data, rows, folder, alternatives)
        issues.update({key: issue for key, issue in reconsidered.items() if key in alternatives})
    return issues


def _review_asset_versions(data, rows, folder, alternatives):
    from PIL import Image, ImageDraw, ImageOps
    entries = []
    paths = []
    for row in rows:
        for version in alternatives.get(row["id"], [row["selected"]]):
            if not Path(version).is_file():
                continue
            paths.append(version)
            entries.append(dict(number=len(paths), id=row["id"], name=row["name"],
                                description=row.get("user_visual_prompt") or row["description"], selected=version == row["selected"]))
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
        feedback = ""
        choices = {}
        for entry in entries:
            choices.setdefault(entry["id"], []).append(entry["number"])
        for attempt in range(3):
            answer = review_json(prompt + feedback, sheets, data)
            if isinstance(answer, list):
                if len(answer) == 1 and isinstance(answer[0], dict) and "issues" in answer[0]:
                    answer = answer[0]
                else:
                    answer = {"issues": answer}
            issues = {}
            if isinstance(answer, dict) and isinstance(answer.get("issues"), list):
                for issue in answer["issues"]:
                    if not isinstance(issue, dict):
                        break
                    key, index, fix = (issue.get(k) for k in ("id", "best", "fix"))
                    if (not isinstance(key, str) or key in issues or type(index) is not int
                            or index not in choices.get(key, ()) or not isinstance(fix, str)
                            or type(issue.get("blocking", False)) is not bool or (issue.get("blocking") and not fix.strip())):
                        break
                    issues[key] = dict(best=paths[index-1], fix=fix.strip(), blocking=issue.get("blocking", False))
                else:
                    break
            feedback = ("\nReturn {\"issues\":[{\"id\":...,\"best\":integer,\"fix\":string}]}. "
                        "Each reported asset ID must use one of its own global image numbers: "
                        + json.dumps(choices,ensure_ascii=False))
        else:
            raise ValueError("资产联合评审未返回可核验的素材及候选编号")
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
            refs = source_bindings(catalog, previous)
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
            prior_description = prior_plan.get("asset_catalog", {}).get(key, {}).get("description")
            description = saved.get("description")
            if not description or description == prior_description:
                description = asset["description"]
            edit = iv.get("update_descriptions", {}).get(group, {}).get(key)
            if edit:
                description = (edit.get("description") if isinstance(edit, dict) else edit) or description
            row = dict(saved, id=key, name=asset["name"] + " · " + asset["look"],
                       description=description,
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
            template = "prop" if category == "prop" else "production_base"
            brief = row["description"]
            if category in ("character", "prop"):
                brief = dict(name=asset["name"], description=brief)
                if category == "character" and asset.get("species"):
                    brief["species"] = asset["species"]
            make_image(agent, data, client, row, category, template, "eval_asset", brief, sources, force, variant=bool(base))
            if key in pinned and row.get("records", {}).get(pinned[key], {}).get("signature") != row.get("signature") and key not in iv.get("select_" + asset["group"], {}):
                pinned.pop(key)
            if key in pinned:
                if pinned[key] not in row.get("versions", []):
                    raise ValueError("未知素材版本")
                row.update(selected=pinned[key], status="done")

        for key in done:
            draw(key, key in iv.get("regenerate_" + catalog[key]["group"], []))
        issues = {}
        while done and all(row.get("selected") for row in done.values()):
            issues = review_asset_set(data, done.values(), folder)
            if data.get("production_gate"):
                from core.production_gate import note
                for key, issue in issues.items():
                    note(data,"design_set",key,dict(artifact_version=done[key]["selected"],review=issue))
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
                if key not in pinned and (catalog[key]["base"] in changed or (fix and attempts < image_limit(data))):
                    draw(key, True)
                    redrawn = True
                elif issue and issue.get("blocking") and key not in iv.get("select_" + catalog[key]["group"], {}):
                    if data.get("production_gate"):
                        row.update(selected=issue["best"],status="done",selection_reason="best_available_with_set_issue")
                    else:
                        row.update(selected="", status="waiting", recommended_candidate=issue["best"],
                                   selection_reason="blocked_in_set_review")
                if row.get("selected") != prior:
                    changed.add(key)
                save_record(folder / key / "material.json", row)
            if not redrawn:
                break
        rows = {group:[row for key,row in done.items() if catalog[key]["group"] == group] for group in groups}
        from core.harness_hooks import adapter_for
        memory = adapter_for(data)
        if memory:
            selected = memory.assets(rows)
            from core.harness_hooks import adaptive_enabled
            if selected and adaptive_enabled(data):
                from longvideoharness.diagnostics.detection.references import schedule
                schedule(memory.store,"asset",selected.values(),memory.media_root)
        return result(data, rows, style_issues=issues, **({"asset_plan":plan} if plan else {}))


def materials(agent,data,client,iv):
    art=agent._session_artifacts(data)
    images=prior_rows(art["character_design"],("characters","settings","props"))
    previous=prior_rows(art.get("reference_generation",{}),("scenes",))
    items=[]
    from core.harness_hooks import adaptive_enabled, adapter_for
    memory = adapter_for(data) if adaptive_enabled(data) else None
    if memory:
        from longvideoharness.diagnostics.repair.cues import forecast, warm_references, text_ticket
    for ep in art["storyboard"]["episodes"]:
        forecast_job = forecast(memory,ep["segments"],art,data) if memory else None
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
                    candidates = approved_asset_versions(source)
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
                if memory and role!="entity" and row.get("selected"):
                    from longvideoharness.diagnostics.detection.references import schedule
                    board_seq,material_seq = memory.video_inputs(seg,[row])
                    schedule(memory.store,"material",[material_seq],memory.media_root,board=board_seq)
                if memory and role=="entity":
                    warm_references(memory,forecast_job,seg,[row],art,data)
    return result(data,dict(scenes=items),**({"non_graphic_checked":True} if data.get("non_graphic") and all(r.get("selected") for r in items) else {}))


# MSVBench stores a whole published shot inside an action unit. In older
# storyboards the visual description can omit the original quoted line.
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
    if adaptive:
        data=dict(data,_film_dispatch=True)
    previous=prior_rows(art.get("video_generation",{}),("clips",))
    rows=art["reference_generation"]["scenes"]
    clips=[]
    memory_mode = os.getenv("LONGVIDEOHARNESS_MEMORY") if memory else None
    if memory_mode in ("shadow", "on"):
        from core.production import capabilities
        from longvideoharness.adapters.shot_video import index_designs, prepare
        caps = capabilities(data)
        if memory_mode == "on":
            index_designs(memory, art.get("character_design", {}))
    spatial = adaptive and os.getenv("LONGVIDEOHARNESS_SPATIAL") == "1"
    checks = None
    if adaptive:
        from longvideoharness.diagnostics.repair.cues import SegmentChecks
        checks = SegmentChecks(memory, art.get("script_generation", {}).get("asset_catalog", {}), spatial)
        checks.structured = memory_mode == "on"
    if adaptive:
        from longvideoharness.diagnostics.repair.cues import baseline_rows, review_render, apply_text, forecast, scoped_notes, reference_tickets, select_available, text_ticket, submission_guard, warm_references
        from longvideoharness.adaptive import fingerprint
    for ep in art["storyboard"]["episodes"]:
        forecast_job = forecast(memory,ep["segments"],art,data) if adaptive else None
        pending = {}
        if adaptive:
            for planned in ep["segments"]:
                k = planned["segment_id"]
                if segment_id is None or k == segment_id:
                    material = [r for r in rows if r["segment_id"]==k]
                    pending[k] = text_ticket(memory,planned,art)
                    if planned["generation_mode"]=="multiref2v":
                        warm_references(memory,forecast_job,planned,material,art,data)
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
            shot_context = None
            if memory_mode == "shadow":
                try:
                    prepare(memory, seg, materials, model=caps["model"], media_slots=caps["max_images"],
                            eligible=(lambda _: False) if data.get("non_graphic") else None)
                except Exception as exc:
                    memory.store.record("shot_shadow_error", key, dict(error=type(exc).__name__))
            if memory_mode == "on":
                # The editor stores the default timeline as text. Treat only actual edits
                # as custom prompts, otherwise a resumed silent clip loses its audio instruction.
                if edit and edit == timeline(seg):
                    edit = None
                if adaptive and seg["generation_mode"] == "multiref2v":
                    materials = baseline_rows(memory, seg, materials, art, data)
                prior = [s["segment_id"] for s in ep["segments"] if s["segment_number"] < seg["segment_number"]]
                seg, materials, shot_context = prepare(memory, seg, materials, model=caps["model"],
                    media_slots=caps["max_images"], pin=True, regenerate=key in iv.get("regenerate_clips", []),
                    prior=prior, variant=[adaptive, spatial, data.get("non_graphic")],
                    checks=checks if spatial else None,
                    eligible=(lambda p: allowed_reference(p, data)) if data.get("non_graphic") else None)
            if adaptive and seg["generation_mode"] == "multiref2v":
                original = seg
                # Key by the intended native request, not by optional work that completes later.
                if edit and ((not clip.get("best3_custom_edit") and edit==clip.get("best3_description")) or timeline(original,edit)==timeline(original)):
                    edit=None
                if not shot_context:
                    materials=baseline_rows(memory,original,materials,art,data)
                base_prompt,base_params=video_request(original,materials,data,edit)
                from hashlib import sha256
                media_versions=[sha256(Path(r["selected"]).read_bytes()).hexdigest() for r in materials]
                pin_inputs=[key,original,base_prompt,base_params,media_versions,data.get("non_graphic"),spatial]
                if shot_context:
                    pin_inputs.append(shot_context["constraints"])
                pin_key=fingerprint(pin_inputs)
                saved_pin=memory.store.latest("best3_submission",pin_key)
                if saved_pin and key not in iv.get("regenerate_clips",[]):
                    pinned=memory.store.get(saved_pin)["data"]
                    seg,edits,decision=pinned["segment"],pinned["edits"],pinned["decision"]
                else:
                    notes=scoped_notes(memory,forecast_job,ep["episode_number"])
                    references=reference_tickets(memory,seg,materials,art,notes,data)
                    seg,edits=apply_text(memory,seg,pending[key]) if not edit else (seg,[])
                    decision=select_available(memory,seg,materials,notes,data,references)
                    pinned=None
                clip.pop("missing_references",None)
                clip["best3_custom_edit"]=bool(edit)
                clip["best3_description"]=timeline(seg,edit)
                clip["harness_decision"] = decision["seq"]
                by_id = {row["id"]:row for row in materials}
                materials = [dict(by_id[c["slot"]],selected=c["path"]) for c in decision["choices"]]
                validate_submission = submission_guard(memory,decision,edits,seg)
                injected, evidence = decision["text"], [decision["seq"]]
            elif shot_context:
                injected, evidence = [], []
            else:
                injected, evidence = memory.video_context(seg,materials) if memory else ([],[])
            if shot_context:
                injected = list(dict.fromkeys([*shot_context["constraints"], *injected]))
                evidence.append(shot_context["seq"])
            prompt,params=video_request(seg,materials,data,edit)
            if injected:
                prompt += "\n<references>\n[Visual references used in this segment]\n" + "\n".join(injected) + "\n</references>"
            constraints, spatial_inputs = [], []
            if spatial and not shot_context:
                opening_key=fingerprint([key,seg,prompt,params])
                prior_opening=memory.store.latest("best3_opening",opening_key)
                if decision and pinned:
                    constraints, spatial_inputs = pinned["opening"],pinned["opening_inputs"]
                elif prior_opening and key not in iv.get("regenerate_clips",[]):
                    prior=memory.store.get(prior_opening)
                    constraints,spatial_inputs=prior["data"]["constraints"],prior["inputs"]
                else:
                    constraints, spatial_inputs = checks.opening(seg,prompt)
                    memory.store.record("best3_opening",opening_key,dict(constraints=constraints),inputs=spatial_inputs)
                evidence.extend(spatial_inputs)
                if constraints:
                    prompt += "\n<opening_state>\n" + "\n".join(constraints) + "\n</opening_state>"
            if validate_submission:
                validate_submission(dict(params,prompt=prompt))
                if not pinned:
                    memory.store.record("best3_submission",pin_key,dict(segment=seg,edits=edits,decision=decision,
                        opening=constraints,opening_inputs=spatial_inputs),inputs=[decision["seq"],*spatial_inputs])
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
                    submission_context = dict(text=injected,media=[r["selected"] for r in materials])
                    if shot_context and shot_context["additions"]:
                        submission_context["supplements"] = shot_context["additions"]
                    context_seq = memory.store.record("video_context",key,submission_context,inputs=parents+evidence)
                    client = TracedClient(client, memory, key, [context_seq],validate_submission,review_references=adaptive)
                def generate(destination):
                    if data.get("production_gate"):
                        client.generate_video(prompt=prompt,save_path=destination,**params)
                        return prompt,None,None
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
                        if adaptive:
                            from longvideoharness.cue_ahead import cue,ready_version
                            duration,question=seg["total_duration"],seg["observation_question"]
                            observation=cue(memory.store,"clip-observation",[path,duration,question,data.get("vlm_model")],
                                lambda _,p=path,t=duration,q=question:observe(agent,data,p,t,q))
                            ready=ready_version(memory.store,observation)
                            record["observation"]=ready["data"] if ready else dict(status="pending",task=observation[0])
                        else:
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
            if data.get("production_gate") and clip.get("selected"):
                from core.production_gate import review_clip
                review_clip(data,seg,clip,state,agent)
            clip.pop("film_review",None)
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
                    ticket=review_render(memory,seg,version,edits,{},decision,repaired_requirements=decision["repairs"])
                    checks.review(clip,ticket)
                    if not selected:
                        from longvideoharness.diagnostics.repair.film import register_review
                        register_review(memory.store,seg,clip,version,ticket)
                    else:
                        clip.pop("best3_video",None)
                        clip.pop("film_review",None)
            clip["description"] = timeline(seg, edit)
            clips.append(clip)
            agent._report_progress("视频生成",key,None,data={"asset_complete":dict(type="clips",**clip)})
    if segment_id is not None and not clips:
        raise ValueError("Unknown segment "+segment_id)
    stage = result(data,dict(clips=clips))
    if checks:
        stage["payload"]["harness_checks"] = checks.finish()
    if any(c.get("status")=="waiting" for c in clips):
        stage.update(stage_completed=False,requires_intervention=True)
    return stage
