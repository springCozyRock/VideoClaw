"""Resolve scene identities, reusable looks and image ownership before drawing."""
from copy import deepcopy
import hashlib
import json
import re
from pathlib import Path

from core.production import catalog, render, validated_ask
from core.production_media import review_json, safe_key, save_record, signature


class ReadParagraphs(Exception):
    """The designer requested source evidence before committing to a catalog."""


GROUPS = {"characters": "character_id", "settings": "setting_id", "props": "prop_id"}


def collect_images(agent, data, script):
    images = {}
    for asset in script.get("asset_catalog", {}).values():
        sources = asset.get("source_refs") or []
        if not sources and asset.get("reference_file"):
            sources = [dict(path=asset["reference_file"], sha256=asset["reference_sha256"], purpose=asset["name"])]
        for source in sources:
            row = images.setdefault(source["path"], dict(owners=[], sha256=source["sha256"]))
            if row["sha256"] != source["sha256"]:
                raise ValueError("用户图片指纹冲突")
            row["owners"].append(dict(entity_id=asset["entity_id"], purpose=source["purpose"]))
    for path in agent._session_meta(data).get("reference_files", []):
        images.setdefault(path, dict(owners=[]))
    for path, row in images.items():
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        if row.get("sha256", digest) != digest:
            raise ValueError("用户图片内容与来源记录不一致")
        row["sha256"] = digest
    return [dict(path=path, **row) for path, row in images.items()]


def reference_style(clip, brief, data, folder):
    from core.story_materials import clip_frames
    import tempfile
    duration = clip["duration"]
    times = [round(duration * ratio, 3) for ratio in (.1, .35, .6, .85)]
    prompt = render("character", "video_style", times=times, brief=brief, purpose=clip["purpose"])
    digest = hashlib.sha256(Path(clip["path"]).read_bytes()).hexdigest()
    cache = folder / ("video_style_" + signature([digest, prompt, data["vlm_model"]]) + ".json")
    if cache.is_file():
        return json.loads(cache.read_text())["style"]
    with tempfile.TemporaryDirectory() as temp:
        frames = clip_frames(clip, times, temp)
        result = review_json(prompt, frames, data)
    if not isinstance(result, dict) or not isinstance(result.get("style"), str) or not result["style"].strip():
        raise ValueError("参考视频缺少有效的画风描述")
    save_record(cache, result)
    return result["style"]


