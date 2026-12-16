"""Resolve scene identities, reusable looks and image ownership before drawing."""
from copy import deepcopy
import hashlib
import json
import re
from pathlib import Path

from core.media.ownership import coordinate_props
from core.production import catalog, render, validated_ask
from core.production_media import safe_key, save_record, signature


class ReadParagraphs(Exception):
    """The designer requested source evidence before committing to a catalog."""


GROUPS = {"characters": "character_id", "settings": "setting_id", "props": "prop_id"}


def location_name_key(name):
    # An ambiguous label requests clarification from the planner; it never merges rooms by itself.
    words = re.sub(r"\b(early morning|late afternoon|late evening|daytime|daylight|daybreak|nighttime|"
                   r"morning|noon|midday|afternoon|evening|night|day|dawn|dusk)\b", " ", name.casefold())
    words = re.sub(r"清晨|早晨|上午|中午|午后|下午|傍晚|黄昏|夜晚|夜间|深夜|白天|日间", " ", words)
    return " ".join(re.findall(r"[^\W_]+", words))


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


def separate_drawing_briefs(agent, data, catalog, folder, scenes=None):
    from core.media.ownership import apply_reservations, ownership_candidates, reservation_request, proposed_exclusions
    from core.production_media import review_json
    if data.get("production_gate") or data.get("video_generation_mode") != "segment":
        return {}
    entries = ownership_candidates(catalog, scenes)
    request = reservation_request(entries)
    if not request:
        return {}
    def inspect(template, **values):
        prompt = render("character", template, **values)
        key = signature([prompt, data["vlm_model"]])
        path = folder / (template + "_" + key + ".json")
        answer = json.loads(path.read_text()) if path.exists() else review_json(prompt, [], data)
        if not isinstance(answer, dict) or not isinstance(answer.get("confirmed"), list):
            raise ValueError("Invalid prop ownership check")
        if not path.exists():
            save_record(path, answer)
        return answer

    first = inspect("reserved_items", entries=request)
    proposed = list(proposed_exclusions(entries, request, first))
    if not proposed:
        return {}
    return apply_reservations(catalog, entries, proposed, inspect("verify_reservations", items=proposed), first)


