"""Gather versioned input and output evidence before asking for a local intervention."""

from pathlib import Path

from longvideoharness.memory.l1_context.reference_selection import fingerprint
from longvideoharness.memory.l2_notes import experience as repair_experience
from longvideoharness.repair.detection.native import filehash


def live_strategy(memory, seg, native, review, observed, target, *, boundary_rows=()):
    from longvideoharness.repair.planning import video_candidates as api
    from longvideoharness.repair.attribution.review import recheck, decide
    from longvideoharness.repair.detection.native import ancestors, item
    from longvideoharness.repair.detection.references import bound_asset, reference_scope

    store = memory.store
    sid = seg["segment_id"]
    cited = next(r for r in observed["results"] if r["id"] == target["id"])
    labels = set(cited.get("frame_ids", []))
    images = [
        dict(r, seq=review, role="output_frame", segment=sid)
        for r in observed.get("frames", [])
        if r["id"] in labels
    ]
    from longvideoharness.repair.attribution.repair_context import (
        source_context,
        previous_attempts,
        record_context,
        output_windows,
    )
    from longvideoharness.repair.attribution.provider import measured_judge, ContextOverflow

    clip_versions = [seq for seq in store.get(review)["inputs"] if store.get(seq)["kind"] == "clip_version"]
    chain = list(ancestors(store, clip_versions[0])) if len(clip_versions) == 1 else []
    originals, missing = source_context(chain, seg)
    expectation = item("requirement", "review_requirement", review, text=target["requirement"], segment=sid)
    for label in sorted(labels):
        evidence = next((r for r in images if r["id"] == label), {})
        path = Path(evidence.get("image") or "")
        if not path.is_file() or evidence.get("sha256") and filehash(path) != evidence["sha256"]:
            missing.append("output_frame/" + label)
    question = dict(
        dimension=target.get("dimension", "render_requirement"),
        subject=target.get("scope"),
        observation=cited["observation"],
    )
    windows = []
    dimension = question["dimension"]
    if dimension == "render_requirement" or dimension.startswith(("V-D", "V-E", "V-F", "MV-")):
        windows, absent = output_windows(store, review, sid, target.get("interval"))
        missing.extend(absent)
    if dimension.startswith("MV-") and not boundary_rows:
        missing.append("adjacent_selected_clip_for_cross_shot_comparison")
    boundary_ids = {r["id"] for r in boundary_rows}
    intent = [
        expectation,
        *originals,
        *images,
        *(r for r in windows if r["id"] not in boundary_ids),
        *boundary_rows,
    ]
    from longvideoharness.repair.verification.cut_observation import submitted_request

    request_seq = review
    if len(clip_versions) == 1:
        try:
            request_seq = submitted_request(store, clip_versions[0])
            actual = store.get(request_seq)["data"]
            actual_params = actual.get("params", actual)
            snapshot = store.latest("submitted_media_snapshot", str(request_seq))
            if snapshot:
                from longvideoharness.adapters.production import production_host

                hashes = store.get(snapshot)["data"]["hashes"]
                if hashes is None or hashes != production_host().media_snapshot(native["params"]):
                    missing.append("version_matched_attachment_bytes")
            if actual.get("prompt") != native["submitted_prompt"]:
                missing.append("version_matched_submitted_text")
            for field in ("reference_image_paths", "image_path", "last_image_path", "reference_audio_paths"):
                if actual_params.get(field) != native["params"].get(field) and (
                    actual_params.get(field) or native["params"].get(field)
                ):
                    missing.append("version_matched_" + field)
        except (ValueError, KeyError):
            missing.append("submitted_request_version")
    else:
        missing.append("selected_clip_version")
    req = item("submitted", "submitted_prompt", request_seq, text=native["submitted_prompt"], segment=sid)
    shots = [{k: v for k, v in shot.items() if k != "source_text"} for shot in seg.get("shots", [])]
    board_event = next(
        (
            e
            for e in chain
            if e["kind"].startswith("storyboard_")
            and e["key"] == sid
            and e["data"].get("shots") == seg.get("shots")
        ),
        None,
    )
    board = item(
        "board",
        "storyboard",
        board_event["seq"] if board_event else review,
        text=shots,
        segment=sid,
        basis="storyboard_version" if board_event else "reviewed_segment_snapshot",
    )
    rows = [*intent, board, req]
    materials = {
        Path(memory.media(m["selected"])).resolve(): m
        for m in native.get("materials", [])
        if m.get("selected")
    }
    for i, path in enumerate(native["params"].get("reference_image_paths") or []):
        path = memory.media(path)
        if not path or not Path(path).is_file():
            missing.append(f"submitted_attachment/{i}")
        else:
            material = materials.get(Path(path).resolve(), {})
            brief = material.get("brief")
            scope = reference_scope(
                material.get("role", "attachment"), brief, asset=bound_asset(chain, brief), metadata=material
            )
            rows.append(
                item(
                    f"ref-{i}",
                    "reference_image",
                    request_seq,
                    image=path,
                    segment=sid,
                    slot=f"reference_image_paths[{i}]",
                    brief=brief,
                    reference_scope=scope,
                )
            )
    for field, role in (("image_path", "first_frame"), ("last_image_path", "last_frame")):
        path = native["params"].get(field)
        if path:
            path = memory.media(path)
            if Path(path).is_file():
                rows.append(
                    item(
                        field,
                        role,
                        request_seq,
                        image=path,
                        segment=sid,
                        slot=field,
                        reference_scope=reference_scope(role, None),
                    )
                )
            else:
                missing.append("submitted_" + field)
    if native["params"].get("reference_audio_paths") or native["params"].get("first_clip_path"):
        missing.append("submitted_audio_or_video_reference_review")
    if not images and not boundary_rows:
        missing.append("cited_output_frames")
    if missing:
        strategy = dict(action="collect_evidence", reason="缺少可定位的原文、附件或画面证据", missing=missing)
        record_context(store, review, "incomplete", rows, missing)
        seq = store.record(
            "best3_strategy",
            fingerprint([review, target]),
            dict(target=target, decision=dict(strategy=strategy), items=rows),
            inputs=[review],
        )
        return seq, dict(strategy, impact="unknown")
    history = previous_attempts(store, review, sid, target)
    context_question = dict(question, pre_repair_decision=True)
    if history:
        context_question["previous_attempts"] = history
        context_question["history_use"] = (
            "Previous attempts are hypotheses and outcomes, not original requirements or causal proof."
        )
    try:
        # The visual comparison needs the selected references and their binding scope.
        # Derived board and request text are reserved for attribution.
        references = [row for row in rows if row["role"] in ("reference_image", "first_frame", "last_frame")]
        recheck_rows = [*intent, *references]
        record_context(store, review, "recheck", recheck_rows, [])
        verified = recheck(measured_judge(store, review, "recheck", api.judge), question, recheck_rows)
        record_context(store, review, "attribution", rows, [], history)

        def select_strategy(diagnosis, options, valid):
            return repair_experience.consult(
                store, review, seg, native, target, diagnosis, rows, options, valid, api.judge
            )

        verdict = decide(
            measured_judge(store, review, "attribution", api.judge),
            context_question,
            verified,
            rows,
            retry_eligible=native["params"].get("seed") in (None, -1),
            select_strategy=select_strategy,
        )
    except ContextOverflow as exc:
        record_context(store, review, "incomplete", rows, ["context_budget"], history)
        verdict = dict(
            review=dict(impact="unknown"), strategy=dict(action="collect_evidence", reason=str(exc))
        )
    seq = store.record(
        "best3_strategy",
        fingerprint([review, target]),
        dict(target=target, decision=verdict, items=rows),
        inputs=[review],
    )
    return seq, dict(verdict["strategy"], impact=verdict["review"].get("impact", "unknown"))
