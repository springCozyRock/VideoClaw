"""Scan one session and write diagnosis JSON."""
import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from longvideoharness import Harness
from longvideoharness.diagnostics.commands.write_report_json import atomic, merge_problems
from longvideoharness.diagnostics.detection.native import read_episode
from longvideoharness.diagnostics.detection.protocol import CARDS, MODEL, DISABLED, AUXILIARY
from longvideoharness.diagnostics.detection.scanner import VERSION, jobs, run_job


def scan_main():
    parser = argparse.ArgumentParser()
    parser.add_argument("session",type=Path)
    parser.add_argument("--media-root",type=Path,default=Path.cwd())
    parser.add_argument("--replay",type=Path)
    parser.add_argument("--manifest",type=Path,help="Normalized artifact list from another agent")
    parser.add_argument("--workers",type=int,default=3)
    parser.add_argument("--groups",nargs="+")
    parser.add_argument("--plan",action="store_true")
    parser.add_argument("--watch",action="store_true")
    parser.add_argument("--investigate",action="store_true",help="Independently review findings and propose grounded strategies")
    parser.add_argument("--audit-clean",type=int,default=0,metavar="N",help="Blindly rescan up to N previously clear windows")
    args = parser.parse_args()
    if args.audit_clean<0: parser.error("--audit-clean must be nonnegative")
    if args.replay:
        from longvideoharness.replay import replay
        replay(args.replay,args.session,args.media_root)
    if not args.manifest and not (args.session/"events.sqlite").exists():
        parser.error("Existing session required")
    store = Harness(args.session)
    def scan(_event=None):
        with store.connect() as db:
            ends = list(db.execute("SELECT max(seq) FROM events WHERE kind='episode_video' GROUP BY key ORDER BY CAST(key AS INTEGER)"))
        if args.manifest:
            from longvideoharness.diagnostics.detection.manifest import load_manifest
            episodes = load_manifest(store,args.manifest)
        elif not ends:
            raise ValueError("No episode_video")
        else:
            episodes = [read_episode(store,e[0],args.media_root) for e in ends]
        available = list(jobs(episodes, include_auxiliary=bool(set(args.groups or ()) & AUXILIARY.keys())))
        tasks = [j for j in available if not args.groups or j["group"] in args.groups]
        if args.groups and set(args.groups)-{j["group"] for j in tasks}:
            raise ValueError("Unknown or unavailable requested group")
        planned = {code for j in available for code in j["cards"]}
        report = dict(protocol=VERSION,model=MODEL,disabled=DISABLED,
            absent={c:"not_applicable: required artifact collection absent" for c in sorted(CARDS.keys()-planned)},
            frames=sum(len(s["frames"]) for ep in episodes for s in ep),jobs=len(tasks),
            counts=dict(Counter(j["group"] for j in tasks)),scans=[],errors=[],problem_instances=[])
        if args.plan:
            print(json.dumps(report,ensure_ascii=False),flush=True)
            return
        from longvideoharness.diagnostics.diagnosis.provider import judge_object as judge
        from longvideoharness.diagnostics.detection.registry import register_findings
        output = args.session/("diagnosis"+("-"+"-".join(args.groups) if args.groups else "")+".json")
        problem_positions = {}
        completed=[]
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            future = {pool.submit(run_job,store,j,judge):j for j in tasks}
            for f in as_completed(future):
                j = future[f]
                try:
                    scan_event = f.result()
                    merge_problems(report["problem_instances"], problem_positions, scan_event["data"]["problem_instances"])
                    completed.append((j,scan_event["seq"]))
                    report["scans"].append(dict(seq=scan_event["seq"],group=j["group"],scope=j["scope"],finding_ids=register_findings(store,scan_event),
                                                results=scan_event["data"]["results"]))
                except Exception as exc:
                    report["errors"].append(dict(group=j["group"],scope=j["scope"],error=str(exc)[:600]))
                atomic(output,report)
        if args.audit_clean:
            from longvideoharness.diagnostics.detection.negative_audit import audit
            report["negative_audit"]=audit(store,completed,args.audit_clean,judge)
            for audit_row in report["negative_audit"]:
                merge_problems(report["problem_instances"], problem_positions, audit_row["problem_instances"])
        if args.investigate:
            from longvideoharness.diagnostics.diagnosis.investigation import inspect_finding
            ids={i for scan in report["scans"] for i in scan["finding_ids"]}
            ids.update(i for scan in report.get("negative_audit",[]) for i in scan["candidate_findings"])
            report["attributions"]=[]
            for fid in sorted(ids):
                try:
                    e=inspect_finding(store,fid,episodes,judge)
                    report["attributions"].append(dict(finding=fid,seq=e["seq"],**e["data"]["result"]))
                except Exception as exc:
                    report["errors"].append(dict(finding=fid,error=str(exc)[:600]))
                atomic(output,report)
        report["uncertain_counts"] = dict(Counter(
            row["uncertainty_kind"] for scan in report["scans"] for row in scan["results"]
            if row.get("uncertainty_kind")))
        atomic(output,report)
        print(output,len(report["scans"]),len(report["errors"]),flush=True)
        if report["errors"]:
            raise SystemExit(1)
    if args.watch:
        store.subscribe("diagnostics-v1",scan,kinds=["episode_video"],start="beginning").run()
    else:
        scan()
