"""Contracts shared by the six production stages."""
import json
from copy import deepcopy
from math import ceil, isclose, isfinite

from prompts.loader import load_prompt
from core.media.ownership import bind_shared_details
from core.segment_planning import action_floor_ms, has_duration_evidence, pack_segments
from core.storyboard_contract import bind_shots, unique_fields
from core.director import advance_scene, bind_performers, check_exit_state, direction_context, route
from core.production_speech import split_long_turns, speech_item, attributed_words, narrative_text, quote_options, resolve_utterance, speech_floor_ms, visual_contains_speech

MODES = ("fflf2v", "multiref2v", "keyframe2v", "grid2v")
MODELS = {
    "wan3.0-video": (2, 30, 10), "wan3.0-video-prime": (2, 30, 10),
    "doubao-seedance-2-5-260628": (4, 30, 30),
    "doubao-seedance-2-5-flash-261115": (4, 30, 10),
}


def render(category, template, **values):
    return load_prompt(category, template).format(**{
        key: value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        for key, value in values.items()
    })


def read_json(value, *, unique=False):
    text = str(getattr(value, "content", value)).strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.split("\n", 1)[1][:-3]
    return json.loads(text, object_pairs_hook=unique_fields if unique else None)


def ask(agent, data, category, template, **values):
    from models.llm_client import LLM
    result = agent._cancellable_query(LLM(), render(category, template, **values),
                                      model=data["llm_model"], task_id=data["session_id"], safe_content=False)
    return read_json(result, unique=template == 'segment_design')


def catalog(meta):
    assets = {}
    for group, field in (("characters","character_id"), ("settings","setting_id"), ("props","prop_id")):
        for index, entity in enumerate(meta.get(group, []), 1):
            entity_id = entity[field] = entity.get(field) or f"{field[:-3]}_{index:03d}"
            for n, look in enumerate([entity, *entity.get("looks", [])]):
                key = f"{entity_id}_{n:02d}"
                if n:
                    look["look_id"] = key
                else:
                    entity["base_look_id"] = key
                assets[key] = dict(id=key, entity_id=entity_id, group=group, name=entity["name"],
                                   look=look["name"], description=look["description"],
                                   species=entity.get("species",""), evidence=look.get("evidence",""),
                                   base=entity["base_look_id"] if n else None)
                if "prop_links" in look or "prop_links" in entity:
                    assets[key]["prop_links"] = deepcopy(look.get("prop_links", entity.get("prop_links", [])))
    return assets


def bind_scenes(text, episodes, assets, count):
    lines = text.splitlines()
    def omitted(a,b):
        return any(line.strip() and not line.lstrip().startswith("## ") for line in lines[a:b])
    previous = 0
    if len(episodes) != count:
        raise ValueError("Incorrect episode count")
    for number, episode in enumerate(episodes, 1):
        start, end = episode["start_line"], episode["end_line"]
        if episode["episode_number"] != number or not previous < start <= end <= len(lines) or omitted(previous,start-1):
            raise ValueError("Episode source ranges contain a gap or overlap")
        episode["content"] = "\n".join(lines[start-1:end])
        last = start - 1
        for i, scene in enumerate(episode["scenes"], 1):
            a,b = scene["start_line"],scene["end_line"]
            if not last < a <= b <= end or omitted(last,a-1):
                raise ValueError("Scene ranges contain a gap or overlap")
            if assets is not None:
                refs = scene.get("assets", [])
                by_entity = {a["entity_id"]:k for k,a in assets.items() if not a["base"]}
                refs = [k if k in assets else by_entity.get(k,k) for k in refs]
                location = scene.get("setting_id")
                if location in assets and assets[location]["group"] == "settings":
                    location = assets[location]["entity_id"]
                if location not in by_entity:
                    places = {assets[k]["entity_id"] for k in refs if k in assets and assets[k]["group"] == "settings"}
                    if len(places) == 1:
                        location = places.pop()
                if location in by_entity and not any(assets[k]["entity_id"] == location for k in refs if k in assets):
                    refs.append(by_entity[location])
                scene.update(assets=list(dict.fromkeys(refs)),setting_id=location)
                if not scene.get("assets") or any(k not in assets for k in scene["assets"]):
                    raise ValueError("Scene refers to an unknown look")
                if not any(assets[k]["group"] == "settings" and assets[k]["entity_id"] == scene["setting_id"] for k in scene["assets"]):
                    raise ValueError("Scene location does not match the asset")
            elif not str(scene.get("location") or "").strip():
                raise ValueError("Copy location from the original scene heading")
            scene.update(scene_id=f"sc_{number:02d}_{i:02d}", content="\n".join(lines[a-1:b]))
            last=b
        if not episode["scenes"] or omitted(last,end):
            raise ValueError("Missing scenes")
        previous=end
    if omitted(previous,len(lines)):
        raise ValueError("The end of the screenplay is not covered")
    return episodes


