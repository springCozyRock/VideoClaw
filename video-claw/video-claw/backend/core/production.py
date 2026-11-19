"""Contracts shared by the six production stages."""
import json
from copy import deepcopy
from math import isclose, isfinite

from prompts.loader import load_prompt

MODES = ("fflf2v", "multiref2v", "keyframe2v", "grid2v")
MODELS = {
    "wan3.0-video": (2, 30, 10), "wan3.0-video-prime": (2, 30, 10),
    "doubao-seedance-2-5-260628": (4, 30, 30),
    "doubao-seedance-2-5-flash-261115": (4, 30, 10),
}


def render(category, template, **values):
    return load_prompt(category, template, "zh").format(**{
        key: value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        for key, value in values.items()
    })


def read_json(value):
    text = str(getattr(value, "content", value)).strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.split("\n", 1)[1][:-3]
    return json.loads(text)


def ask(agent, data, category, template, **values):
    from models.llm_client import LLM
    result = agent._cancellable_query(LLM(), render(category, template, **values),
                                      model=data["llm_model"], task_id=data["session_id"], safe_content=False)
    return read_json(result)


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
    return assets


def bind_scenes(text, episodes, assets, count):
    lines = text.splitlines()
    def omitted(a,b):
        return any(line.strip() and not line.lstrip().startswith("## ") for line in lines[a:b])
    previous = 0
    if len(episodes) != count:
        raise ValueError("分集数量错误")
    for number, episode in enumerate(episodes, 1):
        start, end = episode["start_line"], episode["end_line"]
        if episode["episode_number"] != number or not previous < start <= end <= len(lines) or omitted(previous,start-1):
            raise ValueError("分集原文范围有遗漏或重叠")
        episode["content"] = "\n".join(lines[start-1:end])
        last = start - 1
        for i, scene in enumerate(episode["scenes"], 1):
            a,b = scene["start_line"],scene["end_line"]
            if not last < a <= b <= end or omitted(last,a-1):
                raise ValueError("场次范围有遗漏或重叠")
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
                raise ValueError("场次引用了未知外观")
            if not any(assets[k]["group"] == "settings" and assets[k]["entity_id"] == scene["setting_id"] for k in scene["assets"]):
                raise ValueError("场次地点与资产不匹配")
            scene.update(scene_id=f"sc_{number:02d}_{i:02d}", content="\n".join(lines[a-1:b]))
            last=b
        if not episode["scenes"] or omitted(last,end):
            raise ValueError("缺少场次")
        previous=end
    if omitted(previous,len(lines)):
        raise ValueError("剧本尾部未覆盖")
    return episodes


def capabilities(data):
    model = data.get("video_model")
    if model not in MODELS:
        raise ValueError(f"逐段模式不支持所选模型 {model}")
    lo,hi,images = MODELS[model]
    return dict(model=model, min_seconds=lo, max_seconds=hi, max_images=images, modes=MODES)


def check_design(seg, units, assets, caps):
    shots = seg["shots"]
    ids = [u["unit_id"] for u in units]
    if [s["unit_id"] for s in shots] != ids:
        raise ValueError("镜头和剧本单元不匹配")
    for n, (s,u) in enumerate(zip(shots,units),1):
        if not s["duration"] > 0 or s["source_text"] != u["text"] or not s["content"].strip():
            raise ValueError("镜头时长或原文校验失败")
        s["shot_number"] = n
    if not isclose(sum(s["duration"] for s in shots), seg["total_duration"], abs_tol=.01):
        raise ValueError("镜头总时长不匹配")
    mode, plan = seg["generation_mode"], seg["visual_plan"]
    sources = plan["sources"]
    if mode not in MODES or any(r["look_id"] not in assets or not r["purpose"] for r in sources):
        raise ValueError("素材或模式无效")
    if mode == "fflf2v" and not all(plan.get(k) for k in ("first_frame","last_frame")):
        raise ValueError("缺少本段首帧或尾帧")
    if mode == "multiref2v" and not 1 <= len(sources) <= caps["max_images"]:
        raise ValueError("实体参考数量超出范围")
    if mode in ("keyframe2v","grid2v"):
        items = plan["keyframes" if mode == "keyframe2v" else "panels"]
        order = [ids.index(x["unit_id"]) for x in items]
        if not order or order != sorted(order):
            raise ValueError("视觉计划顺序错误")
        if mode == "keyframe2v" and (len(items)>caps["max_images"] or any(not x["moment"] or not x["visible_state"] for x in items)):
            raise ValueError("关键帧计划无效")
        if mode == "grid2v" and (not plan["reading_order"] or any(not x["visual_beat"] for x in items)):
            raise ValueError("宫格计划无效")


def batch_cache(data):
    from pathlib import Path
    from core.production_media import safe_key
    if data.get("_cache_production_steps"):
        folder = Path("code/result") / "production_steps" / safe_key(data["session_id"])
        folder.mkdir(parents=True, exist_ok=True)
        return folder
    return None