def plan_assets(agent, data, script, folder):
    images = collect_images(agent, data, script)
    # The benchmark importer supplies authoritative character-to-image assignments.
    official_refs = {
        key: asset["source_refs"] for key, asset in script.get("asset_catalog", {}).items()
        if script.get("entity_clues") and asset["group"] == "characters" and asset.get("source_refs")
    }
    official_paths = {ref["path"] for refs in official_refs.values() for ref in refs}
    inventory = [dict(image=i, name=Path(row["path"]).name, owners=row["owners"],
                      binding_fixed=row["path"] in official_paths)
                 for i,row in enumerate(images, 1)]
    story = any("paragraphs" in ep for ep in script["episodes"])
    scenes = [scene for ep in script["episodes"] for scene in ep.get("scenes", [])]
    seeds = {group:script.get(group, []) for group in GROUPS}
    user_input = data.get("user_textbox_input") or data.get("idea", "")
    register = {row.get("path"): row for row in script.get("material_register", []) if row.get("path")}
    observations = []
    attachments = []
    for i, image in enumerate(images, 1):
        material = register.get(image["path"], {})
        if material.get("purpose"):
            inventory[i-1]["purpose"] = material["purpose"]
        if image["path"] in official_paths:
            continue
        if "observation" in material and material["sha256"] == image["sha256"]:
            observations.append(dict(image=i, evidence=material["observation"]["visual"]))
        elif not image["owners"]:
            attachments.append(image["path"])
            inventory[i-1]["attachment"] = len(attachments)

    source_ids = {s["source_setting_id"] for s in scenes if s.get("source_setting_id")}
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
                    or "requested_excerpts" in values["source"]):
                raise ValueError("Use available paragraph IDs once; then return the catalog")
            raise ReadParagraphs(requested)
        plan = deepcopy(plan)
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
                    if "prop_links" in base[0]:
                        links = base[0]["prop_links"]
                        if "prop_links" in entity and entity["prop_links"] != links:
                            raise ValueError(f"Conflicting prop_links for the base look of {key}")
                        entity["prop_links"] = links
                    if base[0]["description"].strip() != entity["description"].strip():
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
        locations = {}
        if not story:
            bases = {a["entity_id"]:key for key,a in assets.items() if not a["base"]}
            states = {}
            for scene in plan["scenes"]:
                sid = scene["scene_id"]
                refs = scene["assets"]
                if sid in states or not isinstance(refs,list) or not refs:
                    raise ValueError(f"Duplicate scene or missing assets: {sid}")
                # Some planners spell a base look as entity_base. Never
                # override a real key or infer a variant from a partial match.
                if not all(isinstance(k, str) for k in refs):
                    raise ValueError(f"Use string asset IDs in {sid}")
                refs = [k if k in assets else bases.get(k, bases.get(k.removesuffix("_base"), k)) for k in refs]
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
            location_names = {}
            for place in plan["settings"]:
                # In a screenplay with no external location IDs the validated
                # scene bindings are authoritative. Ignore invented aliases.
                if not source_ids:
                    place.pop("source_ids", None)
                members = place.get("source_ids", [])
                if not isinstance(members, list) or (members and place["setting_id"] not in members):
                    raise ValueError("Choose the canonical setting_id from its source_ids")
                if members:
                    name_key = location_name_key(place["name"])
                    if name_key in location_names:
                        raise ValueError(f"Settings {location_names[name_key]} and {place['setting_id']} have the same "
                                         "place name apart from time or punctuation. Merge their source_ids and "
                                         "assign both sets of scenes to one location. If the source establishes "
                                         "distinct spaces, name the actual room, building or household for each.")
                    location_names[name_key] = place["setting_id"]
                for member in members:
                    if member in locations:
                        raise ValueError(f"Duplicate source location: {member}")
                    locations[member] = place["setting_id"]
            if set(locations) != source_ids:
                raise ValueError(f"Cover each source location exactly once: {sorted(source_ids)}")
            missing_cast = []
            for scene in scenes:
                original = scene.get("source_setting_id")
                if original and states[scene["scene_id"]]["setting_id"] != locations[original]:
                    raise ValueError(f"Use setting {locations[original]} for scene {scene['scene_id']}")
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
            scene_bindings["scenes"] = states
        coordinate_props(assets, scene_bindings.get("scenes", {}).values())
        bound = set()
        image_numbers = {image["path"]: i for i,image in enumerate(images, 1)}
        for key, refs in official_refs.items():
            if key not in assets or assets[key]["group"] != "characters":
                raise ValueError(f"Keep the original character look {key} for its assigned source image")
            assets[key]["source_refs"] = list(refs)
            bound.update((image_numbers[ref["path"]], assets[key]["entity_id"]) for ref in refs)
        for binding in plan["bindings"]:
            number, key, use = binding["image"], binding["look_id"], binding["purpose"]
            if type(number) is not int or not 1 <= number <= len(images):
                raise ValueError("Invalid reference image number")
            image = images[number-1]
            if image["path"] in official_paths:
                continue
            if key not in assets or not use.strip():
                raise ValueError("Invalid reference image binding")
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
            if any((i, locations.get(o["entity_id"], o["entity_id"])) not in bound for o in image["owners"]):
                raise ValueError("Retain the user-specified entity for each assigned image")
        return dict(visual_style=style, asset_catalog=assets, **scene_bindings,
                    **{g:plan[g] for g in GROUPS},
                    **({"episode_versions":episode_versions} if story else {}))

    saved_plan = agent._session_artifact(data, "character_design").get("asset_plan", {})
    style = script.get("visual_style") or saved_plan.get("visual_style") or data.get("style") or ""
    model = data["vlm_model"] if attachments else data["llm_model"]
    values = dict(catalog=seeds, mode="paragraphs" if story else "scenes", brief=user_input,
                  style=style.strip(), images=inventory, observations=observations, validation_feedback="")
    if story:
        settings_key = signature([render("character", "asset_plan", source={}, **values), model,
                                  [(r["path"], r["sha256"]) for r in images]])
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
        values["source"] = evidence
        source_text += "\n" + "\n".join(q for row in evidence["entities"]
                                         for quotes in row.get("evidence",{}).values() for q in quotes)
    else:
        values["source"] = dict(required_scene_ids=[s["scene_id"] for s in scenes], items=planning_scenes)
        if len(source_ids) > 1:
            similar = {}
            for place in seeds["settings"]:
                if place["setting_id"] in source_ids:
                    similar.setdefault(location_name_key(place["name"]), []).append(place["setting_id"])
            values["source"]["location_ids_to_compare"] = [ids for ids in similar.values() if len(ids) > 1]
    key = signature([render("character","asset_plan",**values), model, [i["sha256"] for i in images]])
    cache = folder / ("asset_plan_" + key + ".json")
    def finish(result):
        briefs = separate_drawing_briefs(agent, data, result["asset_catalog"], folder, result.get("scenes"))
        if briefs:
            result["drawing_briefs"] = briefs
        if story:
            save_record(state_path, dict(plan=result, episodes=episode_versions, settings_key=settings_key))
        return result

    if cache.exists():
        # Rebind source paths even if an identical upload has moved.
        raw = json.loads(cache.read_text())
        return finish(validate(raw))
    def checked(raw):
        try:
            result = validate(raw)
        except (ValueError, KeyError, TypeError) as exc:
            save_record(folder/"last_plan_validation.json", dict(error=str(exc), answer=raw))
            raise
        save_record(cache, raw)
        return result
    try:
        result = validated_ask(agent,data,"asset_plan",checked,category="character",image_paths=attachments,**values)
    except ReadParagraphs as request:
        values["source"]["requested_excerpts"] = {pid:paragraph_text[pid] for pid in request.args[0]}
        result = validated_ask(agent,data,"asset_plan",checked,category="character",image_paths=attachments,**values)
    return finish(result)


def planned_script(script, plan):
    if not plan:
        return script
    if script.get("visual_style"):
        plan = dict(plan, visual_style=script["visual_style"])
    if "scenes" not in plan or any("paragraphs" in ep for ep in script["episodes"]):
        return dict(script, **{k:v for k,v in plan.items() if k not in ("paragraphs","scenes")})
    episodes = [dict(ep, scenes=[dict(s, **plan["scenes"][s["scene_id"]]) for s in ep["scenes"]])
                for ep in script["episodes"]]
    return dict(script, **{k:v for k,v in plan.items() if k!="scenes"}, episodes=episodes)
