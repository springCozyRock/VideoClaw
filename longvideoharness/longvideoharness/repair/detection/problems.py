"""Project validated findings into versioned, localized detection outputs."""
from longvideoharness.repair.detection.native import digest
from longvideoharness.repair.detection.protocol import allowed_tags
from longvideoharness.repair.detection.protocol import TAGS
from .protocol.catalog import canonical


TYPES = {"S": "storyboard", "I": "single_keyframe", "MI": "episode_keyframes",
         "V": "shot_video", "MV": "episode_video"}
CHECK_TYPES = {"T1": "script", "T2": "script", "S2": "storyboard", "A1": "reference_asset",
               "A2": "reference_binding", "A3": "generation_request"}
KEYFRAMES = {"keyframe", "first_frame", "last_frame", "grid"}
SEVERITIES = ("minor", "moderate", "major", "critical")


def check_finding(dimension, finding, indexed):
    for field in ("expected", "subject", "observation"):
        if not isinstance(finding.get(field), str) or not finding[field].strip():
            raise ValueError(f"Missing finding field {field}")
    if finding.get("severity") not in SEVERITIES:
        raise ValueError("Invalid severity")
    tags = finding.get("attribution_tags")
    if not isinstance(tags, list) or not tags or any(t not in allowed_tags(dimension) for t in tags):
        raise ValueError("Choose tags from this dimension's vocabulary")
    finding["attribution_tags"] = list(dict.fromkeys(tags))
    finding["tag"] = tags[0]  # Primary tag consumed by historical trace and repair code.
    for citation in finding["evidence"]:
        row = indexed[citation["id"]]
        if "region" in citation:
            box = citation["region"]
            if not ("image" in row or row.get("window", {}).get("mode") in ("video", "av")):
                raise ValueError("A bbox requires visual evidence")
            if (not isinstance(box, list) or len(box) != 4 or
                    not all(type(v) in (int, float) and 0 <= v <= 1 for v in box) or
                    box[0] >= box[2] or box[1] >= box[3]):
                raise ValueError("Invalid normalized bbox")
        if "quote" in citation:
            quote = citation["quote"]
            text = row.get("text")
            unit = citation.get("unit_id")
            if isinstance(text, list):
                text = [s for s in text if isinstance(s, dict) and
                        (unit is None or str(s.get("unit_id")) == str(unit))]
            if not isinstance(quote, str) or not quote.strip() or not contains_quote(text, quote):
                raise ValueError("Quote must occur verbatim in the cited text or shot")
        elif "unit_id" in citation:
            raise ValueError("Cite the shot text with the unit_id")


def contains_quote(value, quote):
    if isinstance(value, str):
        return quote in value
    if isinstance(value, dict):
        return any(contains_quote(v, quote) for v in value.values())
    return isinstance(value, list) and any(contains_quote(v, quote) for v in value)


def location(row, citation, number, artifact_type):
    loc = dict(location_id=f"L{number}", evidence_id=row["id"])
    for source, dest in (("episode", "episode_id"), ("scene", "scene_id"), ("segment", "segment_id"),
                         ("unit", "shot_id"), ("side", "side"), ("transition_id", "transition_id")):
        if row.get(source) is not None:
            loc[dest] = row[source]
    if isinstance(row.get("brief"), dict):
        shot = row["brief"].get("shot")
        unit = row["brief"].get("unit_id")
        if unit is None and isinstance(shot, dict):
            unit = shot.get("unit_id")
        if unit is not None:
            loc["shot_id"] = unit
    if citation.get("unit_id") is not None:
        loc["shot_id"] = citation["unit_id"]
    if row.get("image"):
        loc["image_id"] = row["id"]
    if "region" in citation:
        loc["bbox"] = citation["region"]
    if "char_start" in row:
        loc["text_span"] = dict(start=row["char_start"], end=row["char_end"], quote=row["text"])
    if "quote" in citation:
        loc["text_span"] = {"quote": citation["quote"]}
        text = row.get("text")
        if isinstance(text, str) and text.count(citation["quote"]) == 1:
            start = row.get("char_start", 0) + text.index(citation["quote"])
            loc["text_span"].update(start=start, end=start + len(citation["quote"]))
    start = citation.get("episode_start_s", row.get("seconds"))
    end = citation.get("episode_end_s", row.get("end_seconds"))
    if start is not None:
        loc["episode_start_s"] = start
        if end is not None:
            loc["episode_end_s"] = end
        offset = row.get("segment_offset", row.get("offset"))
        if artifact_type == "shot_video" and offset is not None:
            origin = row["seconds"] - offset
            loc["segment_start_s"] = round(start - origin, 6)
            if end is not None:
                loc["segment_end_s"] = round(end - origin, 6)
    return loc


