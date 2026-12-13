"""Compare independently scanned artifact versions, keeping coverage gaps explicit."""
from collections import Counter
from ..detection.native import digest
from ..detection.scanner import jobs, run_job


def scope_key(task):
    group = task["group"]
    if group in ("V1","V2","V3"):
        segments = {r["segment"] for r in task["items"] if r.get("segment")}
        if len(segments) == 1:
            return group, next(iter(segments))
    return group, task["scope"]


def scan(store, segments, judge):
    scans = {}
    for task in jobs([segments]):
        key = scope_key(task)
        if key in scans:
            raise ValueError("Detector scope is ambiguous")
        scans[key] = run_job(store, task, judge)
    return scans


def signature(finding, items):
    # Coordinates are relative to the cited segment/window. Version IDs and episode offsets can change.
    locations = []
    for ref in finding["evidence"]:
        row = items[ref["id"]]
        locations.append([row.get("segment"),row["role"],ref.get("unit_id"),ref.get("quote"),
                          ref.get("region"),ref.get("start_s"),ref.get("end_s"),ref.get("observed")])
    return digest([finding["subject"],sorted(finding["attribution_tags"]),finding.get("expected"),
                   finding["observation"],finding.get("severity"),sorted(locations,key=repr)])


def compare(original, candidate, problem_id):
    new, persistent, gaps, baseline_ids = [], [], [], []
    target = "unverified"
    for key in sorted(original.keys() | candidate.keys()):
        before, after = original.get(key), candidate.get(key)
        if before:
            baseline_ids.extend(f.get("problem_id") for r in before["data"]["results"] for f in r["findings"])
        if not before or not after:
            gaps.append(dict(scope=key, reason="Cut or detector scope changed; coverage requires reconciliation."))
            continue
        same = before["seq"] == after["seq"]
        left, right = before["data"], after["data"]
        rows = {r["dimension"]:r for r in right["results"]}
        if set(rows) != {r["dimension"] for r in left["results"]}:
            gaps.append(dict(scope=key, reason="Different dimension coverage."))
            continue
        for prior in left["results"]:
            dim = prior["dimension"]
            current = rows[dim]
            old, fresh = prior["findings"], current["findings"]
            target_here = any(f.get("problem_id")==problem_id for f in old)
            where = dict(scope=key, dimension=dim)
            if same:
                if target_here:
                    target = "persistent"
                    persistent.append(problem_id)
                continue
            statuses = prior["status"], current["status"]
            if statuses == ("not_applicable", "not_applicable") and not target_here:
                # Both must reflect the same explicit structural exclusion.
                if prior.get("reason") == current.get("reason") == "所需产物或集数不适用":
                    continue
            if any(v not in ("detected","not_detected") for v in statuses):
                gaps.append(dict(where, reason="Insufficient comparable evidence.", statuses=statuses))
                continue
            left_items = {r["id"]:r for r in left["items"]}
            right_items = {r["id"]:r for r in right["items"]}
            old_counts = Counter(signature(f,left_items) for f in old)
            new_counts = Counter(signature(f,right_items) for f in fresh)
            for f in fresh:
                sig = signature(f,right_items)
                if old_counts[sig]:
                    old_counts[sig] -= 1
                elif any(set(f["attribution_tags"]) & set(o["attribution_tags"]) for o in old):
                    gaps.append(dict(where, finding=f["problem_id"], reason="Changed evidence for a similar defect."))
                else:
                    new.append(dict(where, finding=f["problem_id"]))
            if target_here:
                f = next(f for f in old if f.get("problem_id")==problem_id)
                if new_counts[signature(f,left_items)]:
                    target = "persistent"
                    persistent.append(problem_id)
                elif not any(set(f["attribution_tags"]) & set(n["attribution_tags"]) for n in fresh):
                    target = "resolved"
                else:
                    gaps.append(dict(where, reason="Original defect could still be present."))
    if problem_id not in baseline_ids:
        gaps.append(dict(reason="Original finding absent from baseline."))
    status = ("failed" if new or persistent else
              "verified" if target=="resolved" and not gaps else "inconclusive")
    return dict(status=status, target=target, new_problems=new, gaps=gaps,
                scans=[dict(scope=k, baseline=original[k]["seq"] if k in original else None,
                            candidate=candidate[k]["seq"] if k in candidate else None)
                       for k in sorted(original.keys() | candidate.keys())])
