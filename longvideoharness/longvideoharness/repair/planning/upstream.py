"""Cheap decisions made before a new image or video request."""

from pathlib import Path

from ..detection.native import digest, filehash


def image_action(row, signature, *, manual=False, feedback=None, eligible=None):
    """Use only prior versions made for the same specification and verified bytes."""
    versions = [(path, row.get("records", {}).get(path, {})) for path in reversed(row.get("versions", []))]
    relevant = [(path, rec) for path, rec in versions if rec.get("signature") == signature]
    if not relevant:
        return "generate", None
    if not manual and not feedback:
        for path, record in relevant:
            review = record.get("review", {})
            if (
                review.get("is_acceptable") is True
                and not review.get("blocking")
                and not review.get("review_error")
                and not review.get("visual_constraint_failed")
                and Path(path).is_file()
                and record.get("sha256") == filehash(path)
                and (not eligible or eligible(path))
            ):
                return "reuse_material", path
    review = relevant[0][1].get("review") or {}
    if review.get("review_error") or type(review.get("is_acceptable")) is not bool:
        return "recheck", None
    hint = feedback or review.get("suggested_fix") or review.get("issues")
    if manual:
        return "manual", None
    if hint:
        return "repair_image", hint
    return "collect_evidence", None


def request_change(prompt, ordered_hashes, model, ratio):
    return digest([" ".join(prompt.split()), ordered_hashes, model, ratio])


def check_storyboard(store, segments, check, *, phase):
    for segment in segments:
        key = segment["segment_id"]
        seq = store.record("storyboard_input", key, segment)
        assessment = store.after_artifact(seq)
        for finding in assessment.get("findings", []):
            store.record(
                "repair_decision",
                key,
                dict(phase=phase, cause="STORYBOARD_ERROR", action="patch_shot", issue=finding),
                inputs=[assessment["seq"]],
            )
        if check and assessment["status"] == "blocked":
            from longvideoharness import StageBlocked

            raise StageBlocked(assessment)


def prepare_inputs(store, segment, materials, prompt, params, required):
    """One deterministic rebind for an unambiguous permutation of already selected files."""
    expected = [m["selected"] for m in materials]
    for material in materials:
        path = material["selected"]
        record = material.get("records", {}).get(path, {})
        sha = record.get("sha256")
        review = record.get("review") or {}
        if (
            sha
            and (not Path(path).is_file() or filehash(path) != sha)
            or review.get("blocking")
            or review.get("visual_constraint_failed")
            or (
                (review.get("is_acceptable") is False or review.get("review_error"))
                and material.get("selection_reason") != "usable_after_comparison"
            )
        ):
            store.record(
                "repair_decision",
                segment,
                dict(action="recheck", cause="MATERIAL_ERROR", material=material.get("id"), selected=path),
            )
            raise ValueError("Selected material changed or failed review")
    actual = params.get("reference_image_paths") or [
        params[k] for k in ("image_path", "last_image_path") if params.get(k)
    ]
    missing = [s for s in required if s not in prompt]
    if expected == actual and not missing:
        return prompt, params
    status = dict(segment=segment, expected=expected, actual=actual, missing=missing)
    observation = store.record("input_mismatch", segment, status)
    if expected != actual:
        if (
            not params.get("reference_image_paths")
            or sorted(expected) != sorted(actual)
            or len(set(actual)) != len(actual)
        ):
            store.record(
                "repair_decision",
                segment,
                dict(action="collect_evidence", cause="BINDING_ERROR"),
                inputs=[observation],
            )
            raise ValueError("Unverified material substitution")
        params = dict(params, reference_image_paths=list(expected))
        store.record(
            "repair_decision",
            segment,
            dict(action="rebind_material", cause="BINDING_ERROR"),
            inputs=[observation],
        )
    if missing:
        prompt += "\n<references>\n" + "\n".join(missing) + "\n</references>"
        store.record(
            "repair_decision",
            segment,
            dict(action="recompile_context", cause="CONTEXT_ERROR"),
            inputs=[observation],
        )
    return prompt, params
