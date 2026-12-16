"""Pack adjacent performance beats into video requests before designing shots."""
import re
from math import ceil

from core.production_speech import fits_audio, narrative_text, voice_load, voice_samples


def _boundary(plan, unit):
    """A change of framing or speaker is not a mandatory generation boundary."""
    reason = plan.get("break_before")
    if not reason:
        return None
    kinds = ("time_jump", "new_interaction", "incompatible_setup")
    if not isinstance(reason, dict) or reason.get("kind") not in kinds:
        raise ValueError(f"Use break_before only for {kinds}, or omit it.")
    quote = reason.get("source_quote")
    if not isinstance(quote, str) or not quote.strip() or quote.strip() not in narrative_text(unit["text"]):
        raise ValueError(f"Quote the opening unit {unit['unit_id']} verbatim for break_before.")
    return dict(kind=reason["kind"], source_quote=quote.strip())


# Preserve explicit timing even when a proposed beat omits timing_evidence.
_TIMED = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:s(?:ec(?:ond)?s?)?\b|秒)|[一二三四五六七八九十两半]+秒|"
    r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty)\s+seconds?\b)",
    re.I,
)


def has_duration_evidence(quote):
    """Require a time expression, rather than accepting a bare project number."""
    return bool(_TIMED.search(quote) or re.search(
        r"(?:\d|[一二三四五六七八九十两半])\s*[- ]?\s*(?:秒|分钟|小時|小时|seconds?\b|minutes?\b|min\b|hours?\b)"
        r"|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|half|a)[ -]+(?:minute|second|hour)s?\b"
        r"|\b\d{1,2}:\d{2}(?::\d{2})?\b|duration_(?:s|sec|seconds)\b[\x22'\s:=]+\d", quote, re.I))


def action_floor_ms(target):
    # Reserve visible time for each independently directed silent shot.
    return 1000 if target is None else 500


def _natural_seconds(plan, units, floors, speech, brief):
    """Do not pad already buffered lines again in an untimed exchange."""
    sid = plan["scene_id"]
    ids = plan["unit_ids"]
    requested = plan["target_duration_s"]
    evidence = plan.get("timing_evidence")
    if evidence:
        if not isinstance(evidence, str) or not evidence.strip() or (
            evidence not in brief and not any(evidence in narrative_text(units[uid]["text"]) for uid in ids)
        ):
            raise ValueError("Quote the explicit timing or independent action from the group or brief.")
        return requested
    if _TIMED.search(brief) or any(_TIMED.search(narrative_text(units[uid]["text"])) for uid in ids):
        return requested
    if not any(speech[sid, uid] for uid in ids):
        return requested
    # speech_floor_ms already includes entry, pauses and release. Keep the script
    # annotator's action allowance for visuals without overlapping speech.
    ms = sum(floors[sid, uid] if speech[sid, uid] else 1000 * units[uid]["duration"] for uid in ids)
    return min(requested, ceil(ms / 1000))


def _parts(plans, scenes, floors, caps, voices, target, speech, brief):
    """Preserve a proposed beat unless its inputs cannot fit one request."""
    limit = caps["max_seconds"]
    for plan in plans:
        sid = plan["scene_id"]
        units = scenes[sid][1]
        ids = plan["unit_ids"]
        boundary = _boundary(plan, units[ids[0]])
        groups = []
        current, load, cast, samples = [], 0, set(), set()
        for uid in ids:
            unit = units[uid]
            ms = floors[sid, uid]
            people = {c["entity_id"] for c in unit.get("visible_cast", [])}
            audio = voices.get((sid, uid), set())
            if len(people) > caps["max_images"] or not fits_audio(audio):
                raise ValueError(f"{sid}/{uid}: one unit exceeds the available references")
            if current and (load + ms > limit * 1000 or len(cast | people) > caps["max_images"]
                            or not fits_audio(samples | audio)):
                groups.append((current, load, cast, samples))
                current, load, cast, samples = [], 0, set(), set()
            current.append(uid)
            load += ms
            cast.update(people)
            samples.update(audio)
        groups.append((current, load, cast, samples))
        minimum = [max(caps["min_seconds"], ceil(ms / 1000)) for _, ms, _, _ in groups]
        requested = plan["target_duration_s"]
        if target is None:
            requested = _natural_seconds(plan, units, floors, speech, brief)
        spare = max(0, requested - sum(minimum))
        pos = 0
        for index, (group, ms, people, audio) in enumerate(groups):
            start = round(spare * pos / len(ids))
            pos += len(group)
            extra = round(spare * pos / len(ids)) - start
            yield dict(scene_id=sid, unit_ids=group, floor_ms=ms, cast=people, voices=audio,
                       seconds=minimum[index] + extra, boundary=boundary if index == 0 else None)


def _cut_cost(left, right, speech):
    """Prefer a cut after a response over a cut between speakers, all else equal."""
    sid = right["scene_id"]
    if left["scene_id"] != sid or right["boundary"]:
        return 0
    before = speech.get((sid, left["unit_ids"][-1]))
    after = speech.get((sid, right["unit_ids"][0]))
    if not before or not after or before[-1]["kind"] != "dialogue":
        return 0
    reply = after[0]
    if reply["kind"] == "thought":
        return 0.5
    if reply["kind"] == "dialogue" and before[-1]["speaker"] != reply["speaker"]:
        return 0.5
    return 0


