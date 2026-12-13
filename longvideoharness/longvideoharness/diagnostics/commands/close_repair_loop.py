"""Diagnose one finding, render a private candidate, and rerun episode detectors."""
import argparse
import json
from pathlib import Path

from longvideoharness import Harness
from longvideoharness.diagnostics.detection.native import read_episode
from longvideoharness.diagnostics.detection.scanner import VERSION, jobs, run_job


def close_loop(store, episode, finding_id, judge, *, max_segments=1, image_model=None, render_candidate=None):
    """Run a version-bound diagnosis, scoped repair and blind detector regression."""
    import fcntl
    from longvideoharness.diagnostics.detection.protocol import GROUPS, require_episode_finding
    from longvideoharness.diagnostics.diagnosis.root_cause import diagnose
    from longvideoharness.diagnostics.repair.targeted import plan
    from longvideoharness.diagnostics.verification.redetect import compare, scan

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
        return store.get(store.record("repair_loop_report", f"{episode}/{finding_id}", payload, inputs=parents))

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
        proposal = plan(store, finding, diagnosis, max_segments, image_model, judge)
        parents.append(proposal["seq"])
        strategy = proposal["data"]["result"]["strategy"]
        receipt.update(repair=strategy, plan_version=proposal["seq"])
        if strategy["action"] != "repair":
            return finish("blocked", reason=strategy["reason"])
        originals = scan(store, segments, judge)
        if render_candidate is None:
            from longvideoharness.diagnostics.repair.trial import run as render_candidate
        try:
            candidate = render_candidate(store, episode, proposal["seq"], "B",
                dict(image_it2i_model=image_model,session_id="lvh_targeted_repair"), candidate_only=True)
        except ValueError as exc:
            return finish("blocked", reason=str(exc))
        receipt["candidate"] = candidate
        parents.append(candidate["episode_version"])
        from longvideoharness.diagnostics.detection.native import filehash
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


def loop_main():
    from longvideoharness.diagnostics.diagnosis.provider import judge_object
    parser = argparse.ArgumentParser(description="Diagnose, render a private candidate and rerun episode detectors.")
    parser.add_argument("--close-loop", action="store_true")
    parser.add_argument("session", type=Path)
    parser.add_argument("--episode-version", type=int, required=True)
    identity = parser.add_mutually_exclusive_group(required=True)
    identity.add_argument("--finding", type=int, help="Registered diagnostic finding event")
    identity.add_argument("--problem-id", help="Problem Instance ID from this session’s detection report")
    parser.add_argument("--max-segments", type=int, default=1)
    parser.add_argument("--image-model", help="Enable bound-reference editing with this image model")
    args = parser.parse_args()
    store = Harness(args.session.resolve())
    fid = args.finding or store.latest("diagnostic_finding", args.problem_id)
    if fid is None:
        parser.error("Problem Instance is not registered in this session")
    result = close_loop(store, args.episode_version, fid, judge_object,
                        max_segments=args.max_segments, image_model=args.image_model)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["data"]["status"] not in ("verified", "false_positive"):
        raise SystemExit(1)

