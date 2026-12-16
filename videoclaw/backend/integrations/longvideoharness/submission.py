"""Bind one segment production to its policy, receipts and selected inputs."""

import os
from pathlib import Path


def mode(data):
    value = data.get("repair_policy") or os.getenv("LONGVIDEOHARNESS_REPAIR", "off")
    if value not in ("off", "shadow", "on"):
        raise ValueError("Expected LONGVIDEOHARNESS_REPAIR=off, shadow or on")
    return value


def runtime(data):
    """Native checks have their own session. They must never also run Adaptive."""
    from core.harness_hooks import adapter_for

    memory = adapter_for(data)
    store = memory.store if memory else None
    if data.get("production_gate"):
        if memory:
            raise ValueError("Use a separate standalone production check")
        from longvideoharness import Harness

        store = Harness(Path(data["production_gate"]) / "evidence")
        if mode(data) == "on":
            from longvideoharness.adapters.videoclaw import VideoClaw

            memory = VideoClaw(store, Path.cwd())
    if mode(data) != "off" and not memory and not data.get("production_gate"):
        raise ValueError("Daydreaming requires a session store or a production-check directory")
    if store:
        from longvideoharness.memory.l4_transcripts.store import encode

        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            key = "daydreaming"
            selected = db.execute(
                "SELECT data FROM events WHERE kind='repair_policy' AND key=?", (key,)
            ).fetchone()
            policy = encode(dict(mode=mode(data)))
            if selected and selected[0] != policy:
                raise ValueError(
                    "Repair policy changed. Resume with the original policy or use a new session"
                )
            if not selected:
                store._insert(db, "repair_policy", key, (policy, "[]", "[]", "[]"), [])
    return memory


def manual_operation(store, segment, operation, signature):
    """A replay must not regenerate or replace a newer user selection."""
    from longvideoharness.repair.planning.attempt_budget import lookup, AdmissionDenied
    from core.video_submission import SubmissionUncertain

    if not isinstance(operation, str) or not operation.strip():
        raise ValueError("Expected a nonempty operation_id")
    prior = lookup(store, "video", segment, "manual/" + operation)
    if prior:
        _, request, result = prior
        if request.get("change") != signature:
            raise AdmissionDenied("Manual operation already bound to another request")
        if not result:
            raise SubmissionUncertain("Manual operation needs reconciliation")
        if result["state"] != "not_submitted":
            return False
    return True


def bind(journal, store, segment, clip, manual, *, operation=None, signature=None):
    """Called by TracedClient after validation, before handing control to the provider."""
    from longvideoharness.repair.planning.attempt_budget import reserve
    from core.video_submission import SubmissionUncertain

    history = len(set(clip.get("versions", ())) | set(clip.get("records", {})))

    def claim(attempt, request):
        if journal.entry.get("reservation"):
            raise SubmissionUncertain("Recover the previously reserved generation")
        key = "manual/" + operation if manual and operation else "native/" + journal.entry["path"]
        slot, fresh = reserve(
            store,
            "video",
            segment,
            key,
            origin="manual" if manual else "production",
            manual=manual,
            change=signature if manual and operation else None,
            inputs=[attempt],
            history=history,
            limit=3,
            seconds=request.get("duration"),
        )
        if not fresh:
            raise SubmissionUncertain("Existing generation needs reconciliation")
        journal.trace["reservation"] = slot
        journal.entry["reservation"] = slot

    journal.claim = claim


def complete(journal, store):
    from longvideoharness.repair.planning.attempt_budget import close

    if journal.entry.get("reservation") and journal.entry.get("store", str(store.path)) != str(store.path):
        raise ValueError("Receipt belongs to another session")
    close(store, journal.entry.get("reservation"), path=journal.entry["path"])


def generate_once(agent, client, prompt, params, data, segment, destination, journal):
    """One local validation correction at most. Never rewrite an ambiguous provider error."""
    from core.agents.doctor_agent import DoctorAgent
    from longvideoharness import StageBlocked

    try:
        client.generate_video(prompt=prompt, save_path=destination, **params)
        return prompt, None, None
    except ValueError as error:
        if isinstance(error, StageBlocked) or journal.marker.exists() or journal.entry.get("reservation"):
            raise
        if not any(term in str(error).lower() for term in ("prompt too long", "prompt format")):
            raise
        rewrite, diagnosis, result = DoctorAgent(llm_model=data["llm_model"]).maybe_rewrite_prompt(
            stage="video_generation",
            model=params["model"],
            prompt=prompt,
            error=str(error),
            context={"segment_id": segment},
        )
        if not rewrite or diagnosis.get("reason_type") not in ("prompt_too_long", "prompt_format"):
            raise
    agent._check_cancel()
    client.generate_video(prompt=rewrite, save_path=destination, **params)
    return rewrite, diagnosis, result
