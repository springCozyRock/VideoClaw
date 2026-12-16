"""Execute one image decision at a time. A failed review never buys a new image."""

from pathlib import Path

from core.media.assets import correction_request, generated_review_prompt, image_limit
from longvideoharness.repair.planning.attempt_budget import reserve, close, snapshot, AdmissionDenied
from longvideoharness.repair.planning.upstream import image_action, request_change
from longvideoharness.repair.detection.native import filehash
from .submission import runtime


def produce(
    agent,
    data,
    client,
    row,
    category,
    template,
    evaluator,
    brief,
    force,
    folder,
    state,
    style,
    spec,
    key,
    model,
    paths,
    hashes,
    descriptions,
):
    from core.production_media import allowed_reference, save_record, review_drawing, render, review_requirements

    store = runtime(data).store
    target = row["id"]
    limit = image_limit(data)
    budget_file = folder / "draw_budget.json"
    import json

    old = json.loads(budget_file.read_text()) if budget_file.exists() else {}
    previous = max(old.get("attempts", 0), len(row.get("versions", [])))
    restricted = category == "reference" and data.get("non_graphic")

    def eligible(path):
        if category == "character":
            from core.media.turnaround import eligible_sheet
            return eligible_sheet(row, path)
        return not restricted or allowed_reference(path, data)

    def wait(reason):
        row.update(selected="", status="waiting", selection_reason=reason)
        save_record(state, row)

    if row.get("signature") != key:
        for field in (
            "style_fix",
            "selection_review",
            "assessment_key",
            "selection_reason",
            "budget_exhausted",
        ):
            row.pop(field, None)
        row.update(selected="", signature=key)
    manual = force and not row.get("style_fix")
    while True:
        status = snapshot(store, "image", target, history=previous)
        if status.pending:
            return wait("pending_receipt")
        action, hint = image_action(row, key, manual=manual, feedback=row.get("style_fix"), eligible=eligible)
        decision = store.record(
            "repair_decision",
            target,
            dict(
                action=action,
                specification=key,
                cause="MATERIAL_ERROR" if action == "repair_image" else "UNRESOLVED",
                attempts=status.used,
            ),
        )
        if action == "reuse_material":
            row.update(selected=hint, status="done", selection_reason="reused_approved")
            save_record(state, row)
            return
        if action in ("recheck", "collect_evidence"):
            return wait(action)
        if status.used >= limit:
            row["budget_exhausted"] = True
            return wait("budget_exhausted")
        agent._check_cancel()
        feedback = hint or ""
        if spec:
            prompt = spec + ("\n<feedback>\n" + str(feedback) + "\n</feedback>" if feedback else "")
        else:
            prompt = render(
                category,
                template,
                style=style,
                brief=row.get("user_visual_prompt") or brief,
                sources=descriptions,
                feedback=feedback,
            )
        if restricted:
            prompt += "\n" + render("storyboard", "non_graphic")
        ratio = "16:9" if category == "character" else data.get("video_ratio", "16:9")
        draw_model, inputs, input_hashes, prompt = correction_request(
            data, row, category, key, model, paths, hashes, prompt, feedback
        )
        change = request_change(prompt, [input_hashes[p] for p in inputs], draw_model, ratio)
        try:
            slot, fresh = reserve(
                store,
                "image",
                target,
                f"{key}/{status.used+1}",
                origin=action,
                history=previous,
                limit=limit,
                change=change,
                manual=manual,
                inputs=[decision],
            )
        except AdmissionDenied as exc:
            store.record("repair_stop", target, dict(reason=str(exc)), inputs=[decision])
            return wait("pending_receipt" if snapshot(store, "image", target).pending else "repeated_change")
        if not fresh:
            return wait("pending_receipt")
        save_record(budget_file, dict(attempts=status.used + 1, limit=limit, signature=key))
        try:
            path = client.generate_image(
                prompt=prompt,
                model=draw_model,
                image_paths=inputs or None,
                save_dir=str(folder),
                session_id=data["session_id"],
                video_ratio=ratio,
                resolution="2K",
            )[0]
            sha = filehash(path)
        except Exception:
            wait("pending_receipt")
            raise
        row.setdefault("versions", []).append(path)
        record = dict(
            prompt=prompt,
            model=draw_model,
            sources=inputs,
            source_hashes=input_hashes,
            sha256=sha,
            signature=key,
            reservation=slot,
            review=dict(review_error="pending"),
        )
        row.setdefault("records", {})[path] = record
        row["visual_prompt"] = prompt
        wait("recheck")
        close(store, slot, path=path)
        try:
            if data.get("production_gate"):
                inspection = generated_review_prompt(
                    category, evaluator, row.get("user_visual_prompt") or brief, style, links=row.get("prop_links")
                )
                attachments = [path]
            else:
                inspection = render(
                    "character" if evaluator == "eval_asset" else "reference",
                    evaluator,
                    brief=review_requirements(data, row, category, brief, spec, style, descriptions),
                    sources=descriptions,
                    style=style,
                )
                attachments = paths + [path]
            review = review_drawing(inspection, attachments, data, evaluator, category)
            if (
                type(review.get("is_acceptable")) is not bool
                or type(review.get("blocking", False)) is not bool
            ):
                raise ValueError("Invalid image verdict")
            if restricted and not allowed_reference(path, data):
                review.update(visual_constraint_failed=True, blocking=True)
            if review.get("blocking"):
                review["is_acceptable"] = False
        except Exception as exc:
            review = dict(review_error=str(exc), is_acceptable=False)
        record.update(review=review, review_inputs=attachments if not review.get("review_error") else [])
        store.record("material_review", target, dict(sha256=sha, review=review), inputs=[slot])
        row.pop("style_fix", None)
        if review["is_acceptable"]:
            row.update(selected=path, status="done", selection_reason="accepted")
            save_record(state, row)
            return
        save_record(state, row)
        manual = False