def _fit_tight_budget(parts, scenes, floors, caps, target, speech, voices):
    """Rounding each beat up can exceed a feasible total. Recut within scenes only."""
    units = [(part["scene_id"], uid, i == 0, part["boundary"] if not i else None)
             for part in parts for i, uid in enumerate(part["unit_ids"])]
    # At each endpoint keep the least disruptive partition for each used time.
    states = [{} for _ in range(len(units) + 1)]
    states[0][0] = (0, None)
    remaining = sum(floors.values())
    for i, (sid, first, starts, boundary) in enumerate(units):
        remaining -= floors[sid, first]
        if not states[i]:
            continue
        cast, samples = set(), set()
        ms, tail = 0, remaining + floors[sid, first]
        for j in range(i, len(units)):
            scene, uid, _, reset = units[j]
            if scene != sid or (j != i and reset):
                break
            ms += floors[sid, uid]
            tail -= floors[sid, uid]
            seconds = max(caps["min_seconds"], ceil(ms / 1000))
            cast.update(c["entity_id"] for c in scenes[sid][1][uid].get("visible_cast", []))
            samples.update(voices.get((sid, uid), ()))
            if seconds > caps["max_seconds"] or len(cast) > caps["max_images"] or not fits_audio(samples):
                break
            cost = 1 + (0 if starts else 2) + ((j + 1 - i) / 4) ** 3
            if i and not boundary and units[i-1][0] == sid:
                cost += _cut_cost(dict(scene_id=sid, unit_ids=[units[i-1][1]]),
                                  dict(scene_id=sid, unit_ids=[first], boundary=None), speech)
            for elapsed, (prior, _) in states[i].items():
                end = elapsed + seconds
                if end + ceil(tail / 1000) > target:
                    continue
                if prior + cost < states[j+1].get(end, (float("inf"),))[0]:
                    states[j+1][end] = prior + cost, (i, elapsed)
    if not states[-1]:
        raise ValueError(f"Regroup to meet {target}s while preserving scene and speech limits.")
    end = min(states[-1], key=lambda t: states[-1][t][0])
    left, j, result = target - end, len(units), []
    while j:
        i, elapsed = states[j][end][1]
        sid, _, _, boundary = units[i]
        group = units[i:j]
        plan = dict(scene_id=sid, unit_ids=[u[1] for u in group], target_duration_s=end - elapsed,
                    beat_starts=[u[1] for n, u in enumerate(group) if not n or u[2]])
        if boundary:
            plan["break_before"] = boundary
        result.append(plan)
        j, end = i, elapsed
    while left:
        options = [p for p in result if p["target_duration_s"] < caps["max_seconds"]]
        if not options:
            raise ValueError(f"Insufficient capacity for {target}s")
        plan = min(options, key=lambda p: p["target_duration_s"] / len(p["unit_ids"]))
        plan["target_duration_s"] += 1
        left -= 1
    return result[::-1]


def pack_segments(plans, scenes, floors, caps, target, speech, voice_refs=None, brief=""):
    """Minimize restarts plus convex shot and time load over contiguous groups.

    Four units is a soft complexity scale, not a group size or a maximum.
    Preserve the resulting time budgets when combining groups.
    """
    lengths = {}
    voices = {key: voice_load(voice_samples(voice_refs, lines), lengths)
              for key, lines in speech.items()} if voice_refs else {}
    parts = list(_parts(plans, scenes, floors, caps, voices, target, speech, brief))
    limit = caps["max_seconds"]
    cost = [0.0] + [float("inf")] * len(parts)
    previous = [None] * (len(parts) + 1)
    for start, first in enumerate(parts):
        cut = _cut_cost(parts[start - 1], first, speech) if start else 0
        count = seconds = 0
        cast, samples = set(), set()
        for end in range(start, len(parts)):
            p = parts[end]
            if end > start and (p["scene_id"] != first["scene_id"] or p["boundary"]):
                break
            seconds += p["seconds"]
            count += len(p["unit_ids"])
            cast.update(p["cast"])
            samples.update(p["voices"])
            if seconds > limit or len(cast) > caps["max_images"] or not fits_audio(samples):
                break
            # Chaining too many distinct shots risks losing actions even in a short request.
            value = cost[start] + cut + 1 + (count / 4) ** 3 + (seconds / limit) ** 2
            if value < cost[end + 1]:
                cost[end + 1] = value
                previous[end + 1] = start

    result, minima = [], []
    end = len(parts)
    while end:
        start = previous[end]
        if start is None:
            raise ValueError("No feasible grouping within model limits")
        group = parts[start:end]
        first = group[0]
        ids = [uid for p in group for uid in p["unit_ids"]]
        minimum = max(caps["min_seconds"], ceil(sum(p["floor_ms"] for p in group) / 1000))
        minima.append(minimum)
        plan = dict(scene_id=first["scene_id"], unit_ids=ids,
                    target_duration_s=sum(p["seconds"] for p in group),
                    beat_starts=[p["unit_ids"][0] for p in group])
        if first["boundary"]:
            plan["break_before"] = first["boundary"]
        result.append(plan)
        end = start
    result.reverse()
    minima.reverse()
    if target is not None:
        if sum(minima) > target:
            return _fit_tight_budget(parts, scenes, floors, caps, target, speech, voices)
        # Share the required reduction across all flexible time. Taking it
        # from the longest shot group first can erase an entire action.
        extras = [p["target_duration_s"] - lo for p, lo in zip(result, minima)]
        available = target - sum(minima)
        surplus = sum(extras)
        if surplus > available:
            consumed = allocated = 0
            for p, lo, extra in zip(result, minima, extras):
                consumed += extra
                end = round(available * consumed / surplus)
                p["target_duration_s"] = lo + end - allocated
                allocated = end
    return result