def validated_ask(agent, data, template, validate, *, category="storyboard", **values):
    import hashlib
    from pathlib import Path
    from core.production_media import save_record
    cache = None
    folder = batch_cache(data)
    if folder:
        fingerprint = [render(category, template, **values), data.get("llm_model")]
        key = hashlib.sha256(json.dumps(fingerprint, ensure_ascii=False).encode()).hexdigest()
        cache = folder / (key + ".json")
        cache.parent.mkdir(parents=True, exist_ok=True)
        if cache.exists():
            return validate(json.loads(cache.read_text()))
    answer = None
    for attempt in range(3):
        try:
            result = ask(agent,data,category,template,**values)
            answer = result
            result = validate(result)
            if cache:
                save_record(cache,result)
            return result
        except (KeyError, TypeError, IndexError, ValueError) as exc:
            if attempt == 2:
                raise
            field = "scene" if "scene" in values else "catalog"
            values[field] = dict(values[field], validation_error=str(exc), previous_answer=answer)


def design_episode(agent, data, episode, script, prior):
    caps = capabilities(data)
    segments, checks = [], {}
    visual_rule = render("storyboard","non_graphic") if data.get("non_graphic") else ""
    for scene in episode["scenes"]:
        if visual_rule:
            scene = dict(scene, visual_rule=visual_rule)
        _, units = agent._annotate_episode_script(scene["content"], script["characters"], script["settings"])
        if not units:
            raise ValueError(f"无法识别场次动作或台词 {scene['scene_id']}")
        by_id = {u["unit_id"]:u for u in units}
        assets = {k:script["asset_catalog"][k] for k in scene["assets"]}
        def validate_plan(plans):
            if [k for p in plans for k in p["unit_ids"]] != list(by_id):
                raise ValueError("切段须按顺序覆盖每个原文单元恰好一次")
            for p in plans:
                d = p["target_duration_s"]
                if type(d) is not int or not caps["min_seconds"] <= d <= caps["max_seconds"]:
                    raise ValueError("target_duration_s 必须为模型所支持的整数秒")
                if not p["unit_ids"] or any(by_id[k].get("is_entry") for k in p["unit_ids"][1:]):
                    raise ValueError("入场动作须位于片段开头")
            return plans
        plans = validated_ask(agent,data,"segment_plan",validate_plan,capabilities=caps,scene=scene,units=units)
        for p in plans:
            duration = p["target_duration_s"]
            group = [by_id[k] for k in p["unit_ids"]]
            n,ep = len(segments)+1,episode["episode_number"]
            def validate_segment(seg):
                if isinstance(seg, list) and len(seg) == 1:
                    seg = seg[0]
                if isinstance(seg, dict) and "shots" not in seg:
                    nested = [v for v in seg.values() if isinstance(v,dict) and "shots" in v and "visual_plan" in v]
                    if len(nested) == 1:
                        seg = nested[0]
                if not isinstance(seg, dict) or not isinstance(seg.get("shots"), list):
                    raise ValueError("输出必须为带有非空 shots 数组的分镜对象，包含全部 unit_id")
                for field in ("first_frame", "last_frame", "keyframes", "panels", "reading_order", "sources"):
                    if field in seg and field not in seg["visual_plan"]:
                        seg["visual_plan"][field] = seg.pop(field)
                for shot in seg["shots"]:
                    unit = by_id[shot["unit_id"]]
                    shot["source_text"] = unit["text"]
                    if visual_rule:
                        dialogue = agent._dialogue_parts(unit["text"]) if unit["is_dialogue"] else None
                        shot["spoken_line"] = (dialogue[0] + "：" + dialogue[2]) if dialogue else ""

                durations = [float(shot["duration"]) for shot in seg["shots"]]
                if not durations or any(not isfinite(d) or d <= 0 for d in durations):
                    raise ValueError("每个镜头必须有正数秒数")
                # Allocate the integer segment duration in proportion to the designed shot lengths.
                total = sum(durations)
                elapsed = 0.0
                last = 0
                for shot,weight in zip(seg["shots"],durations):
                    elapsed += weight
                    end = round(duration * 1000 * elapsed / total)
                    shot["duration"] = (end-last) / 1000
                    last = end
                seg.update(segment_id=f"seg_{ep:02d}_{n:02d}", episode_number=ep, segment_number=n,
                           total_duration=duration, scene_id=scene["scene_id"], model=caps["model"],
                           location=next(a["name"] for a in assets.values() if a["group"]=="settings"),
                           characters=list(dict.fromkeys(a["name"] for a in assets.values() if a["group"]=="characters")))
                check_design(seg,group,assets,caps)
                return seg
            seg = validated_ask(agent,data,"segment_design",validate_segment,duration=duration,scene=scene,
                                assets=assets,units=group,capabilities=caps,style=data.get("style",""))
            checks[seg["segment_id"]] = group,assets
            segments.append(seg)
    review = ask(agent,data,"storyboard","staging_continuity",context={"prior":prior,"script":episode["content"],"segments":segments,**({"visual_rule":visual_rule} if visual_rule else {})})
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
            target = candidate
            for part in path[:-1]:
                target = target[part]
            target[path[-1]]=patch["value"]
            check_design(candidate,*checks[seg["segment_id"]],caps)
            seg.update(candidate)
        except (KeyError,IndexError,TypeError,ValueError):
            issues.append(patch)
    return dict(episode_number=episode["episode_number"],episode_title=episode["act_title"],segments=segments,issues=issues)