def capabilities(data):
    model = data.get("video_model")
    if model not in MODELS:
        raise ValueError(f"逐段模式不支持所选模型 {model}")
    lo,hi,images = MODELS[model]
    clips = data.get("video_references") or []
    if clips:
        if not model.startswith("wan3.0"):
            raise ValueError("Video references require Wan 3.0")
        hi = min(hi, 30 - ceil(sum(clip["duration"] for clip in clips)))
    return dict(model=model, min_seconds=lo, max_seconds=hi, max_images=images, modes=MODES)

def check_performance(shot):
    """Validate structured acting directions while accepting older storyboards."""
    uid = shot["unit_id"]
    hold = shot.get("performance_hold", "")
    if "performance_hold" in shot and (not isinstance(hold, str) or not hold.strip()):
        raise ValueError(f"{uid}: performance_hold must give a reason for the deliberate stillness")
    directions = [hold]
    if "performance_beats" in shot:
        beats = shot["performance_beats"]
        if not isinstance(beats, list) or not 1 <= len(beats) <= 3:
            raise ValueError(f"{uid}: supply one to three performance_beats or omit this field")
        phases = ("opening", "middle", "closing")
        required = {"phase", "actor", "action", "visible_result"}
        allowed = required | {"cue", "actor_look_id"}
        order = []
        for beat in beats:
            if not isinstance(beat, dict) or not required <= beat.keys() <= allowed or any(
                not isinstance(value, str) or not value.strip() for value in beat.values()
            ):
                raise ValueError(f"{uid}: each performance beat needs phase, actor, action, visible_result and an optional cue")
            if beat["phase"] not in phases:
                raise ValueError(f"{uid}: performance beat phase must be opening, middle or closing")
            order.append(phases.index(beat["phase"]))
            directions.extend(value for key, value in beat.items() if key != "phase")
        if order != sorted(order):
            raise ValueError(f"{uid}: performance beats must follow shot order")
    if any(visual_contains_speech(text, shot.get("spoken_line")) for text in directions):
        raise ValueError(f"{uid}: performance directions must preserve the separately supplied original speech")


def check_design(seg, units, assets, caps):
    shots = seg["shots"]
    ids = [u["unit_id"] for u in units]
    if [s["unit_id"] for s in shots] != ids:
        raise ValueError(f"Return these unit_ids once in order: {ids}. Received {[s['unit_id'] for s in shots]}. Cuts within a segment are allowed.")
    for n, (s,u) in enumerate(zip(shots,units),1):
        if not s["duration"] > 0 or s["source_text"] != u["text"] or not s["content"].strip():
            raise ValueError("Invalid shot duration or source text")
        if visual_contains_speech(s["content"], s.get("spoken_line")):
            raise ValueError(f"{u['unit_id']}: content contains dialogue or its translation. Describe visible action only; the program appends original audio.")
        s["shot_number"] = n
    if not isclose(sum(s["duration"] for s in shots), seg["total_duration"], abs_tol=.01):
        raise ValueError("Shot durations do not sum to the segment target")
    mode, plan = seg["generation_mode"], seg["visual_plan"]
    sources = plan["sources"]
    if mode not in MODES or any(r["look_id"] not in assets or not r["purpose"] for r in sources):
        raise ValueError("Invalid visual sources or generation mode")
    if mode == "fflf2v" and not all(plan.get(k) for k in ("first_frame","last_frame")):
        raise ValueError("Supply both first_frame and last_frame")
    if mode == "multiref2v":
        if not 1 <= len(sources) <= caps["max_images"]:
            raise ValueError("Reference count outside model limits")
        for shot in shots:
            check_performance(shot)
    if mode in ("keyframe2v","grid2v"):
        items = plan["keyframes" if mode == "keyframe2v" else "panels"]
        order = [ids.index(x["unit_id"]) for x in items]
        if not order or order != sorted(order):
            raise ValueError("Visual plan items are out of source order")
        if mode == "keyframe2v" and (len(items)>caps["max_images"] or any(not x["moment"] or not x["visible_state"] for x in items)):
            raise ValueError("Invalid keyframe plan")
        if mode == "grid2v" and (not plan["reading_order"] or any(not x["visual_beat"] for x in items)):
            raise ValueError("Invalid grid plan")
    speech = "\n".join(s.get("spoken_line","") for s in shots)
    descriptions = [seg.get("continuity_note",""), *(r["purpose"] for r in sources)]
    if mode == "fflf2v":
        descriptions.extend([plan["first_frame"], plan["last_frame"]])
    elif mode == "grid2v":
        descriptions.extend(item["visual_beat"] for item in plan["panels"])
        descriptions.append(plan["reading_order"])
    elif mode == "keyframe2v":
        for frame in plan["keyframes"]:
            descriptions.extend([frame["moment"], frame["visible_state"]])
    if any(visual_contains_speech(text or "", speech) for text in descriptions):
        raise ValueError("Describe only visible states in visual references and continuity notes. Original speech is supplied separately.")


