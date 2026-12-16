"""Source-grounded dialogue shared by episode planning and video requests."""
import json
import re
from math import ceil


def narrative_text(source):
    if source.startswith("[MSVBench shot "):
        try:
            text = json.loads(source.partition("] ")[2])["script"]["description"]
        except (KeyError, ValueError, TypeError):
            return ""
        if isinstance(text,str):
            return re.split(r"\b(?:Setting|Camera):", text, maxsplit=1)[0].strip()
        return ""
    return source


# Match attributed quotations, leaving quoted signs and other visual text alone.
_QUOTES = r"""(?:“([^”]+)”|「([^」]+)」|"([^"]+)"|(?<!\w)'(.+?)'(?!\w)|‘(.+?)’(?!\w))"""
_CUE = r"(?:\b(?:says?|said|asks?|asked|whispers?|whispered|replies|replied|shouts?|shouted|cries|thinks?|recites?|sings?)\b|说道|说着|说出|说|问道|问|喊出|喊道|喊|吟诵|念道|答道|旁白|画外音|心想)"
_PREFIX = re.compile(_CUE + r"[\s,:：，]*$", re.I)
_SUFFIX = re.compile(r"^[\s,，]*" + _CUE, re.I)
_QUOTED = re.compile(_QUOTES)
_ATTRIBUTED = re.compile(_CUE + r"[\s,，:：]*" + _QUOTES, re.I)


def quote_options(text):
    return [next(g for g in match.groups() if g is not None) for match in _QUOTED.finditer(text)]


def resolve_utterance(row, source):
    options = quote_options(source)
    index = row.get("quote_index")
    if isinstance(index, str) and index.strip().isdigit():
        index = int(index.strip())
    if type(index) is int and 1 <= index <= len(options):
        return options[index - 1]
    words = row.get("text", "").strip()
    if words and words in source:
        return words
    # Providers sometimes normalise punctuation. Restore the original verbatim.
    def tokens(text):
        return re.findall(r"\w+", text.casefold())
    if words:
        matches = [q for q in options if tokens(q) == tokens(words)]
        if matches:
            return matches[0]
    raise ValueError(f"{row['unit_id']} could not match {row!r}. Use the source quote_index from {options}, or copy a contiguous unquoted utterance verbatim.")


def attributed_words(text):
    for m in _QUOTED.finditer(text):
        if _PREFIX.search(text[:m.start()]) or _SUFFIX.match(text[m.end():]):
            yield next(g for g in m.groups() if g is not None)


def spoken_text(line):
    parts = re.split(r"[:：]", line, maxsplit=1)
    return parts[-1].lstrip() if len(parts) == 2 else line


def speech_item(speaker, text, *, kind=None, direction=""):
    """Recover explicitly labelled voice types on legacy or formatted script lines."""
    label = (speaker + " " + direction).lower()
    if kind is None:
        if re.search(r"心声|心想|内心|thought|inner voice", label):
            kind = "thought"
        elif re.search(r"旁白|画外音|独白|voice[ -]?over|narrat", label):
            kind = "narration"
        else:
            kind = "dialogue"
    if kind not in {"dialogue", "thought", "narration"}:
        raise ValueError("kind must be dialogue, thought or narration")
    return dict(kind=kind, speaker=speaker.strip(), text=text, direction=direction)


def render_speech(item, *, speaking_verb=False):
    kind, speaker, words = item["kind"], item["speaker"], item["text"]
    if kind == "thought":
        label = "Inner voice (off-screen)" if speaker in {"心声", "Inner voice"} else f"{speaker} (inner voice, off-screen)"
    elif kind == "narration":
        label = "Narrator (off-screen)" if speaker in {"画外音", "旁白", "独白", "Narrator"} else f"{speaker} (voice-over)"
    else:
        label = speaker
    direction = item.get("direction")
    if direction and direction.casefold() not in {"旁白", "画外音", "心声", "独白", "voice-over", "narration", "thought"}:
        label += f" ({direction})"
    if speaking_verb and kind == "dialogue":
        label += " says"
    return f'{label}: “{words}”'



def _remove_speech(content, spoken):
    content = _ATTRIBUTED.sub("", content)
    for line in spoken.splitlines():
        words = spoken_text(line).strip('“”')
        if not words:
            continue
        if re.search(r"[:：]", line):
            content = content.replace(line, "")
        # A complete standalone utterance can also have been pasted without a
        # speaker label. Preserve quoted text integrated into the visual prose.
        standalone = r"(^|(?<=[。！？!?\n])|(?<=\. ))[ \t]*"
        utterance = r"""[“「"'‘]?""" + re.escape(words) + r"""[”」"'’]?"""
        content = re.sub(standalone + utterance + r"(?=\s*$|\s*[。！？!?\n])", "", content, flags=re.M)
    return content


