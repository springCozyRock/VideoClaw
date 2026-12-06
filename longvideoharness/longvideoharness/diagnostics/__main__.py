"""Run from VideoClaw backend with the repository's longvideoharness package on PYTHONPATH."""
import argparse
import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .. import Harness
from .native import read_episode
from .protocol import CARDS, MODEL
from .scanner import VERSION, jobs, run_job


def atomic(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2))
    os.replace(tmp,path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("session",type=Path)
    parser.add_argument("--media-root",type=Path,default=Path.cwd())
    parser.add_argument("--replay",type=Path)
    parser.add_argument("--manifest",type=Path,help="Normalized artifact list from another agent")
    parser.add_argument("--workers",type=int,default=3)
    parser.add_argument("--groups",nargs="+")
    parser.add_argument("--plan",action="store_true")
    parser.add_argument("--watch",action="store_true")
    args = parser.parse_args()
    if args.replay:
        from ..replay import replay
        replay(args.replay,args.session,args.media_root)
    if not args.manifest and not (args.session/"events.sqlite").exists():
        parser.error("Existing session required")
    store = Harness(args.session)
    def scan(_event=None):
        with store.connect() as db:
            ends = list(db.execute("SELECT max(seq) FROM events WHERE kind='episode_video' GROUP BY key ORDER BY CAST(key AS INTEGER)"))
        if args.manifest:
            from .manifest import load_manifest
            episodes = load_manifest(store,args.manifest)
        elif not ends:
            raise ValueError("No episode_video")
        else:
            episodes = [read_episode(store,e[0],args.media_root) for e in ends]
        available = list(jobs(episodes))
        tasks = [j for j in available if not args.groups or j["group"] in args.groups]
        if args.groups and set(args.groups)-{j["group"] for j in tasks}:
            raise ValueError("Unknown or unavailable requested group")
        planned = {code for j in available for code in j["cards"]}
        report = dict(protocol=VERSION,model=MODEL,
            absent={c:"not_applicable: required artifact collection absent" for c in sorted(CARDS.keys()-planned)},
            frames=sum(len(s["frames"]) for ep in episodes for s in ep),jobs=len(tasks),
            counts=dict(Counter(j["group"] for j in tasks)),scans=[],errors=[])
        if args.plan:
            print(json.dumps(report,ensure_ascii=False),flush=True)
            return
        from .provider import judge
        from .investigation import register_findings
        output = args.session/("diagnosis"+("-"+"-".join(args.groups) if args.groups else "")+".json")
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            future = {pool.submit(run_job,store,j,judge):j for j in tasks}
            for f in as_completed(future):
                j = future[f]
                try:
                    scan_event = f.result()
                    report["scans"].append(dict(seq=scan_event["seq"],group=j["group"],scope=j["scope"],finding_ids=register_findings(store,scan_event),
                                                results=scan_event["data"]["results"]))
                except Exception as exc:
                    report["errors"].append(dict(group=j["group"],scope=j["scope"],error=str(exc)[:600]))
                atomic(output,report)
        print(output,len(report["scans"]),len(report["errors"]),flush=True)
        if report["errors"]:
            raise SystemExit(1)
    if args.watch:
        store.subscribe("diagnostics-v1",scan,kinds=["episode_video"],start="beginning").run()
    else:
        scan()


if __name__=="__main__":
    main()