def batch_cache(data):
    from pathlib import Path
    from core.production_media import safe_key
    if data.get("_cache_production_steps"):
        folder = Path("code/result") / "production_steps" / safe_key(data["session_id"])
        if data.get("_interactive_storyboard"):
            folder = folder / "storyboard"
        folder.mkdir(parents=True, exist_ok=True)
        return folder
    return None


def validated_ask(agent, data, template, validate, *, category="storyboard", image_paths=(), trace=None, **values):
    import hashlib
    from core.production_media import save_record
    cache = None
    if trace is not None:
        trace.update(attempts=0, cache_hit=False)
    folder = batch_cache(data)
    if folder and not image_paths:
        fingerprint = [render(category, template, **values), data.get("llm_model")]
        key = hashlib.sha256(json.dumps(fingerprint, ensure_ascii=False).encode()).hexdigest()
        cache = folder / (key + ".json")
        cache.parent.mkdir(parents=True, exist_ok=True)
        if cache.exists():
            try:
                validated = validate(json.loads(cache.read_text(), object_pairs_hook=unique_fields))
            except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError):
                # Only replace the bad entry once we have another validated response.
                if trace is not None:
                    trace["invalid_cache"] = True
            else:
                if trace is not None:
                    trace["cache_hit"] = True
                return validated
    limit = 2 if data.get("production_gate") else 3
    for attempt in range(limit):
        answer = None
        if trace is not None:
            trace["attempts"] = attempt + 1
        try:
            if image_paths:
                from core.production_media import review_json
                agent._check_cancel()
                result = review_json(render(category, template, **values), image_paths, data)
                agent._check_cancel()
            else:
                result = ask(agent,data,category,template,**values)
            # Validators attach script data and project timing. Replay the raw answer only.
            answer = deepcopy(result)
            result = validate(result)
            if cache:
                save_record(cache,answer)
            return result
        except (KeyError, TypeError, IndexError, ValueError, AttributeError, OverflowError) as exc:
            if answer is None and isinstance(exc, (AttributeError, OverflowError)):
                raise  # A client failure is not a correctable direction.
            if data.get("production_gate"):
                from core.production_gate import note
                note(data,"structured_validation",template,dict(attempt=attempt+1,
                     error=str(exc),raw_answer=answer,scene=values.get("scene",{}).get("scene_id")
                     if isinstance(values.get("scene"),dict) else None))
            if attempt + 1 == limit:
                raise
            if "validation_feedback" in values:
                feedback = dict(validation_error=str(exc), previous_answer=answer)
                values["validation_feedback"] = "<feedback>\n" + json.dumps(feedback, ensure_ascii=False) + "\n</feedback>\n"
                continue
            field = "scene" if "scene" in values else "catalog"
            values[field] = dict(values[field], validation_error=str(exc), previous_answer=answer)


class EpisodeTimingConflict(RuntimeError):
    """An explicit episode duration conflicts with the original script."""


