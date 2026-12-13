"""Diagnose one version-bound finding using only its selected production chain."""
from .provider import ContextOverflow, measured_judge
from longvideoharness.prompts import read_prompt
from ..detection.media import evidence, render
from ..detection.storyboard_text import media_evidence
from ..detection.native import digest, filehash
from ..detection.protocol import MODEL, dimension_name
from ..detection.scanner import unique

STAGES = {"source":"script", "script_span":"script", "storyboard":"storyboard",
          "submitted_prompt":"video_request", "image_prompt":"image_request"}


def stage_of(row):
    role = row["role"]
    if role.startswith("output_") or role == "audio_stream_probe":
        return "episode_video" if row.get("transition_id") else "video_render"
    return STAGES.get(role, "visual_material")


def diagnose(store, finding, episode, segments, judge):
    data = finding["data"]
    cited = data["evidence"]
    scope = {r.get("segment") for r in cited}
    scope.update(sid for row in cited for sid in row.get("matched_segments", []))
    owned = {r["seq"] for r in cited}
    selected = [s for s in segments if s["id"] in scope or any(
        r["seq"] in owned for r in [s["board"], s["request"], *s["images"]])]
    rows = []
    records = []
    for n, s in enumerate(selected, 1):
        raw = store.get(s["request"]["seq"])["data"]
        params = raw.get("params", raw)
        settings = ", ".join(f"{k}={params[k]}" for k in ("model", "duration", "seed", "size")
                             if k in params)
        records.append(f"Segment {n}: storyboard and bound materials → submitted video prompt → "
                       f"selected render ({s['end']-s['start']:.2f} seconds) → episode. {settings}")
        rows.extend(r for r in segments[0].get("script_inventory", [])
                    if s["id"] in r.get("matched_segments", []) and
                    all(r.get("text") != source.get("text") for source in s["source"]))
    for s in selected:
        rows.extend([*s["source"], s["board"], *s.get("image_prompts", {}).values(),
                     *(r for group in s.get("origins", {}).values() for r in group),
                     *s["images"], s["request"]])
        if not any(r.get("segment")==s["id"] and "window" in r for r in cited):
            track = s["clip_timeline"]
            media, _ = evidence([dict(s,timeline=track)], "av" if track["has_audio"] else "video",
                                s["start"], s["end"])
            rows.extend(media)
    rows = unique([*rows, *cited])
    for row in rows:
        if row.get("image") and filehash(row["image"]) != row["sha256"]:
            raise ValueError("A bound image changed after detection")
    content, paths, labels = media_evidence("V2", rows, render)
    problem = data["finding"]
    observations = []
    for ref in problem["evidence"]:
        names = [name for name,(row,unit) in labels.items() if row["id"] == ref["id"]
                 and (not ref.get("unit_id") or unit == ref["unit_id"])]
        when = (f" at episode {ref['episode_start_s']:g}–{ref['episode_end_s']:g} s"
                if "episode_start_s" in ref and "episode_end_s" in ref else "")
        region = f" in normalized box {ref['region']}" if "region" in ref else ""
        observations.append(f"{', '.join(names)}{when}{region}: {ref['observed']}")
    prompt = read_prompt("diagnosis", "root_cause") + (
        f"\n# Problem report\n{dimension_name(data['dimension'])} — {problem['subject']}\n"
        f"Expected: {problem.get('expected', '')}\nObserved: {problem['observation']}\n"
        f"Tags: {', '.join(problem.get('attribution_tags', []))}\nReported evidence:\n" + "\n".join(observations) +
        "\n# Generation record\n" + "\n".join(records) + "\n# Selected production evidence\n" + content)
    seqs = [finding["seq"], episode]
    key = digest([MODEL, seqs, prompt, rows])
    old = store.latest("root_cause_report", key)
    if old:
        return store.get(old)
    status = dict(status="unresolved", origin=None, hypothesis=None, facts=[], reason="Unverifiable diagnosis")
    call = measured_judge(store, finding["seq"], "root_cause", judge)
    for _ in range(2):
        try:
            answer = call(prompt, paths)
            facts = answer["facts"]
            if (not isinstance(facts, list) or not all(f["label"] in labels and
                    isinstance(f.get("fact"), str) and f["fact"].strip() for f in facts)
                    or not isinstance(answer.get("reason"), str) or not answer["reason"].strip()):
                raise ValueError("Cite supplied evidence and give a reason.")
            ids = {labels[f["label"]][0]["id"] for f in facts}
            if answer["status"] == "proposed":
                if (answer.get("origin") not in {f["label"] for f in facts} or not answer.get("hypothesis")
                        or not answer.get("alternative") or not ids.intersection(r["id"] for r in cited)):
                    raise ValueError("Cite the origin and observed consequence and provide an alternative.")
            elif answer["status"] not in ("unresolved", "false_positive") or (
                    answer["status"] == "false_positive" and not ids.intersection(r["id"] for r in cited)):
                raise ValueError("Unsupported disposition.")
            else:
                answer.update(origin=None, hypothesis=None)
            status = answer
            break
        except ContextOverflow as exc:
            status["reason"] = str(exc)
            break
        except (ValueError, KeyError, TypeError) as exc:
            prompt += "\nReturn the complete JSON object. Correction: " + str(exc)
    origin = labels[status["origin"]][0] if status.get("origin") else None
    refs = {label:dict(id=r["id"], version=r["seq"], unit=unit) for label,(r,unit) in labels.items()}
    products = [dict(segment=s["id"], storyboard=s["board"]["seq"], request=s["request"]["seq"], clip=s["clip"])
                for s in selected]
    source_stage = stage_of(origin) if origin else None
    facts_with_versions = [dict(f, **refs[f["label"]]) for f in status["facts"]]
    payload = dict(status, diagnosis_evidence=facts_with_versions, origin_version=origin["seq"] if origin else None,
                   source_stage=source_stage, episode_version=episode, affected_artifacts=products,
                   evidence_index=refs, items=rows, problem_id=finding["key"])
    return store.get(store.record("root_cause_report", key, payload, inputs=seqs))
