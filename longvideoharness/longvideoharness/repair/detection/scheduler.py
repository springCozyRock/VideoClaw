"""Select checks by evaluated artefact, then construct the evidence for each context."""

from .media import evidence, window_end
from .protocol import CARDS, CHECK_CARDS, GROUPS
from .protocol.catalog import ALIASES, ARTEFACTS, canonical


def unique(rows):
    return list({row["id"]: row for row in rows}.values())


def job(group, scope, rows, na=()):
    group = canonical(group)
    cards = CHECK_CARDS[group] if group in CHECK_CARDS else {code: CARDS[code] for code in GROUPS[group]}
    return dict(group=group, scope=scope, items=unique(rows), cards=cards, na=list(na))


def timed_job(group, sides, mode, start, end, context, na=()):
    rows, unavailable = evidence(sides, mode, start, end)
    scope = "-".join(s["id"] for s in sides) + f"-{start:g}-{end:g}"
    task = job(group, scope, [*context, *rows], na)
    if unavailable:
        task["unavailable"] = unavailable
        task["source_version"] = [(s.get("timeline") or {}).get("sha256") for s in sides]
    return task


def shot_comparison(group, sides, start, end, scope, *, cut=False):
    sound = group == "MV2" and bool((sides[0].get("timeline") or {}).get("has_audio"))
    task = timed_job(group, sides, "av" if sound else "video", start, end, [s["board"] for s in sides])
    task["scope"] = scope
    if group == "MV2":
        # Play the full selected segment(s), while keeping citations local to the cut.
        context_start, context_end = sides[0]["start"], sides[-1]["end"]
        for row in task["items"]:
            if "window" not in row:
                continue
            window = row["window"]
            origin = window.get("episode_offset", 0)
            window.update(
                start=round(context_start - origin, 6),
                end=round(min(context_end - origin, sides[0]["timeline"]["duration"]), 6),
            )
            row["local_start"] = round(row["seconds"] - context_start, 6)
            row["local_end"] = round(row["end_seconds"] - context_start, 6)
    if group == "MV2" and not sound:
        task["missing"] = {"MV-E1": "No audible dialogue evidence at this cut."}
    for n, row in enumerate(r for r in task["items"] if "window" in r):
        row.update(side=f"{scope}/{n}", transition_id=scope)
        if cut:
            row["boundary"] = "observed_visual_change_candidate"
    return task


def selection(groups=None, artefacts=None):
    """No explicit selection retains the original ten evaluation templates."""
    selected = {canonical(group) for group in groups or ()}
    permitted = set()
    for target in artefacts or ():
        if target not in ARTEFACTS:
            raise ValueError(f"Unknown artefact {target!r}")
        permitted.update(ARTEFACTS[target])
    if permitted and selected - permitted:
        raise ValueError("Requested groups do not belong to the selected artefacts")
    return selected or permitted or set(GROUPS)


def script_jobs(episode, groups):
    first = episode[0]
    # The script-only judge cannot see storyboard alignment, even indirectly.
    spans = [
        {k: v for k, v in row.items() if k != "matched_segments"}
        for row in first.get("script_inventory", [])
    ]
    source = first.get("original_source")
    for group in ("T1", "T2"):
        if group not in groups or not spans:
            continue
        rows = [*spans, source] if group == "T2" and source else spans
        task = job(group, f"episode-{first['episode']}-script", rows)
        if group == "T2" and not source:
            task["unavailable"] = "Independent episode source unavailable."
        yield task


def jobs(episodes, *, groups=None, include_auxiliary=False):
    selected = selection(groups)
    if include_auxiliary:  # Older callers requested the ten templates plus four binding checks.
        selected.update(ALIASES.values())
    for task in _tasks(episodes, selected):
        if canonical(task["group"]) in selected:
            yield task


