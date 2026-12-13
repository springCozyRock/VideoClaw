"""Diagnose one finding, render a private candidate, and rerun episode detectors."""
import argparse
import json
from pathlib import Path

from longvideoharness import Harness
from longvideoharness.repair.episode_loop import close_loop


def loop_main():
    from longvideoharness.repair.attribution.provider import judge_object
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