def screenplay_scenes(agent, data, episode, catalog):
    lines = []
    owners = []
    for paragraph in episode["paragraphs"]:
        for raw in paragraph["content"].splitlines():
            line = raw.strip()
            if line:
                lines.append(line)
                owners.append(paragraph)
    if not lines:
        raise ValueError("剧集缺少正文")

    settings = {asset["entity_id"]:asset["name"] for asset in catalog.values() if asset["group"] == "settings"}
    def check(cuts):
        if not isinstance(cuts, list) or not cuts:
            raise ValueError("Supply at least one scene")
        start = 0
        for cut in cuts:
            end = cut["end"]
            if type(end) is not int or not start < end <= len(lines):
                raise ValueError("Use increasing printed line numbers")
            keys = cut["assets"]
            if (not isinstance(keys, list) or not keys or any(not isinstance(k,str) or k not in catalog for k in keys)
                    or len(set(keys)) != len(keys)):
                raise ValueError("Choose distinct look IDs from the catalog")
            if cut["setting_id"] not in {catalog[k]["entity_id"] for k in keys if catalog[k]["group"] == "settings"}:
                raise ValueError("Include a look for the principal filming location")
            start = end
        if start != len(lines):
            raise ValueError(f"Finish at line {len(lines)}")
        return cuts

    looks = {k:{field:asset[field] for field in ("entity_id","group","name","look","description")}
             for k,asset in catalog.items()}
    cuts = validated_ask(agent, data, "story_scenes", check,
                         lines="\n".join(f"{n} {line}" for n,line in enumerate(lines, 1)),
                         catalog=looks, brief=data.get("user_textbox_input") or data.get("idea", ""),
                         validation_feedback="")
    scenes = []
    start = 0
    for index, cut in enumerate(cuts, 1):
        end = cut["end"]
        body = []
        for line in lines[start:end]:
            if not line.lower().startswith("<action>") and not agent._dialogue_parts(line):
                line = "<action>" + line + "</action>"
            body.append(line)
        paragraphs = owners[start:end]
        scenes.append(dict(scene_id=f"sc_{episode['episode_number']:02d}_{index:02d}",
                           start_line=start+1, end_line=end, content="\n".join(body),
                           setting_id=cut["setting_id"], location=settings[cut["setting_id"]],
                           paragraph_ids=list(dict.fromkeys(p["paragraph_id"] for p in paragraphs)),
                           line_paragraph_ids=[p["paragraph_id"] for p in paragraphs],
                           assets=sorted(cut["assets"], key=lambda k: catalog[k]["entity_id"] != cut["setting_id"])))
        start = end
    return scenes


def bind_msv_shot_cast(scene, units, characters):
    """Read named characters from the original shot, including an explicitly empty cast."""
    names = {c["character_id"]: c["name"] for c in characters}
    if len(units) != len(scene["shot_ids"]):
        raise ValueError(f"MSVBench shot count differs in {scene['scene_id']}")
    for shot_id, unit in zip(scene["shot_ids"], units):
        marker, _, payload = unit["text"].partition("] ")
        if marker != "[MSVBench shot " + shot_id.removeprefix("shot_"):
            raise ValueError(f"Expected the published shot {shot_id} in {scene['scene_id']}")
        script = json.loads(payload)["script"]
        if "characters" not in script:
            continue
        ids = list(dict.fromkeys("char_" + str(cid) for cid in script["characters"]))
        unit["visible_cast"] = [dict(entity_id=cid, name=names[cid]) for cid in ids]
        unit["characters"] = [names[cid] for cid in ids]
        unit.pop("scene_characters", None)


def bind_character_sources(seg, assets):
    shots = seg["shots"]
    if not any("visible_cast" in s for s in shots):
        return
    plan = seg["visual_plan"]
    for source in plan["sources"]:
        asset = assets[source["look_id"]]
        source.pop("character_id", None)
        if asset["group"] == "characters":
            source["character_id"] = asset["entity_id"]
    mode = seg["generation_mode"]
    if mode == "fflf2v":
        shots = [shots[0], shots[-1]]
    elif mode in ("grid2v", "keyframe2v"):
        entries = plan["panels" if mode == "grid2v" else "keyframes"]
        depicted = {entry["unit_id"] for entry in entries}
        shots = [s for s in shots if s["unit_id"] in depicted]
    required = {c["entity_id"] for s in shots for c in s.get("visible_cast", [])}
    missing = required - {r.get("character_id") for r in plan["sources"]}
    if missing:
        raise ValueError(f"Include a reference look for these characters in visual_plan.sources: {sorted(missing)}")