def target_rows(kind, rows, scope, cited):
    if kind == "episode_video" or kind == "shot_video":
        return [r for r in rows if r["role"].startswith("output_") or r["role"] == "audio_stream_probe"]
    if kind == "single_keyframe" or kind == "reference_asset":
        return [r for r in rows if r["id"] == scope]
    if kind == "episode_keyframes":
        return [r for r in rows if r["role"] in KEYFRAMES]
    if kind == "script":
        return [r for r in rows if r["role"] == "script_span"]
    if kind == "generation_request":
        return [r for r in rows if r["role"] == "submitted_prompt" or r.get("request_image_number")]
    if kind == "storyboard":
        boards = [r for r in rows if r["role"] == "storyboard"]
        return [r for r in boards if r["id"] in cited] or boards
    return [r for r in rows if r["id"] == scope] or [r for r in rows if r.get("request") or r["role"] == "submitted_prompt"]


def instances(session, task, rows, results):
    indexed = {r["id"]: r for r in rows}
    out = []
    for result in results:
        if result["status"] != "detected":
            continue
        dimension = result["dimension"]
        kind = TYPES.get(dimension.split("-")[0]) or CHECK_TYPES[canonical(task["group"])]
        for finding in result["findings"]:
            evidence, locations = [], []
            for n, citation in enumerate(finding["evidence"], 1):
                row = indexed[citation["id"]]
                loc = location(row, citation, n, kind)
                locations.append(loc)
                ref = dict(evidence_id=row["id"], location_id=loc["location_id"], role=row["role"],
                           event_seq=row["seq"], observed=citation["observed"])
                path = row.get("image") or row.get("window", {}).get("source")
                if path:
                    ref["path"] = path
                if row.get("sha256"):
                    ref["sha256"] = row["sha256"]
                evidence.append(ref)
            targets = target_rows(kind, rows, task.get("artifact_scope",task["scope"]), {e["evidence_id"] for e in evidence})
            versions = set()
            for row in targets:
                if kind == "episode_video":
                    versions.add(str(row["seq"]))
                elif kind == "shot_video":
                    versions.add(f'{row.get("clip", row["seq"])}:{row.get("segment", "")}')
                else:
                    versions.add(f'{row["seq"]}:{row["id"]}')
            if not versions:
                raise ValueError("Missing evaluated artifact version")
            version = digest([session, kind, task.get("keyframe_collection") or sorted(versions)])
            official = dimension in TAGS
            instance = dict(artifact_type=kind, artifact_version_id=version, dimension_id=dimension if official else None,
                            attribution_tags=finding["attribution_tags"] if official else [],
                            subject=finding["subject"], expected=finding["expected"], observed=finding["observation"],
                            severity=finding["severity"], localization=locations, evidence=evidence)
            if not official:
                instance.update(check_id=dimension, check_tags=finding["attribution_tags"])
            instance["description"] = f'{finding["subject"]}：预期{finding["expected"]}；实际{finding["observation"]}'
            identity = sorted((digest([{k:v for k,v in loc.items() if k != "location_id"}, ref["event_seq"]])
                               for loc,ref in zip(locations,evidence)))
            instance["problem_id"] = "p-" + digest([version, dimension, sorted(finding["attribution_tags"]),
                                                     finding["subject"], finding["observation"], identity])
            finding["problem_id"] = instance["problem_id"]
            out.append(instance)
    return out
