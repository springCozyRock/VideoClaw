"""Diagnose one selected episode finding, repair locally and recheck the candidate."""
from pathlib import Path

from longvideoharness.repair.detection.native import read_episode
from longvideoharness.repair.detection.scanner import jobs, run_job


def close_loop(store, episode, finding_id, judge, *, max_segments=1, image_model=None, render_candidate=None):
    """Run a version-bound diagnosis, scoped repair and blind detector regression."""
    import fcntl
    from longvideoharness.repair.detection.protocol import GROUPS, require_episode_finding
    from longvideoharness.repair.attribution.root_cause import diagnose
    from longvideoharness.repair.planning.targeted import plan
    from longvideoharness.repair.verification.redetect import compare, scan

    if type(max_segments) is not int or max_segments < 1:
        raise ValueError("A positive segment allowance is required")
    if store.get(episode)["kind"] != "episode_video":
        raise ValueError("Select an original episode_video event")
    finding = store.get(finding_id)
    if finding["kind"] != "diagnostic_finding":
        raise ValueError("Select a registered diagnostic finding")
    problem = require_episode_finding(finding["data"])
    if problem["group"] not in GROUPS:
        raise ValueError("Select a finding from the ten episode detector templates")
    receipt = dict(episode=episode, finding=finding_id, problem_id=finding["key"])
    parents = [episode, finding_id]

    def finish(status, **extra):
        payload = dict(receipt, status=status, **extra)
        report = store.record("repair_loop_report", f"{episode}/{finding_id}", payload, inputs=parents)
        if "candidate" in payload:
            store.schedule_dream()
        return store.get(report)

    # Concurrent workers share one reservation and one candidate lineage for this finding.
    with (store.path.parent/f"repair-loop-{episode}-{finding_id}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        segments = read_episode(store, episode, Path.cwd())
        original_task = store.get(finding["inputs"][0])["data"]
        matched = [j for j in jobs([segments]) if j["group"] == original_task["group"]
                   and j["scope"] == original_task["scope"]]
        if len(matched) != 1:
            return finish("inconclusive", reason="Detector scope no longer matches the original episode.")
        baseline = run_job(store, matched[0], judge)
        if finding["key"] not in {p["problem_id"] for p in baseline["data"]["problem_instances"]}:
            return finish("inconclusive", reason="Original defect is not reproduced on the selected version.",
                          baseline_scan=baseline["seq"])
        diagnosis = diagnose(store, finding, episode, segments, judge)
        parents.append(diagnosis["seq"])
        receipt["diagnosis"] = {k:v for k,v in diagnosis["data"].items() if k != "items"}
        receipt["diagnosis_version"] = diagnosis["seq"]
        if diagnosis["data"]["status"] != "proposed":
            return finish(diagnosis["data"]["status"])
        from longvideoharness.memory.l2_notes.notes import episode_signature
        signature = episode_signature(store, finding, diagnosis, segments)
        receipt["signature"] = signature
        proposal = plan(store, finding, diagnosis, max_segments, image_model, judge,
                        signature=signature)
        parents.append(proposal["seq"])
        strategy = proposal["data"]["result"]["strategy"]
        receipt.update(repair=strategy, plan_version=proposal["seq"])
        if strategy["action"] != "repair":
            return finish("blocked", reason=strategy["reason"])
        originals = scan(store, segments, judge)
        if render_candidate is None:
            from longvideoharness.repair.planning.trial import run as render_candidate
        try:
            candidate = render_candidate(store, episode, proposal["seq"], "B",
                dict(image_it2i_model=image_model,session_id="lvh_targeted_repair"), candidate_only=True)
        except ValueError as exc:
            return finish("blocked", reason=str(exc))
        receipt["candidate"] = candidate
        parents.append(candidate["episode_version"])
        from longvideoharness.repair.detection.native import filehash
        if candidate["original_version"] != episode or filehash(candidate["media"]) != candidate["sha256"]:
            return finish("inconclusive", reason="Candidate version or bytes differ from the repair receipt.")
        import subprocess
        try:
            revised = read_episode(store, candidate["episode_version"], Path.cwd())
            checked = scan(store, revised, judge)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            return finish("inconclusive", reason="Candidate redetection incomplete: " + str(exc)[:500])
        verification = compare(originals, checked, finding["key"])
        scan_ids = list(dict.fromkeys(e["seq"] for table in (originals, checked) for e in table.values()))
        verification_id = store.record("repair_redetection", str(candidate["episode_version"]),
                                       verification, inputs=[*parents, *scan_ids])
        parents.append(verification_id)
        return finish(verification["status"], verification=verification, verification_version=verification_id)
