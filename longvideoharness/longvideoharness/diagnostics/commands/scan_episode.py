"""Scan one session and write diagnosis JSON."""
import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from longvideoharness import Harness
from longvideoharness.diagnostics.commands.write_report_json import atomic, merge_problems
from longvideoharness.repair.detection.native import read_episode
from longvideoharness.repair.detection.protocol import GROUPS, MODEL, DISABLED
from longvideoharness.repair.detection.protocol.catalog import ARTEFACTS, TARGETS, describe
from longvideoharness.repair.detection.scheduler import selection
from longvideoharness.repair.detection.scanner import VERSION, jobs, run_job


def scan_main():
    parser = argparse.ArgumentParser()
    parser.add_argument("session",type=Path,nargs="?")
    parser.add_argument("--list-prompts", action="store_true", help="List targets and contexts without loading a session")
    parser.add_argument("--artefacts", nargs="+", choices=tuple(ARTEFACTS))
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
    if args.list_prompts:
        print(json.dumps([describe(group) for group in TARGETS], ensure_ascii=False, indent=2))
        return
    if not args.session:
        parser.error("session is required for a scan")
    try:
        requested = selection(args.groups, args.artefacts)
    except ValueError as exc:
        parser.error(str(exc))
    scripts_only = requested <= {"T1", "T2"}
    if args.investigate and requested.intersection(("T1","T2")):
        parser.error("Episode attribution requires a media finding. Scan script groups separately.")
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
        if scripts_only:
            from longvideoharness.repair.detection.manifest import script_episodes
            episodes = script_episodes(store,args.manifest,version=_event["seq"] if _event else None)
        elif args.manifest:
            from longvideoharness.repair.detection.manifest import load_manifest
            needs_video = any(TARGETS[g] in ("shot_video","episode_video") for g in requested)
            episodes = load_manifest(store,args.manifest, require_video=needs_video or args.investigate)
        elif not ends:
            raise ValueError("No episode_video")
        else:
            episodes = [read_episode(store,e[0],args.media_root) for e in ends]
        tasks = list(jobs(episodes, groups=requested))
        counts = Counter(j["group"] for j in tasks)
        unavailable = sorted(requested - counts.keys())
        if not tasks or (args.groups and selection(args.groups) - counts.keys()):
            raise ValueError("Unavailable detection group(s) " + ", ".join(unavailable))
        planned = {code for j in tasks for code in j["cards"]}
        dimensions = {code for group in requested for code in GROUPS.get(group, ())}
        report = dict(protocol=VERSION,model=MODEL,disabled=DISABLED,unavailable_groups=unavailable,
            absent={c:"not_applicable: required artifact collection absent" for c in sorted(dimensions-planned)},
            frames=sum(len(s.get("frames", [])) for ep in episodes for s in ep),jobs=len(tasks),
            prompts=[describe(group) for group in TARGETS if group in requested],
            counts=dict(counts),scans=[],errors=[],problem_instances=[])
        if args.plan:
            print(json.dumps(report,ensure_ascii=False),flush=True)
            return
        from longvideoharness.repair.attribution.provider import judge_object as judge
        from longvideoharness.repair.detection.registry import register_findings
        labels = (args.groups or []) + (args.artefacts or [])
        output = args.session/("diagnosis"+("-"+"-".join(labels) if labels else "")+".json")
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
                    report["scans"].append(dict(seq=scan_event["seq"],group=j["group"],**describe(j["group"]),scope=j["scope"],finding_ids=register_findings(store,scan_event),
                                                results=scan_event["data"]["results"]))
                except Exception as exc:
                    report["errors"].append(dict(group=j["group"],scope=j["scope"],error=str(exc)[:600]))
                atomic(output,report)
        if args.audit_clean:
            from longvideoharness.repair.detection.negative_audit import audit
            report["negative_audit"]=audit(store,completed,args.audit_clean,judge)
            for audit_row in report["negative_audit"]:
                merge_problems(report["problem_instances"], problem_positions, audit_row["problem_instances"])
        if args.investigate:
            from longvideoharness.repair.attribution.investigation import inspect_finding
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
        stream = "diagnostics-v1"
        if args.groups or args.artefacts:
            stream += "-" + "-".join(sorted(requested))
        store.subscribe(stream,scan,kinds=["script" if scripts_only else "episode_video"],start="beginning").run()
    else:
        scan()
