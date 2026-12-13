"""Render S1 evidence as readable passages and shots with reversible citations."""
import json
import re


def plain_text(value):
    if isinstance(value, dict):
        return "\n".join(f"{k}: {plain_text(v)}" for k, v in value.items())
    if isinstance(value, list):
        return "\n".join(plain_text(v) for v in value)
    return "" if value is None else str(value)


def source_text(value):
    if not isinstance(value, str):
        return plain_text(value)
    match = re.fullmatch(r"(?:<action>)?\[MSVBench shot (\d+)\] (\{.*\})(?:</action>)?", value, re.S)
    if not match:
        return value
    try:
        fields = json.loads(match[2])
    except ValueError:
        return value
    script = fields.get("script")
    if not isinstance(script, dict):
        return value
    lines = [f"Original shot {int(match[1])}", plain_text(script.get("description"))]
    for key, val in script.items():
        if key not in ("id", "description"):
            lines.append(f"{key.capitalize()}: {plain_text(val)}")
    for key, val in fields.items():
        if key != "script":
            lines.append(f"{key.capitalize()}: {plain_text(val)}")
    return "\n".join(lines)


def shot_text(shot):
    if not isinstance(shot, dict):
        return "", plain_text(shot)
    duration = shot.get("duration")
    if isinstance(duration, (int, float)):
        duration = f"{duration:g}"
    timing = f" [{duration} seconds]" if duration is not None else ""
    content = shot.get("content", "")
    framing = shot.get("shot_type", "")
    lines = []
    if framing and framing.casefold() not in content.casefold():
        lines.append(f"{framing}.")
    lines.append(content)
    speech = shot.get("speech") or []
    spoken = shot.get("spoken_line") or ""
    if not speech and not spoken:
        lines.append("No recorded spoken line.")
    transcript = []
    for voice in speech:
        if not isinstance(voice, dict):
            lines.append(plain_text(voice))
            continue
        speaker, words = voice.get("speaker", ""), voice.get("text", "")
        transcript.append(f"{speaker}: {words}" if speaker else words)
        cues = ", ".join(filter(None, (voice.get("kind"), voice.get("direction"))))
        label = " ".join(filter(None, (speaker, f"({cues})" if cues else "")))
        lines.append(f'{label or "Speech"}: "{words}"')
    if spoken and spoken.replace("：", ":").strip() != "\n".join(transcript).replace("：", ":").strip():
        lines.append(f"Spoken line: {spoken}")
    for key, val in shot.items():
        if key not in ("unit_id", "duration", "shot_type", "content", "speech", "spoken_line"):
            lines.append(f"{key}: {plain_text(val)}")
    return timing, "\n".join(line for line in lines if line)


def storyboard_evidence(rows):
    sources, shots, citations = [], [], {}
    for row in rows:
        text = row.get("text")
        if row["role"] != "storyboard":
            label = f"Passage {len(sources) + 1}"
            sources.append(f"{label}\n{source_text(text)}")
            citations[label] = (row, None)
            continue
        for shot in text if isinstance(text, list) else [text]:
            label = f"Shot {len(shots) + 1}"
            timing, description = shot_text(shot)
            shots.append(f"{label}{timing} {description}".rstrip())
            citations[label] = (row, shot.get("unit_id") if isinstance(shot, dict) else None)
    sections = ["Original script", *sources, "Storyboard", *shots]
    return "\n\n".join(sections), citations


def resolve_citations(results, citations):
    for result in results:
        for finding in result.get("findings", []):
            if "source_id" in finding:
                source = citations.get(finding["source_id"])
                if source is None or source[0]["role"] not in ("source", "storyboard"):
                    raise ValueError("Use the displayed shot or script passage label for source_id.")
                if not any(ref.get("id") == finding["source_id"] for ref in finding["evidence"]):
                    raise ValueError("Include the named source in evidence.")
                finding["source_id"] = source[0]["id"]
            for citation in finding["evidence"]:
                label = citation["id"]
                if label not in citations:
                    raise ValueError("Copy the displayed evidence label exactly.")
                row, unit = citations[label]
                citation["id"] = row["id"]
                citation.pop("unit_id", None)
                if unit is not None:
                    citation["unit_id"] = unit
                # Embedded source JSON may escape a quotation mark inside a line.
                quote = citation.get("quote")
                raw = row.get("text")
                if isinstance(quote, str) and isinstance(raw, str) and quote not in raw:
                    escaped = json.dumps(quote, ensure_ascii=False)[1:-1]
                    if escaped in raw:
                        citation["quote"] = escaped


from collections import Counter


IMAGE_ROLES = {"grid": "storyboard grid", "first_frame": "first frame",
               "last_frame": "last frame", "output_frame": "sampled video frame",
               "material_source": "bound reference", "reference_image": "bound reference",
               "selected_asset": "bound reference", "asset_source": "bound reference"}
TEXT_LABELS = {"image_prompt": "Image prompt", "submitted_prompt": "Video prompt",
               "source": "Script passage", "neighbor_script": "Neighboring passage"}


