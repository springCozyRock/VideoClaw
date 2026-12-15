"""Read-only review routing and paid-action replay, separate from Memory benchmarks."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from longvideoharness.repair.detection.protocol import AUXILIARY_NAMES, DIMENSION_NAMES, TAGS
from longvideoharness.repair.detection.triage import POLICY, lane, triage
from longvideoharness.repair.planning.daydreaming import change_veto, decide
from .history import STAGES, verify

# Only the finding and recheck rows, never the live database or its media.
SNAPSHOTS = {
    "story01-bed": "f3d0a5b6c4b78486a92373b0f4b871b01155f6b0dad9a5976f78b2f2f5656e85",
    "story01-position": "e03900d92f54bbec9dcc5079c6cef331d535fdd2addf3ad7d8b3ce49beb93abf",
    "story08-costume": "3c8e781f94cbf464a45279bcba3afd847874124f601319ae3098d036ee8d9d5a",
}


def frozen_events(root, case):
    path = (root / case["path"]).resolve(strict=True)
    for suffix in ("-wal", "-journal"):
        journal = path.with_name(path.name + suffix)
        if journal.exists() and journal.stat().st_size:
            raise ValueError("Only closed SQLite snapshots are supported")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        rows = db.execute("""SELECT seq,kind,data,inputs FROM events
                             WHERE kind IN ('diagnostic_finding','diagnostic_recheck')
                             ORDER BY seq""").fetchall()
    verify(json.dumps(rows, ensure_ascii=False).encode(),
           dict(id=case["id"], sha256=SNAPSHOTS[case["id"]]))
    return rows


def summarize(archives):
    totals, unsupported, high = Counter(), Counter(), Counter()
    aux, high_pairs = defaultdict(Counter), Counter()
    auxiliary_high, escalated = Counter(), Counter()
    routes, by_pair, per_case = defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    for name, rows in archives.items():
        findings, reviews = {}, {}
        for seq, kind, payload, inputs in rows:
            if kind == "diagnostic_finding":
                findings[seq] = json.loads(payload)
            else:
                parent = json.loads(inputs)[0]
                if parent not in findings:
                    raise ValueError(f"Unbound recheck {name}/{seq}")
                reviews[parent] = json.loads(payload)["review"]  # latest verdict per finding
        for seq, row in findings.items():
            code, finding = row["dimension"], row["finding"]
            # Pick the lane without consulting downstream verdict, impact or score.
            route = triage(code, finding)
            tags = finding.get("attribution_tags", [finding.get("tag")])
            verdict = reviews[seq]["verdict"] if seq in reviews else "not_rechecked"
            important = verdict == "confirmed" and reviews[seq].get("impact") == "high"
            if important:
                high[route] += 1
            totals[verdict] += 1
            per_case[name][verdict] += 1
            routes[route][verdict] += 1
            if route == "unsupported":
                reason = "outside_dimension_scope" if code not in TAGS and code not in AUXILIARY_NAMES else "tag_mismatch"
                unsupported[reason] += 1
            elif code in AUXILIARY_NAMES:
                aux[code][verdict] += 1
                if important:
                    auxiliary_high[code] += 1
            else:
                if route != triage(code, dict(finding, severity=None)):
                    escalated[verdict] += 1
                for tag in dict.fromkeys(tags):
                    by_pair[code, tag][verdict] += 1
                    if important:
                        high_pairs[code, tag] += 1
    catalog = [dict(dimension=code, name=DIMENSION_NAMES[code], tag=tag,
                    lane=lane(code, tag), history=by_pair[code, tag], high=high_pairs[code, tag])
               for code in sorted(TAGS) for tag in TAGS[code]]
    return dict(total=sum(totals.values()), verdicts=totals, by_case=per_case,
                routes=routes, high_confirmed=high, auxiliary=aux, unsupported=unsupported,
                auxiliary_high=auxiliary_high, severity_escalations=escalated,
                static_lanes=Counter(r["lane"] for r in catalog),
                catalog=catalog)


def repeated_change_probe(clip, check):
    """Counterfactual only: even granting a confirmed problem, may C repeat B's edit?"""
    before, after = (clip["records"][check[k]] for k in ("original", "candidate"))
    if (before["materials"] != after["materials"] or before["params"] != after["params"]
            or not after["submitted_prompt"].startswith(before["submitted_prompt"])):
        return None
    delta = after["submitted_prompt"][len(before["submitted_prompt"]):].strip()
    if not delta:
        return None
    fingerprint = hashlib.sha256(delta.encode()).hexdigest()
    return dict(proposal="repeat_B", veto=change_veto(fingerprint, (fingerprint,), third_draw=True))


def replay_native(clips):
    """Replay at observation time, before selection. The archive supplies the version,
    so this probe cannot independently establish whether a live version is stale.
    """
    result = []
    for clip in clips:
        check = clip["production_check"]
        versions = {}
        for label, key in (("A", "problems"), ("B", "candidate_problems")):
            if label == "B" and not check.get("candidate"):
                continue
            versions[label] = [decide(p, selected_version=p["artifact_version_id"])
                               for p in check[key]]
        native = clip["records"][check["original"]]
        probes = repeated_change_probe(clip, check) if "B" in versions else None
        result.append(dict(segment=native["segment_id"], decisions=versions,
                           previous_retry="B" in versions, hypothetical_third=probes,
                           selected_retry=bool(check.get("candidate") and check["candidate"] == clip["selected"])))
    return result


def run(root):
    manifest = json.loads(Path(__file__).with_name("cases.json").read_text())
    cases = {case["id"]: case for case in manifest["reviews"]}
    archives = {key: frozen_events(root, cases[key]) for key in SNAPSHOTS}
    case = next(c for c in manifest["productions"] if c["id"] == "msv01")
    files = {s: (root / case["path"] / f"{s}.json").read_bytes() for s in STAGES}
    verify(b"".join(files.values()), case)
    native = replay_native(json.loads(files["video_generation"])["clips"])
    return dict(policy=POLICY, mode="offline", history=summarize(archives), native=native)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiments", type=Path, default=Path("experiments"))
    print(json.dumps(run(parser.parse_args().experiments), ensure_ascii=False, indent=2))
