"""Feed native observations into the same versioned planner used at assembly."""

from pathlib import Path

from longvideoharness.repair.attribution.evidence import group_findings
from longvideoharness.repair.detection.native import filehash, frames
from longvideoharness.repair.planning.daydreaming import decide
from longvideoharness.repair.planning.film import dispatch_films
from longvideoharness.repair.planning.video_candidates import assembly_choice
from longvideoharness.repair.planning.attempt_budget import snapshot


def triage(store, segment, issues, mode):
    targets = []
    for members in group_findings(issues):
        for problem in members:
            advice = decide(problem, selected_version=problem["artifact_version_id"])
            advice.update(
                mode=mode,
                policy="daydreaming-v2",
                previous_action="retry" if problem["severity"] in ("major", "critical") else "keep",
                members=[p["problem_id"] for p in members],
            )
            store.record(
                "repair_triage",
                segment,
                advice,
                inputs=list(dict.fromkeys(e["event_seq"] for e in problem["evidence"])),
            )
        # A soft label cannot suppress a major finding in the same observation.
        primary = max(members, key=lambda p: ("minor", "moderate", "major", "critical").index(p["severity"]))
        if (
            primary["severity"] in ("major", "critical")
            and decide(primary, selected_version=primary["artifact_version_id"])["action"] == "recheck"
        ):
            targets.append(primary)
    return targets


def review(memory, data, seg, clip, audit, agent, problems, check):
    store = memory.store
    sid = seg["segment_id"]
    original = audit["original"]
    media = memory.media(original)
    version = store.latest("clip_version", media)
    model = clip["records"][original]["params"]["model"]
    if not version or not model.startswith("wan"):
        audit.update(reason="needs_version_or_supported_provider")
        return
    store.record("clip_selection", sid, dict(media=media), inputs=[version])
    samples = frames(Path(media), store.path.parent / "cue-frames")
    rows = [dict(id=f"{t:.3f}s", image=str(path), sha256=filehash(path)) for t, path in samples]
    observations, targets = [], []
    for p in problems:
        if any(loc.get("segment_id", sid) != sid for loc in p["localization"]):
            continue
        target = dict(
            id=p["problem_id"],
            requirement=p["expected"],
            scope=p["subject"],
            dimension=p.get("dimension_id") or p.get("check_id"),
        )
        span = next(
            (
                (loc["episode_start_s"], loc["episode_end_s"])
                for loc in p["localization"]
                if "episode_start_s" in loc and "episode_end_s" in loc
            ),
            None,
        )
        chosen = rows
        if span:
            target["interval"] = list(span)
            chosen = [row for (t, _), row in zip(samples, rows) if span[0] - 1 <= t <= span[1] + 1]
        if not chosen:
            continue
        targets.append(target)
        observations.append(
            dict(
                id=target["id"],
                status="conflict",
                observation=p["observed"],
                frame_ids=[r["id"] for r in chosen],
            )
        )
    if not targets:
        audit.update(reason="insufficient_window_evidence")
        return
    event = store.record(
        "cue_output_review",
        "native/" + str(version),
        dict(
            targets=targets,
            results=observations,
            frames=rows,
            problems={p["problem_id"]: p for p in problems},
        ),
        inputs=[version],
    )
    clip["film_review"] = store.record(
        "film_review",
        str(version),
        dict(segment=seg, baseline=original, review=event, version=version),
        inputs=[version, event],
    )

    def verify(path, record):
        revised = check(data, seg, path, record)
        audit.update(candidate=path, candidate_problems=revised)
        return not any(p["severity"] in ("major", "critical") for p in revised)

    agent._check_cancel()
    dispatch_films(memory, [clip], dict(data, video_model=model, _verify_candidate=verify))
    info = clip.get("best3_video")
    if info:
        key = info["key"]
        stored = store.latest("best3_video_candidate", key + "-B")
        if stored:
            candidate = store.get(stored)["data"]
            path = candidate["path"]
            clip["records"][path] = candidate["record"]
            if path not in clip["versions"]:
                clip["versions"].append(path)
            audit["candidate"] = path
        if snapshot(store, "video", sid).pending:
            from core.video_submission import SubmissionUncertain

            raise SubmissionUncertain("Daydreaming candidate needs receipt reconciliation")
        if store.latest("best3_video_rank", key):
            path, _ = assembly_choice(store, clip)
            if path in clip["records"]:
                clip["selected"] = audit["selected"] = path
    clip.pop("film_review", None)
    clip.pop("best3_video", None)
