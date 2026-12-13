"""Finalize the shared rendering style once, after the screenplay is ready."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from core.asset_plan import collect_images
from core.production import render, validated_ask
from core.production_media import review_json, safe_key, save_record, signature
from core.story_materials import clip_frames


def _style_text(result):
    style = result.get("visual_style") if isinstance(result, dict) else None
    if not isinstance(style, str) or not style.strip() or len(style) > 1200:
        raise ValueError("Return a short, nonempty visual_style string")
    return style.strip()


def resolve_project_visual_style(agent, data, script):
    saved = script.get("visual_style")
    if isinstance(saved, str) and saved.strip():
        return saved.strip()

    meta = agent._session_meta(data)
    uses = meta.get("material_uses", {})
    registered = {row["path"]: row for row in script.get("material_register", []) if row.get("path")}
    media = []
    for image in collect_images(agent, data, script):
        path = image["path"]
        material = registered.get(path, {})
        use = uses.get(Path(path).name, {})
        if use.get("role", material.get("role")) == "story":
            continue
        purposes = [owner["purpose"] for owner in image["owners"] if owner.get("purpose")]
        purpose = use.get("purpose") or material.get("purpose") or ", ".join(dict.fromkeys(purposes))
        media.append((path, image["sha256"], dict(kind="image", purpose=purpose or "Visual reference"), None))

    for clip in data.get("video_references") or []:
        path = clip["path"]
        material = registered.get(path, {})
        use = uses.get(Path(path).name, {})
        if use.get("role", material.get("role")) == "story":
            continue
        times = [round(clip["duration"] * fraction, 3) for fraction in (.1, .35, .6, .85)]
        purpose = use.get("purpose") or material.get("purpose") or clip.get("purpose") or "Visual reference"
        media.append((path, hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                      dict(kind="video", purpose=purpose, sample_times_seconds=times), clip))

    story = {key: script[key] for key in ("title", "logline", "genre", "mood") if script.get(key)}
    if not media:
        excerpt = "\n".join(ep.get("content", "") for ep in script.get("episodes", []))
        story["screenplay_excerpt"] = excerpt if len(excerpt) <= 4800 else excerpt[:2400] + "\n…\n" + excerpt[-2400:]
    values = dict(style=data.get("style") or "", brief=data.get("user_textbox_input") or data.get("idea") or "",
                  story=story, references=[row[2] for row in media], validation_feedback="")
    prompt = render("script", "project_visual_style", **values)
    model = data["vlm_model" if media else "llm_model"]
    key = signature([prompt, model, [row[1] for row in media]])
    folder = Path("code/result/production_steps") / safe_key(data["session_id"])
    cache = folder / f"project_visual_style_{key}.json"
    if cache.is_file():
        return _style_text(json.loads(cache.read_text()))

    if media:
        agent._check_cancel()
        with TemporaryDirectory() as tmp:
            frames = []
            for index, (path, _, entry, clip) in enumerate(media):
                if clip:
                    directory = Path(tmp) / str(index)
                    directory.mkdir()
                    frames.extend(clip_frames(clip, entry["sample_times_seconds"], directory))
                else:
                    frames.append(path)
            style = _style_text(review_json(prompt, frames, data))
        agent._check_cancel()
    else:
        style = validated_ask(agent, data, "project_visual_style", _style_text, category="script", **values)

    folder.mkdir(parents=True, exist_ok=True)
    save_record(cache, dict(visual_style=style))
    return style