def _tasks(episodes, selected):
    seen_assets = set()
    for ep in episodes:
        yield from script_jobs(ep, selected)
        if selected <= {"T1", "T2"}:
            continue
        if "S2" in selected:
            yield from ep[0].get("board_checks", [])
        if "A1" in selected:
            for asset in ep[0].get("selected_assets", []):
                if asset["scope"] not in seen_assets:
                    seen_assets.add(asset["scope"])
                    yield asset

        episode = ep[0]["episode"]
        script = ep[0].get("script_inventory", [])
        sources = script or [row for segment in ep for row in segment["source"]]
        board = job("S1", f"episode-{episode}-storyboard", [*sources, *[s["board"] for s in ep]])
        if not script:
            board["missing"] = {"S-A1": "Full original episode script unavailable."}
        yield board

        keys = []
        for s in ep:
            sid = s["id"]
            images = s["images"]
            keyframes = [r for r in images if r["role"] in ("first_frame", "last_frame", "keyframe", "grid")]
            if "A3" in selected and (images or s["request"].get("text")):
                request = job("A3", sid, [*s["source"], s["board"], s["request"], *images])
                if not s["request"].get("text"):
                    request["unavailable"] = "Submitted prompt for this request is missing."
                yield request
            if "A2" in selected:
                yield from s.get("uses", [])
            for k in keyframes:
                keys.append((s, k))
                yield job("I1", k["id"], [k])
                prompt = s.get("image_prompts", {}).get(k["id"])
                task = job("I2", k["id"], [k, prompt] if prompt else [k])
                if not prompt:
                    task["unavailable"] = "Submitted prompt for this image version is missing."
                yield task
                refs = s.get("origins", {}).get(k["id"], [])
                grid = k["role"] == "grid"
                task = job("I3", k["id"], [k, *refs], () if grid else ("I-D1", "I-D4"))
                if not refs:
                    required = ["I-C1", "I-C2", "I-C3", "I-D3"]
                    if not grid:
                        required.append("I-D5")
                    task["missing"] = {c: "Bound image reference unavailable." for c in required}
                yield task

            if not selected.intersection(("V1", "V2", "V3", "MV1", "MV2")):
                continue
            # Native sessions retain the selected generation; manifests supply an episode interval.
            track = s.get("clip_timeline") or s.get("timeline")
            segment = dict(s, timeline=track)
            start, end = s["start"], s["end"]
            if "V1" in selected:
                yield timed_job("V1", [segment], "video", start, end, [])
            if "V2" in selected:
                task = timed_job(
                    "V2",
                    [segment],
                    "video",
                    start,
                    end,
                    [s["request"], *images],
                    () if keyframes else ("V-B3",),
                )
                if not s["request"].get("text"):
                    task["missing"] = {
                        c: "Submitted video prompt unavailable." for c in ("V-B1", "V-B2", "V-D2", "V-D4")
                    }
                yield task
            if "V3" in selected:
                mode = "av" if track and track["has_audio"] else "video"
                task = timed_job("V3", [segment], mode, start, end, [*s["source"], s["board"]])
                if track:
                    task["segment_probe"] = {
                        k: segment[k] for k in ("id", "start", "end", "timeline", "clip", "episode")
                    }
                yield task

            for cut in s.get("cuts", []):
                sides = [dict(s, end=cut), dict(s, start=cut)]
                for group in ("MV1", "MV2"):
                    if group not in selected:
                        continue
                    yield shot_comparison(
                        group,
                        sides,
                        max(s["start"], cut - 3),
                        min(s["end"], cut + 3),
                        f"{sid}-cut-{cut:g}",
                        cut=True,
                    )

        # Each comparison uses ordered evidence from distinct shot segments.
        collection = [(k["id"], k["seq"], k.get("sha256")) for _, k in keys]
        key_segments = {s["id"] for s, k in keys}
        if len(key_segments) > 1:
            yield dict(
                job("MI1", f"ep{episode}-keys", [r for s, k in keys for r in (k, s["board"])]),
                keyframe_collection=collection,
            )
        if not selected.intersection(("MV1", "MV2")):
            continue
        previous = {}
        for index, right in enumerate(ep):
            peers = {index - 1} if index else set()
            anchors = [("character", str(x)) for x in right.get("entities", [])]
            if right.get("scene"):
                anchors.append(("scene", right["scene"]))
            peers.update(previous[a] for a in anchors if a in previous)
            for n in sorted(peers):
                left = ep[n]
                scope = f'{left["id"]}-to-{right["id"]}'
                start, end = max(left["start"], left["end"] - 4), min(right["end"], right["start"] + 4)
                if n == index - 1 and "MV2" in selected:
                    yield shot_comparison("MV2", [left, right], start, end, scope)
                if "MV1" not in selected:
                    continue
                rows = []
                unavailable = None
                for side in (left, right):
                    rows.append(side["board"])
                    lo = side["start"]
                    while lo < side["end"]:
                        hi = window_end(lo, side["end"])
                        media, error = evidence([side], "video", lo, hi)
                        rows.extend(media)
                        unavailable = unavailable or error
                        lo = hi
                task = job("MV1", scope, rows)
                if unavailable:
                    task["unavailable"] = unavailable
                yield task
            previous.update((a, index) for a in anchors)