def image_notes(row, group):
    if group in ("I1", "I2"):
        return []
    scope = row.get("reference_scope") or {}
    brief = row.get("brief") or {}
    notes = []
    if "kind" in scope:
        notes.append("Reference role: " + scope["kind"].replace("_", " "))
    for field in ("purpose", "attributes", "constraints"):
        if scope.get(field):
            notes.append(plain_text(scope[field]))
    if isinstance(brief, str):
        notes.append(brief)
    elif isinstance(brief, dict):
        for field in ("purpose", "moment", "visible_state", "description", "layout"):
            if brief.get(field):
                notes.append(plain_text(brief[field]))
        for n, panel in enumerate(brief.get("panels", []), 1):
            if isinstance(panel, dict):
                words = [plain_text(panel[k]) for k in ("moment","content","visible_state","description") if panel.get(k)]
                if words:
                    notes.append(f"Panel {n}: " + " ".join(words))
    return list(dict.fromkeys(filter(None, notes)))


def media_evidence(group, rows, render_window):
    blocks, paths, citations = [], [], {}
    counts = Counter()
    segments = list(dict.fromkeys(r["segment"] for r in rows if r.get("segment")))
    scenes = list(dict.fromkeys(r["scene"] for r in rows if r.get("scene")))
    shared_windows = {}
    shot_numbers = {}
    n = 0
    for board in rows:
        if board["role"] == "storyboard" and isinstance(board.get("text"), list):
            for shot in board["text"]:
                n += 1
                if isinstance(shot, dict) and shot.get("unit_id") is not None:
                    shot_numbers[board.get("segment"), shot["unit_id"]] = n

    def label(title, row, unit=None):
        counts[title] += 1
        name = f"{title} {counts[title]}"
        citations[name] = (row, unit)
        return name

    for row in rows:
        role = row["role"]
        context = []
        if len(segments) > 1 and row.get("segment"):
            context.append(f"segment {segments.index(row['segment']) + 1}")
        if len(scenes) > 1 and row.get("scene"):
            context.append(f"scene {scenes.index(row['scene']) + 1}")
        if row.get("neighbor"):
            context.append(row["neighbor"] + " dialogue context")
        suffix = " (" + ", ".join(context) + ")" if context else ""
        if "window" in row:
            w = row["window"]
            path = render_window(w)
            if path not in shared_windows:
                paths.append(path)
                shared_windows[path] = len(paths)
            attachment = shared_windows[path]
            name = label("Clip", row)
            mode = {"av":"video with audio", "video":"video only", "audio":"audio only"}[w["mode"]]
            lines = [f"{name}{suffix} - attachment {attachment}, {mode}.",
                     f"Review {row['local_start']}-{row['local_end']} s in this attachment "
                     f"(episode {row['seconds']}-{row['end_seconds']} s)."]
            if group in ("V2", "V3") and "segment_offset" in row:
                lines.append(f"The interval begins {row['segment_offset']} s into its generated segment.")
            if "covers_unit" in row:
                lines.append("The interval covers the full scripted shot." if row["covers_unit"]
                             else "The interval covers part of the scripted sequence.")
            if row.get("covers_segment"):
                lines.append("The interval covers the full generated segment.")
            if row.get("boundary"):
                lines.append("Verify the possible cut in the footage.")
        elif "image" in row:
            paths.append(row["image"])
            name = label("Image", row)
            lines = [f"{name}{suffix} - attachment {len(paths)}, {IMAGE_ROLES.get(role, role.replace('_',' '))}."]
            brief = row.get("brief")
            if isinstance(brief, dict):
                number = shot_numbers.get((row.get("segment"), brief.get("unit_id")))
                if number:
                    lines.append(f"Storyboard: Shot {number}.")
            if group == "V2" and row.get("request_image_number"):
                lines.append(f"Image {row['request_image_number']} in the original video request.")
            if role == "output_frame" and "seconds" in row:
                lines.append(f"Episode time: {row['seconds']} s.")
            if group == "I3":
                lines.append("Generated target." if counts["Image"] == 1 else "Reference used to generate the target.")
            lines.extend(image_notes(row, group))
        elif role == "storyboard":
            shots = row.get("text")
            for shot in shots if isinstance(shots, list) else [shots]:
                unit = shot.get("unit_id") if isinstance(shot, dict) else None
                name = label("Shot", row, unit)
                timing, description = shot_text(shot)
                block = f"{name}{timing}{suffix} {description}".rstrip()
                for estimate in row.get("units", []):
                    if unit is not None and estimate["unit"] == unit:
                        block += f"\nEstimated episode interval: {estimate['start']:g}-{estimate['end']:g} s."
                blocks.append(block)
            continue
        else:
            name = label(TEXT_LABELS.get(role, "Note"), row)
            text = row.get("text")
            words = source_text(text) if role in ("source", "neighbor_script") else plain_text(text)
            lines = [name + suffix, words]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks), paths, citations
