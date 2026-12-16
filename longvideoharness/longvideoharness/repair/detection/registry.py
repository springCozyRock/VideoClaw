from longvideoharness.repair.detection.native import digest
from longvideoharness.repair.detection.protocol import finding_in_scope
from longvideoharness.repair.detection.scanner import unique

def register_findings(store,event):
    """Merge exact duplicate evidence/tags; keep each distinct source version."""
    d = event["data"]
    lookup = {row["id"]:row for row in d["items"]}
    ids = []
    grouped = {}
    problems = {p["problem_id"]:p for p in d.get("problem_instances", [])}
    for result in d["results"]:
        for f in result["findings"]:
            if not finding_in_scope(result["dimension"], f):
                continue
            cited = unique([lookup[e["id"]] for e in f["evidence"]])
            problem = problems.get(f.get("problem_id"))
            if problem:
                key = problem["problem_id"]
            else:
                key = digest([d["protocol"],d["model"],result["dimension"],f["tag"],f["subject"],
                              sorted((r["id"],r.get("sha256"),r["seq"]) for r in cited),
                              sorted((e["id"],e["start_s"],e["end_s"]) for e in f["evidence"] if "episode_end_s" in e)])
            current = store.latest("diagnostic_finding",key)
            if current is None:
                current = store.record("diagnostic_finding",key,
                    dict(dimension=result["dimension"],finding=f,evidence=cited,group=d["group"],
                         **{k:d[k] for k in ("prompt_id","artefact","input_context") if k in d},
                         **({"problem_instance":problem} if problem else {})),
                    inputs=[event["seq"]])
            if problem:
                # An overlapping label is insufficient: the version, subject,
                # cited locations and both sides of the discrepancy must agree.
                places = sorted(digest({k:v for k,v in loc.items() if k != "location_id"})
                                for loc in problem["localization"])
                identity = digest([problem["artifact_version_id"], places,
                                   *(" ".join(problem[k].casefold().split())
                                     for k in ("subject", "expected", "observed"))])
                if identity in grouped:
                    primary = grouped[identity]
                    if primary != current:
                        key = digest([primary, current])
                        if not store.latest("diagnostic_duplicate", key):
                            store.record("diagnostic_duplicate", key, dict(primary=primary, related=current),
                                         inputs=[primary, current])
                    continue
                grouped[identity] = current
            ids.append(current)
    return ids