def visual_contains_speech(content, spoken):
    return spoken is not None and _remove_speech(content, spoken) != content


def clean_old_visual(content, spoken):
    if not spoken:
        return content
    return _remove_speech(content, spoken).strip(" \n，：,:")


def voice_samples(voices, lines):
    """Return one entry per WAV file in reference order, including shared voices."""
    spoken = {line["speaker"].strip().casefold() for line in lines}
    samples = {}
    for name, path in voices.items():
        if name.casefold() in spoken:
            samples.setdefault(path, []).append(name)
    return samples


def voice_load(samples, lengths):
    import wave

    for path in samples:
        if path not in lengths:
            with wave.open(str(path), "rb") as stream:
                lengths[path] = stream.getnframes() / stream.getframerate()
    return {(path, lengths[path]) for path in samples}


def fits_audio(samples):
    return len(samples) <= 5 and sum(length for _, length in samples) <= 15


def speech_seconds(words):
    """Voiced time and phrase breaks, excluding the shot's entry and release."""
    cjk = r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]"
    characters = len(re.findall(cjk, words))
    tokens = re.findall(r"[^\W_]+(?:['’][^\W_]+)*", re.sub(cjk, " ", words))
    if not (tokens or characters):
        return 0.0
    # Count internal breaks once, including repeated punctuation such as "..".
    phrasing = words.strip().rstrip(".,!?;:，。！？；：、…—–’”'\"」』）) ")
    breaks = re.findall(r"[,.!?;:，。！？；：、…—–]+", phrasing)
    pause = sum(0.4 if re.search(r"[.!?。！？…]", mark) else 0.2 for mark in breaks)
    return len(tokens) / 2.0 + characters / 4 + pause


def speech_floor_ms(items):
    """Reserve one lead-in and release per voiced shot and time for each handoff."""
    elapsed = 0.0
    previous = None
    for item in items:
        seconds = speech_seconds(item["text"])
        if not seconds:
            continue
        if re.search(r"\bslow(?:ly)?\b|缓慢|慢速", item.get("direction") or "", re.I):
            seconds *= 1.2
        if previous is not None:
            elapsed += 0.35 if previous != item["speaker"] else 0.2
        previous = item["speaker"]
        elapsed += seconds
    # Plan in integer milliseconds so planning and shot allocation agree at boundaries.
    return ceil(round(1000 * (elapsed + 1.6), 6)) if elapsed else 0


def split_long_turns(agent, units, raw_lines, max_seconds):
    """Split only explicit dialogue that cannot fit a request, never a published shot."""
    output = []
    limit = 1000 * max_seconds
    for unit in units:
        raw = raw_lines[unit["line_number"] - 1].lstrip()
        line = unit["text"]
        turn = agent._dialogue_parts(line) if unit["is_dialogue"] and not raw.lower().startswith("<action>") else None
        if not turn:
            output.append(unit)
            continue
        speaker, delivery, words = turn

        def fits(text):
            return speech_floor_ms([speech_item(speaker, text, direction=delivery)]) <= limit

        if fits(words):
            output.append(unit)
            continue
        # The source line and paragraph stay on every piece. Repeating the
        # speaker label does not add any spoken words.
        remaining = words
        parts = []
        while not fits(remaining):
            cuts = [m.end() for m in re.finditer(r"[。！？!?；;]+[”’」']*\s*|\.(?=\s|$)\s*", remaining)]
            cut = next((i for i in reversed(cuts) if fits(remaining[:i])), None)
            if not cut:
                break
            parts.append(remaining[:cut])
            remaining = remaining[cut:]
        if not parts or not fits(remaining):
            output.append(unit)
            continue
        prefix = line[:line.rfind(words)]
        for part in [*parts, remaining]:
            output.append(dict(unit, text=prefix + part.strip(), source_unit_id=unit["unit_id"]))
    if len(output) != len(units):
        for i, unit in enumerate(output, 1):
            unit.setdefault("source_unit_id", unit["unit_id"])
            unit["unit_id"] = f"U{i:03d}"
    return output


def requested_speech(brief):
    """Extract explicit lines in a structured brief, without inferring speech from prose."""
    if not isinstance(brief, str) or "{" not in brief:
        return []
    try:
        spec = json.loads(brief[brief.index("{"):])
    except ValueError:
        return []
    if not isinstance(spec, dict):
        return []
    details = spec.get("modality_details") or spec
    text = details.get("text") if isinstance(details, dict) else None
    script = (text if isinstance(text, dict) else spec).get("script")
    if not isinstance(script, list):
        return []
    return [{kind: row[kind].strip()} for row in script if isinstance(row, dict)
            for kind in ("narration", "dialogue")
            if isinstance(row.get(kind), str) and row[kind].strip()]