def plan_episode(agent, data, episode, script, caps):
    source_scenes = {}
    planner_scenes = []
    expected = []
    for scene in episode["scenes"]:
        sid = scene["scene_id"]
        _, units = agent._annotate_episode_script(scene["content"], script["characters"], script["settings"])
        if scene.get("source_setting_id") and "shot_ids" in scene and data.get("msv_shot_cast", True):
            bind_msv_shot_cast(scene, units, script["characters"])
        if "line_paragraph_ids" in scene:
            if len(units) != len(scene["line_paragraph_ids"]):
                raise ValueError(f"分镜解析未覆盖剧本全部行：{sid}")
            for unit in units:
                unit["paragraph_id"] = scene["line_paragraph_ids"][unit["line_number"]-1]
        raw_lines = scene["content"].splitlines()
        if "shot_ids" not in scene:
            units = split_long_turns(agent, units, raw_lines, caps["max_seconds"])
        if not units or sid in source_scenes:
            raise ValueError(f"场次为空或编号重复 {sid}")
        by_id = {u["unit_id"]:u for u in units}
        source_scenes[sid] = scene, by_id
        items = []
        for u in units:
            # An explicitly tagged action can contain a colon in prose.
            raw = raw_lines[u["line_number"]-1].lstrip()
            dialogue = agent._dialogue_parts(u["text"]) if u["is_dialogue"] and not raw.lower().startswith("<action>") else None
            u["spoken_line"] = u["text"] if dialogue else ""
            u["speech"] = [speech_item(dialogue[0], dialogue[2], direction=dialogue[1])] if dialogue else []
            items.append(dict(unit_id=u["unit_id"], text=narrative_text(u["text"]),
                              speech_floor_s=speech_floor_ms(u["speech"]) / 1000,
                              quote_options=[dict(quote_index=i, text=q) for i,q in enumerate(
                                  quote_options(narrative_text(u["text"])), start=1)], spoken_line=u["spoken_line"], speech=u["speech"], is_entry=u["is_entry"]))
            if "visible_cast" in u:
                items[-1]["visible_cast"] = u["visible_cast"]
            expected.append((sid,u["unit_id"]))
        planner_scenes.append(dict(scene_id=sid, location=scene.get("location",scene.get("setting_id","")),
                                   time=scene.get("time",""), units=items))

    target = episode.get("target_duration_s")
    if target is None:
        target = data.get("episode_target_duration_s")
    brief = data.get("idea") or data.get("user_textbox_input") or ""
    def check_bounds(seconds):
        if seconds is None:
            return
        if type(seconds) is not int or seconds <= 0:
            raise ValueError("Episode target must be a positive integer in seconds")
        lo = len(source_scenes) * caps["min_seconds"]
        hi = len(expected) * caps["max_seconds"]
        if not lo <= seconds <= hi:
            raise EpisodeTimingConflict(f"本集要求 {seconds} 秒，按原文单元、场界及所选模型只能排在 {lo}–{hi} 秒内")
    check_bounds(target)
    if target is not None:
        spoken_ms = sum(speech_floor_ms(source_scenes[s][1][u]["speech"]) for s, u in expected)
        if spoken_ms > target * 1000:
            raise EpisodeTimingConflict(f"本集要求 {target} 秒，仅已标注原声就至少需要 {spoken_ms/1000:.2f} 秒。")

    def validate(answer):
        seconds = answer["episode_target_duration_s"]
        if target is not None and seconds != target:
            raise ValueError(f"The specified target is {target} seconds")
        if target is None and seconds is not None:
            evidence = answer.get("duration_evidence")
            if not isinstance(evidence,str) or evidence not in brief or not has_duration_evidence(evidence):
                raise ValueError("Quote the explicit duration instruction for this episode, or use null if none was specified")
        check_bounds(seconds)
        if answer.get("timing_conflict"):
            if seconds is None:
                raise ValueError("No total was specified; allocate seconds at a natural pace")
            raise EpisodeTimingConflict(f"本集 {seconds} 秒与剧本冲突：{answer['timing_conflict']}")
        plans = answer["segments"]
        actual = [(p["scene_id"], uid) for p in plans for uid in p["unit_ids"]]
        if actual != expected:
            raise ValueError(f"Cover each unit once in original scene order. Expected {expected}, received {actual}")
        audio = {}
        for p in plans:
            d = p["target_duration_s"]
            if seconds is None and type(d) in (float, int) and isfinite(d) and d > 0:
                d = p["target_duration_s"] = max(caps["min_seconds"], min(caps["max_seconds"], ceil(d)))
            if not p["unit_ids"] or type(d) is not int or not caps["min_seconds"] <= d <= caps["max_seconds"]:
                raise ValueError("Every segment needs source units and an integer duration within model limits")
            for row in p.get("embedded_speech", []):
                uid, speaker = row["unit_id"], row.get("speaker")
                if row.get("kind") == "narration" and (speaker is None or isinstance(speaker, str) and not speaker.strip()):
                    speaker = "Narrator"
                if uid not in p["unit_ids"]:
                    raise ValueError(f"{p['scene_id']}: speech assigned to {uid!r} must belong to its segment. "
                                     f"Use these local unit IDs: {p['unit_ids']}. Match each quote to its source unit.")
                if not isinstance(speaker, str) or not speaker.strip():
                    raise ValueError(f"{p['scene_id']}/{uid}: identify the speaker for this utterance: {row!r}")
                unit = source_scenes[p["scene_id"]][1][uid]
                if unit["spoken_line"]:
                    # Explicitly attributed source lines already own all audio for this unit.
                    continue
                source = narrative_text(unit["text"])
                words = resolve_utterance(row,source)
                audio.setdefault((p["scene_id"],uid),[]).append(speech_item(speaker, words, kind=row.get("kind")))
        total = sum(p["target_duration_s"] for p in plans)
        if seconds is not None and total != seconds:
            raise ValueError(f"Segment durations sum to {total} seconds; redistribute to reach {seconds}")
        for sid,uid in expected:
            unit = source_scenes[sid][1][uid]
            if unit["spoken_line"]:
                continue
            source = narrative_text(unit["text"])
            pairs = audio.get((sid,uid),[])
            cursor = 0
            for item in pairs:
                words = item["text"]
                pos = source.find(words,cursor)
                if pos < 0:
                    raise ValueError(f"Duplicate or out-of-order speech in {sid}/{uid}")
                cursor = pos + len(words)
            captured = "\0".join(item["text"] for item in pairs)
            cursor = 0
            for words in attributed_words(source):
                pos = captured.find(words,cursor)
                if pos < 0:
                    raise ValueError(f"Missing original speech in {sid}/{uid}: {words}")
                cursor = pos + len(words)
        floors, speech = {}, {}
        for sid, uid in expected:
            unit = source_scenes[sid][1][uid]
            lines = unit["speech"] or audio.get((sid, uid), [])
            speech[sid, uid] = lines
            ms = speech_floor_ms(lines)
            if ms > 1000 * caps["max_seconds"]:
                raise EpisodeTimingConflict(
                    f"{sid}/{uid} 原声至少需要 {ms / 1000:.2f} 秒，单段上限 {caps['max_seconds']} 秒。"
                    f"请在自然句界拆分该剧本单元：{' '.join(item['text'] for item in lines)}")
            floors[sid, uid] = ms or action_floor_ms(seconds)
        estimate = sum(floors.values()) / 1000
        if seconds is not None and estimate > seconds:
            busiest = max(floors, key=floors.get)
            raise EpisodeTimingConflict(
                f"本集要求 {seconds} 秒，原声及无声镜头至少需要 {estimate:.2f} 秒。"
                f"最长单元 {busiest} 需要 {floors[busiest] / 1000:.2f} 秒。")

        plans = pack_segments(plans, source_scenes, floors, caps, seconds, speech,
                              data.get("voice_references"), brief)
        return plans, seconds, audio

    plans, seconds, audio = validated_ask(agent,data,"segment_plan",validate,capabilities=caps,
        scene=dict(episode_number=episode["episode_number"], episode_count=len(script.get("episode_plan") or script.get("episodes") or [episode]),
                   target_duration_s=target, user_brief=brief,
                   duration_policy=("Use natural timing. Return null for episode_target_duration_s."
                                    if target is None and not has_duration_evidence(brief)
                                    else "Use the explicit episode duration only.")), scenes=planner_scenes)
    for (sid,uid),pairs in audio.items():
        unit = source_scenes[sid][1][uid]
        unit["speech"] = pairs
        unit["spoken_line"] = "\n".join(item["speaker"]+": "+item["text"] for item in pairs)
    return source_scenes, plans, seconds