def plan_assets(agent, data, script, folder):
    images = collect_images(agent, data, script)
    inventory = [dict(image=i, name=Path(row["path"]).name, owners=row["owners"])
                 for i,row in enumerate(images, 1)]
    story = any("paragraphs" in ep for ep in script["episodes"])
    template = "story_assets" if story else "asset_plan"
    scenes = [scene for ep in script["episodes"] for scene in ep.get("scenes", [])]
    seeds = {group:script.get(group, []) for group in GROUPS}
    user_input = data.get("user_textbox_input") or data.get("idea", "")
    register = {row.get("path"): row for row in script.get("material_register", []) if row.get("path")}
    observations = []
    pending = []
    for i, image in enumerate(images, 1):
        material = register.get(image["path"], {})
        if material.get("purpose"):
            inventory[i-1]["purpose"] = material["purpose"]
        if "observation" in material and material["sha256"] == image["sha256"]:
            observations.append(dict(image=i, evidence=material["observation"]["visual"]))
        else:
            pending.append(i)
    if pending:
        attachments = [dict(inventory[n-1], image=i) for i,n in enumerate(pending, 1)]
        prompt = render("character", "bind_sources", images=attachments, brief=user_input,
                        names={g:[e["name"] for e in group] for g,group in seeds.items()})
        key = signature([prompt, [images[n-1]["sha256"] for n in pending], data["vlm_model"]])
        cache = folder / ("image_observations_" + key + ".json")
        observed = json.loads(cache.read_text()) if cache.exists() else review_json(prompt,[images[n-1]["path"] for n in pending],data)
        rows = observed["images"]
        if sorted(o["image"] for o in rows) != list(range(1,len(pending)+1)):
            raise ValueError("参考图观察未逐张覆盖输入")
        observations.extend(dict(o, image=pending[o["image"]-1]) for o in rows)
        if not cache.exists():
            save_record(cache, observed)

    source_ids = {s["source_setting_id"] for s in scenes if s.get("source_setting_id")}
    locations = {}
    if len(source_ids) > 1:
        # Imported labels can describe time-of-day as if it were a new entity.
        # Compare geography on its own before the larger production plan.
        def check_locations(answer):
            mapping = {}
            for place in answer["locations"]:
                members = place["source_ids"]
                if place["setting_id"] not in members or not place["name"].strip():
                    raise ValueError("Use one original ID and a common name for each physical location")
                for member in members:
                    if member in mapping:
                        raise ValueError(f"Duplicate source location: {member}")
                    mapping[member] = dict(setting_id=place["setting_id"], name=place["name"])
            if set(mapping) != source_ids:
                raise ValueError(f"Location coverage must exactly match {sorted(source_ids)}")
            return mapping
        settings = [dict(id=s["setting_id"], name=s["name"], description=s["description"])
                    for s in seeds["settings"] if s["setting_id"] in source_ids]
        locations = validated_ask(agent, data, "physical_locations", check_locations, category="character",
                                  catalog=dict(settings=settings))
    planning_scenes = []
    shot_visuals = {}
    for scene in scenes:
        row = dict(scene)
        if scene.get("source_setting_id"):
            # The benchmark packages script, prompt and camera in every shot.
            # Read action and setting for asset design. Storyboarding uses the full source.
            descriptions = []
            for line in scene["content"].splitlines():
                match = re.search(r"\[MSVBench shot \d+\] (.*?)(?:</action>)?$", line)
                if match:
                    shot = json.loads(match[1])
                    description = shot["script"]["description"]
                    if shot.get("prompt"):
                        shot_visuals.setdefault(scene["scene_id"], []).append(shot["prompt"])
                    # A published shot appends its camera direction after the setting.
                    # Match a section label, so dialogue mentioning a camera stays intact.
                    visual = re.split(r"(?:^|(?<=[.!?。！？])\s+|\n\s*)Camera\s*[:：]",
                                      description, maxsplit=1, flags=re.IGNORECASE)
                    descriptions.append(visual[0].rstrip())
            if descriptions:
                row["content"] = "\n".join(descriptions)
        if scene.get("source_setting_id") in locations:
            row["physical_location"] = locations[scene["source_setting_id"]]
        planning_scenes.append(row)

    source_text = "\n".join([user_input, *(s["content"] for s in scenes)])

    previous_plan = {}
    episode_versions = {}
    state_path = folder / "story_catalog_state.json"
    state = {}
    if story:
        from core.entity_intake import story_evidence
        episodes = script["episodes"]
        episode_versions = {str(ep["episode_number"]):signature(ep["paragraphs"]) for ep in episodes}
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        source_text = "\n".join([user_input, *(ep["content"] for ep in episodes)])
    elif script.get("entity_clues"):
        clues = script["entity_clues"]
        for row in planning_scenes:
            row["source_props"] = [p for p in clues.get("props", []) if p["shot"] in row.get("shot_ids", [])]

    def validate(plan):
        if story and isinstance(plan,dict) and "read_paragraphs" in plan:
            requested = plan["read_paragraphs"]
            if (not isinstance(requested,list) or not requested or
                    any(not isinstance(pid,str) or pid not in paragraph_text for pid in requested)
                    or "requested_excerpts" in values["evidence"]):
                raise ValueError("Use available paragraph IDs once; then return the catalog")
            raise ReadParagraphs(requested)
        plan = deepcopy(plan)
        if not isinstance(plan["visual_style"],str) or not plan["visual_style"].strip():
            raise ValueError("Missing project visual_style")
        if previous_plan:
            # Preserve established rows even when the response contains only additions.
            for group, field in GROUPS.items():
                current = {e[field]:e for e in plan[group]}
                if len(current) != len(plan[group]):
                    raise ValueError(f"Duplicate ID in {group}")
                for old in previous_plan[group]:
                    key = old[field]
                    updated = current.get(key,old)
                    if updated["name"] != old["name"]:
                        raise ValueError(f"Existing ID {key} belongs to {old['name']}")
                    known = {look["look_id"]:look for look in old.get("looks",[])}
                    extras = [look for look in updated.get("looks",[]) if look.get("look_id") not in known]
                    current[key] = dict(old, looks=[*known.values(),*extras])
                plan[group] = list(current.values())
            plan["visual_style"] = previous_plan["visual_style"]
        ids = set()
        for group, field in GROUPS.items():
            for entity in plan[group]:
                key = safe_key(entity[field])
                if key in ids or not entity["name"].strip() or not entity["description"].strip():
                    raise ValueError("Duplicate entity ID or missing appearance description")
                ids.add(key)
                # Some models include the explicitly numbered base in the
                # looks array. Preserve its description under that same ID.
                looks = entity.get("looks", [])
                base = [look for look in looks if look.get("look_id") == key+"_00"]
                if len(base) > 1:
                    raise ValueError(f"Multiple _00 base looks for {key}")
                if base:
                    entity["description"] += " " + base[0]["description"]
                    entity["looks"] = [look for look in looks if look is not base[0]]
                for look in entity.get("looks", []):
                    if "evidence" not in look and "source_excerpt" in look:
                        look["evidence"] = look.pop("source_excerpt")
                    if not all(isinstance(look.get(k), str) and look[k].strip()
                               for k in ("name", "description", "evidence")):
                        raise ValueError("Each variant requires nonempty name, description and evidence fields")
                    excerpts = re.split(r"(?:\.{3,}|…+|[。\n])", look["evidence"])
                    if look["evidence"] not in source_text and not any(
                        len(part.strip()) >= 5 and part.strip() in source_text for part in excerpts
                    ):
                        raise ValueError(f"Quote the script or user verbatim for the variant of {entity['name']}; put the ordinary look in the base.")
        for group, field in GROUPS.items():
            for entity in plan[group]:
                for n,look in enumerate(entity.get("looks",[]), 1):
                    expected = f"{entity[field]}_{n:02d}"
                    if look.setdefault("look_id",expected) != expected:
                        raise ValueError(f"Describe the base look of {entity['name']} in description. Start looks at {entity[field]}_01.")
        assets = catalog(deepcopy(plan))
        if not plan["settings"]:
            raise ValueError("Supply the filming location in the asset catalog")
        scene_bindings = {}
        if not story:
            bases = {a["entity_id"]:key for key,a in assets.items() if not a["base"]}
            states = {}
            for scene in plan["scenes"]:
                sid = scene["scene_id"]
                refs = scene["assets"]
                if sid in states or not isinstance(refs,list) or not refs:
                    raise ValueError(f"Duplicate scene or missing assets: {sid}")
                refs = [bases.get(k,k) for k in refs]
                unknown = [k for k in refs if k not in assets]
                if unknown:
                    raise ValueError(f"Unknown looks {unknown} in {sid}. Available IDs: {list(assets)}")
                places = [assets[k]["entity_id"] for k in refs if assets[k]["group"]=="settings"]
                if scene["setting_id"] not in places or len(set(refs)) != len(refs):
                    raise ValueError(f"Include a look for main setting {scene['setting_id']} in {sid} and remove duplicate refs. Received {refs}")
                # Keep the declared filming location first, including for older consumers.
                refs.sort(key=lambda k: assets[k]["entity_id"] != scene["setting_id"])
                states[sid] = dict(setting_id=scene["setting_id"], assets=refs, time=scene["time"], appearance=scene["appearance"])
            if set(states) != {s["scene_id"] for s in scenes}:
                raise ValueError(f"Use exactly these scene IDs: {[s['scene_id'] for s in scenes]}. Received {list(states)}. Do not give paragraphs or shots separate scene IDs.")
            owners = {}
            missing_cast = []
            for scene in scenes:
                original = scene.get("source_setting_id")
                resolved = states[scene["scene_id"]]["setting_id"]
                if original in locations and resolved != locations[original]["setting_id"]:
                    raise ValueError(f"Use physical_location {locations[original]} in {scene['scene_id']} and remove duplicate spaces")
                if original and owners.setdefault(original, resolved) != resolved:
                    raise ValueError(f"Scenes with source location {original} point to different entities")
                cast = {assets[k]["entity_id"] for k in states[scene["scene_id"]]["assets"]}
                missing = sorted(set(scene.get("cast_ids", [])) - cast)
                if missing:
                    missing_cast.append(dict(scene_id=scene["scene_id"], required_character_ids=missing,
                                             published_shot_prompts=shot_visuals.get(scene["scene_id"], [])))
            if missing_cast:
                raise ValueError("Include a look for each missing source character in the scene assets. "
                                 "Use the published visuals to describe their appearance in the scene: "
                                 + json.dumps(missing_cast, ensure_ascii=False))
            used_looks = {key for state in states.values() for key in state["assets"]}
            unused = [f"{key} {asset['look']}" for key,asset in assets.items() if asset["base"] and key not in used_looks]
            if unused:
                raise ValueError(f"No scenes reference these variants: {unused}. Check scene look IDs and merge duplicate base looks.")
            used_places = {assets[k]["entity_id"] for state in states.values() for k in state["assets"]
                          if assets[k]["group"] == "settings"}
            if any(p["setting_id"] not in used_places for p in plan["settings"]):
                raise ValueError("Remove settings not used in any scene")
            for place in plan["settings"]:
                place["source_ids"] = [src for src,dst in owners.items() if dst==place["setting_id"]]
            scene_bindings["scenes"] = states
        bound = set()
        for binding in plan["bindings"]:
            number, key, use = binding["image"], binding["look_id"], binding["purpose"]
            if type(number) is not int or not 1 <= number <= len(images) or key not in assets or not use.strip():
                raise ValueError("Invalid reference image binding")
            image = images[number-1]
            assets[key].setdefault("source_refs",[]).append(dict(path=image["path"], sha256=image["sha256"],purpose=use))
            bound.add((number,assets[key]["entity_id"]))
        if previous_plan:
            for key, old_asset in previous_plan["asset_catalog"].items():
                if old_asset.get("source_refs"):
                    assets[key]["source_refs"] = old_asset["source_refs"]
                    for ref in old_asset["source_refs"]:
                        for i,image in enumerate(images,1):
                            if (image["path"],image["sha256"]) == (ref["path"],ref["sha256"]):
                                bound.add((i,old_asset["entity_id"]))
        for i,image in enumerate(images,1):
            if any((i,o["entity_id"]) not in bound for o in image["owners"]):
                raise ValueError("Retain the user-specified entity for each assigned image")
        return dict(visual_style=plan["visual_style"], asset_catalog=assets, **scene_bindings,
                    **{g:plan[g] for g in GROUPS},
                    **({"episode_versions":episode_versions} if story else {}))

    style = data.get("style") or script.get("visual_style", "")
    for clip in data.get("video_references") or []:
        observation = register.get(clip["path"], {}).get("observation")
        style += "\n" + (observation["visual"] if observation else reference_style(clip, user_input, data, folder))
    values = dict(catalog=seeds, scenes=dict(required_scene_ids=[s["scene_id"] for s in scenes], items=planning_scenes), brief=user_input, style=style.strip(),
                  images=inventory, observations=observations)
    if story:
        values.pop("scenes")
        settings_key = signature([values, data["llm_model"], [r["sha256"] for r in images],
                                  [r["path"] for r in images], render("character",template,**values,evidence={})])
        if state.get("settings_key") == settings_key:
            prior_versions = state["episodes"]
            if prior_versions == episode_versions:
                return state["plan"]
            if prior_versions.items() < episode_versions.items():
                previous_plan = state["plan"]
                values["catalog"] = {g:previous_plan[g] for g in GROUPS}
                source_text += "\n" + "\n".join(asset.get("evidence","") for asset in previous_plan["asset_catalog"].values())
                episodes = [ep for ep in episodes if str(ep["episode_number"]) not in prior_versions]
        paragraph_text = {p["paragraph_id"]:p["content"] for ep in episodes for p in ep["paragraphs"]}
        evidence = story_evidence(episodes)
        values["evidence"] = evidence
        source_text += "\n" + "\n".join(q for row in evidence["entities"]
                                         for quotes in row.get("evidence",{}).values() for q in quotes)
    key = signature([render("character",template,**values), data["llm_model"], [i["sha256"] for i in images]])
    cache = folder / ("asset_plan_" + key + ".json")
    if cache.exists():
        # Rebind source paths even if an identical upload has moved.
        raw = json.loads(cache.read_text())
        result = validate(raw)
        if story:
            save_record(state_path,dict(plan=result, episodes=episode_versions, settings_key=settings_key))
        return result
    def checked(raw):
        try:
            result = validate(raw)
        except (ValueError, KeyError, TypeError) as exc:
            save_record(folder/"last_plan_validation.json", dict(error=str(exc), answer=raw))
            raise
        save_record(cache, raw)
        return result
    try:
        result = validated_ask(agent,data,template,checked,category="character",**values)
    except ReadParagraphs as request:
        values["evidence"]["requested_excerpts"] = {pid:paragraph_text[pid] for pid in request.args[0]}
        result = validated_ask(agent,data,template,checked,category="character",**values)
    if story:
        save_record(state_path,dict(plan=result, episodes=episode_versions, settings_key=settings_key))
    return result


def planned_script(script, plan):
    if not plan:
        return script
    if any("paragraphs" in ep for ep in script["episodes"]):
        return dict(script, **{k:v for k,v in plan.items() if k not in ("paragraphs","scenes")})
    episodes = [dict(ep, scenes=[dict(s, **plan["scenes"][s["scene_id"]]) for s in ep["scenes"]])
                for ep in script["episodes"]]
    return dict(script, **{k:v for k,v in plan.items() if k!="scenes"}, episodes=episodes)
