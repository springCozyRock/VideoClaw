"""Summarize recorded video versions without calling a model or guessing a tariff."""

import argparse
import json
from collections import Counter
from math import isfinite
from pathlib import Path


def video_usage(clips, rate=None):
    """Count recorded artifacts once. Missing receipts and failed requests are not billable evidence."""
    if rate is not None and (not isfinite(rate) or rate < 0):
        raise ValueError("A video rate must be finite and non-negative")
    seconds = Counter()
    durations, missing = {}, set()
    candidates, accepted = set(), set()
    for clip in clips:
        audit = clip.get("production_check") or {}
        candidate = audit.get("candidate")
        if candidate:
            candidates.add(candidate)
            if candidate == audit.get("selected"):
                accepted.add(candidate)
        missing.update(clip.get("versions", []))
        if clip.get("selected"):
            missing.add(clip["selected"])
        for path, record in clip.get("records", {}).items():
            if path in durations:
                continue
            params = (record.get("params") or {}) if isinstance(record, dict) else {}
            duration = params.get("duration")
            if type(duration) not in (float, int) or not isfinite(duration) or duration <= 0:
                missing.add(path)
                continue
            durations[path] = duration
            seconds[params.get("model") or "unknown"] += duration
    total = sum(seconds.values())
    return dict(
        recorded_versions=len(durations),
        unknown_duration_versions=len(missing - durations.keys()),
        gate_retry_seconds=sum(durations.get(p, 0) for p in candidates),
        gate_rejected_seconds=sum(durations.get(p, 0) for p in candidates - accepted),
        requested_seconds=total,
        seconds_by_model=dict(seconds),
        gate_retries=len(candidates),
        gate_accepted=len(accepted),
        rate_per_second=rate,
        estimated_video_cost=None if rate is None else round(rate * total, 6),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path, help="Path to video_generation.json")
    parser.add_argument(
        "--rate-per-second",
        type=float,
        help="Optional uniform rate per requested video second, in your chosen currency",
    )
    args = parser.parse_args()
    clips = json.loads(args.artifact.read_text())["clips"]
    print(json.dumps(video_usage(clips, args.rate_per_second), indent=2))


if __name__ == "__main__":
    main()