def design_episode(agent, data, episode, script, prior):
    caps = capabilities(data)
    segments, checks, planning = [], {}, {}
    # Checkpoint only the storyboard stage. Other interactive LLM calls keep their policy.
    if "_cache_production_steps" not in data and data.get("session_id"):
        data = dict(data, _cache_production_steps=True, _interactive_storyboard=True)
    paragraphs = episode.get("paragraphs")
    if paragraphs:
        episode = dict(episode, scenes=screenplay_scenes(agent, data, episode, script["asset_catalog"]))
    source_scenes, plans, target = plan_episode(agent,data,episode,script,caps)
    visual_rule = render("storyboard","non_graphic") if data.get("non_graphic") else ""
    from core.harness_hooks import adapter_for, adaptive_enabled
    memory = adapter_for(data)
    cues = memory is not None and adaptive_enabled(data)
    if cues:
        from longvideoharness.diagnostics.repair.cues import forecast, text_ticket, apply_text
        art = dict(agent._session_artifacts(data),script_generation=script)
    tickets = []
    scene_state = {}
    for p in plans:
        boundary = p.get("break_before")
        if boundary or (segments and segments[-1]["scene_id"] != p["scene_id"]):
            scene_state.clear()
        scene, by_id = source_scenes[p["scene_id"]]
        group = [dict(by_id[k], speech_floor_s=speech_floor_ms(by_id[k]["speech"]) / 1000)
                 for k in p["unit_ids"]]
        scene_info = {k:v for k,v in scene.items() if k not in ("content","line_paragraph_ids")}
        keys = scene["assets"]
        if paragraphs:
            scene_info["paragraph_ids"] = list(dict.fromkeys(u["paragraph_id"] for u in group))
        if visual_rule:
            scene_info["visual_rule"] = visual_rule
        assets = {key: {field: value for field, value in script["asset_catalog"][key].items()
                        if field not in ("source_refs", "reference_file", "reference_sha256")}
                  for key in keys}
        if all("visible_cast" in u for u in group):
            ids = {c["entity_id"] for u in group for c in u["visible_cast"]}
            assets = {k: a for k, a in assets.items() if a["group"] != "characters" or a["entity_id"] in ids}
            scene_info.update(cast_ids=sorted(ids), assets=list(assets))
        duration = p["target_duration_s"]
        if boundary:
            scene_info["break_before"] = boundary
        scene_info["shot_slots"] = {uid: {} for uid in p["unit_ids"]}
        scene_info["direction"] = direction_context(segments, plans, by_id, assets, caps["model"], scene_state)
        n,ep = len(segments)+1,episode["episode_number"]
        def validate_segment(seg):
            seg = bind_shots(seg, p["unit_ids"])
            for shot in seg["shots"]:
                unit = by_id[shot["unit_id"]]
                if paragraphs:
                    shot["paragraph_id"] = unit["paragraph_id"]
                shot.pop("visible_cast", None)
                if "visible_cast" in unit:
                    shot["visible_cast"] = unit["visible_cast"]
                shot["source_text"] = unit["text"]
                shot["spoken_line"] = unit["spoken_line"]
                shot["speech"] = unit["speech"]
                shot["speech_separated"] = True

            durations = [float(shot["duration"]) for shot in seg["shots"]]
            if not durations or any(not isfinite(d) or d <= 0 for d in durations):
                raise ValueError("Each shot needs a positive duration")
            # Project the proposed pacing onto the feasible speech and segment budgets.
            budget_ms = duration * 1000
            total = sum(durations)
            proposed = [weight * budget_ms / total for weight in durations]
            minimum = [speech_floor_ms(shot["speech"]) or action_floor_ms(target)
                       for shot in seg["shots"]]
            spare = budget_ms - sum(minimum)
            if spare < 0:
                raise ValueError(f"{scene['scene_id']}/{p['unit_ids']}: {budget_ms} ms budget, {sum(minimum)} ms required by the source speech")
            weights = [max(0, ms - lower) for ms,lower in zip(proposed,minimum)]
            total_weight = sum(weights)
            elapsed = 0.0
            previous = 0
            for shot,lower,weight in zip(seg["shots"],minimum,weights):
                elapsed += weight
                end = round(spare * elapsed / total_weight) if total_weight else 0
                shot["duration"] = (lower + end - previous) / 1000
                previous = end
            seg.update(segment_id=f"seg_{ep:02d}_{n:02d}", episode_number=ep, segment_number=n,
                       total_duration=duration, scene_id=scene["scene_id"], model=caps["model"],
                       location=next(a["name"] for a in assets.values() if a["group"]=="settings"),
                       characters=list(dict.fromkeys(a["name"] for a in assets.values() if a["group"]=="characters")))
            seg["beat_starts"] = p["beat_starts"]
            if boundary:
                seg["break_before"] = boundary
                if boundary["kind"] == "time_jump":
                    seg["time_jump"] = True
            check_exit_state(seg, assets)
            route(seg, group, data)
            check_design(seg,group,assets,caps)
            bind_character_sources(seg, assets)
            bind_shared_details(seg["visual_plan"]["sources"], assets)
            bind_performers(seg, script["asset_catalog"])
            return seg
        trace = {}
        seg = validated_ask(agent,data,"segment_design",validate_segment,trace=trace,duration=duration,scene=scene_info,
                            assets=assets,units=group,capabilities=caps,style=script.get("visual_style") or data.get("style",""))
        advance_scene(scene_state, seg, script["asset_catalog"])
        planning[seg["segment_id"]] = trace
        checks[seg["segment_id"]] = group,assets
        segments.append(seg)
        if cues:
            tickets.append(text_ticket(memory,seg,art))
    if cues:
        forecast(memory,segments,art,data)
        segments = [apply_text(memory,seg,t)[0] for seg,t in zip(segments,tickets)]
        verified = {s["segment_id"]:deepcopy(s) for s in segments}
    context = {"prior":prior,"script":episode["content"],"segments":segments,**({"visual_rule":visual_rule} if visual_rule else {})}
    if memory:
        script_seq = memory.store.record("script","script",script)
        selected = memory.assets(agent._session_artifacts(data).get("character_design",{}))
        evidence, parents = memory.context(segments, selected, script_seq=script_seq)
        context["memory_context"] = evidence
        review_key = str(episode["episode_number"])
        request_seq = memory.store.record("review_request",review_key,
            dict(prompt=render("storyboard","staging_continuity",context=context,validation_feedback=""), memory_context=evidence,
                 model=data["llm_model"]), inputs=parents)
    from integrations.longvideoharness import submission
    if submission.mode(data) == "on":
        from longvideoharness.repair.planning.upstream import check_storyboard
        repair_store = submission.runtime(data).store
        check_storyboard(repair_store, segments, False, phase="before_continuity")
    if data.get("production_gate"):
        from core.production_gate import storyboard
        context["detected_problems"] = storyboard(data,segments)
    def validate_review(review):
        if (not isinstance(review, dict) or not isinstance(review.get("issues"), list)
                or not isinstance(review.get("patches"), list)):
            raise ValueError("Return an object with issues and patches arrays.")
        for patch in review["patches"]:
            if (not isinstance(patch, dict) or not isinstance(patch.get("path"), list)
                    or not patch["path"] or "segment_id" not in patch or "value" not in patch):
                raise ValueError("Each patch needs a segment_id, a nonempty path array and a value.")
        return review

    review = validated_ask(agent, data, "staging_continuity", validate_review,
                           context=context, validation_feedback="")
    if memory:
        decision = memory.store.record("review_response",review_key,review,inputs=[request_seq])
    issues = list(review["issues"])
    for patch in review["patches"]:
        path = patch["path"]
        seg = next((s for s in segments if s["segment_id"]==patch["segment_id"]),None)
        allowed = (path in (["continuity_note"],["visual_plan","first_frame"],["visual_plan","last_frame"])
                   or len(path)==3 and path[0]=="shots" and type(path[1]) is int and path[1]>=0 and path[2]=="content"
                   or len(path)==4 and path[0]=="visual_plan" and type(path[2]) is int and path[2]>=0
                   and (path[1],path[3]) in (("panels","visual_beat"),("keyframes","visible_state")))
        if not seg or not allowed or not isinstance(patch["value"],str):
            issues.append(patch)
            continue
        candidate = deepcopy(seg)
        try:
            parent = candidate
            for part in path[:-1]:
                parent = parent[part]
            parent[path[-1]]=patch["value"]
            check_design(candidate,*checks[seg["segment_id"]],caps)
            seg.update(candidate)
        except (KeyError,IndexError,TypeError,ValueError):
            issues.append(patch)
    if cues:
        segments = [apply_text(memory,s,text_ticket(memory,s,art))[0] if s != verified[s["segment_id"]]
                    else s for s in segments]
    if submission.mode(data) == "on":
        check_storyboard(repair_store, segments, True, phase="after_continuity")
    if memory:
        boards=[memory.segment(seg, selected, "reviewed", script_seq=script_seq, decision=decision)[0] for seg in segments]
        if cues:
            from longvideoharness.diagnostics.detection.storyboard_inputs import queue
            queue(memory,boards,selected)
    if data.get("production_gate"):
        from core.production_gate import note
        note(data,"storyboard_selection",str(episode["episode_number"]),dict(review=review,remaining=issues))
        if review["patches"]:
            storyboard(data,segments)
    return dict(episode_number=episode["episode_number"],episode_title=episode["act_title"],segments=segments,issues=issues,planning=planning,
                **({"scenes":[{k:v for k,v in scene.items() if k not in ("content","line_paragraph_ids")}
                              for scene in episode["scenes"]]} if paragraphs else {}),
                target_duration_s=target, planned_duration_s=sum(seg["total_duration"] for seg in segments))
