"""Compile shot timing, dialogue and ordered inputs into video model requests."""
import re
from pathlib import Path

from core.production import capabilities, render
from core.production_speech import clean_old_visual, fits_audio, narrative_text, render_speech, voice_load, voice_samples
from .ownership import shared_views
from .assets import project_style
from .references import slots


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


def _performance_lines(shot, actor_labels):
    lines = []
    for beat in shot.get("performance_beats", []):
        cue = f" ({beat['cue']})" if beat.get("cue") else ""
        actor = beat["actor"]
        look = beat.get("actor_look_id")
        if look and actor_labels is not None:
            if look not in actor_labels:
                raise ValueError(f"Missing reference for performing actor {actor}")
            actor += f" ({actor_labels[look]})"
        lines.append(
            f"{beat['phase'].capitalize()} of the shot{cue}: {actor} — {beat['action']} "
            f"Visible result: {beat['visible_result']}"
        )
    if shot.get("performance_hold"):
        lines.append(f"Deliberate hold: {shot['performance_hold']}")
    return lines


def _shot_text(shot, *, previous=False, wan_audio=False, performance=False, actor_labels=None):
    content = shot["content"].strip()
    if performance:
        lines = _performance_lines(shot, actor_labels)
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


def timeline(seg, edit=None, *, wan_audio=False, performance=False, actor_labels=None):
    # The editor stores its default timeline as plain text, including older formats below.
    if (wan_audio or performance) and edit and edit == timeline(seg):
        edit = None
    lines, previous_default, original_default, legacy_default = [], [], [], []
    elapsed = 0
    for shot in seg["shots"]:
        end = elapsed + shot["duration"]
        prefix = f"Shot {shot['shot_number']} [{elapsed:g}–{end:g}s] "
        lines.append(prefix + _shot_text(shot, wan_audio=wan_audio, performance=performance,
                                         actor_labels=actor_labels))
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
    actor_labels = {row["brief"]["look_id"]: f"{label}{i}" for i, row in enumerate(rows, 1)
                    if mode == "multiref2v" and "look_id" in row["brief"]}
    if mode == "multiref2v":
        bindings.extend(shared_views([row["brief"] for row in rows], label))
    shot_timeline = timeline(seg, edit, wan_audio=wan_audio, performance=mode == "multiref2v",
                             actor_labels=actor_labels)
    prompt=render("video",mode,bindings="\n".join(bindings),timeline=shot_timeline,
                  style=project_style(data),continuity=seg.get("continuity_note",""))
    cast_lines = []
    for shot in seg["shots"]:
        if "visible_cast" not in shot:
            continue
        names = []
        looks = seg.get("_shot_looks", {}).get(shot.get("unit_id"), {})
        for character in shot["visible_cast"]:
            actor = character["entity_id"]
            refs = [f"{label}{i}" for i, row in enumerate(rows, 1) if mode == "multiref2v"
                    and (row["brief"].get("look_id") == looks[actor] if actor in looks
                         else row["brief"].get("character_id") == actor)]
            names.append(character["name"] + (" (" + ", ".join(refs) + ")" if refs else ""))
        cast_lines.append(f"Shot {shot['shot_number']}: " + (", ".join(names) or "no named characters"))
    if cast_lines:
        prompt += "\n<references>\nVisible named characters by shot. Follow the shot direction for framing and reflections.\n" + "\n".join(cast_lines) + "\n</references>"
    if not edit and all(shot.get("speech") == [] for shot in seg["shots"]):
        prompt += "\n<instructions>\nNo dialogue or narration in this segment. Retain the ambient sound indicated by the shots.\n</instructions>"
    voices = data.get("voice_references") or {}
    samples = voice_samples(voices, (item for shot in seg["shots"] for item in shot.get("speech") or []))
    extra = {}
    endpoints = mode == "fflf2v"
    if samples:
        if not caps["model"].startswith("wan3.0"):
            raise ValueError("Voice references require Wan 3.0")
        for index, (path, names) in enumerate(samples.items(), 1):
            prompt += f"\n<references>\n{', '.join(names)}: match the voice timbre in Audio {index}. Speak only the scripted lines.\n</references>"
        if not fits_audio(voice_load(samples, {})):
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
