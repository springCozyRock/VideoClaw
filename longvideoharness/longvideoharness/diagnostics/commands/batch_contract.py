"""Discover and attribute findings for a frozen film contract."""
import argparse
import json
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from longvideoharness import Harness
from longvideoharness.diagnostics.commands.write_report_json import save
from longvideoharness.diagnostics.detection.native import filehash, read_episode
from longvideoharness.diagnostics.detection.protocol import MODEL, CARDS, DISABLED
from longvideoharness.diagnostics.detection.registry import register_findings
from longvideoharness.diagnostics.detection.scanner import VERSION, jobs, run_job, groups_of
from longvideoharness.diagnostics.diagnosis.provider import judge
from longvideoharness.replay import replay


def batch_trace(store,events,segments):
    from longvideoharness.diagnostics.diagnosis.investigation import inspect_finding
    result=[]
    for event in events:
        try:
            d=inspect_finding(store,event["seq"],[segments],judge)["data"]["result"]
        except (RuntimeError,ValueError,KeyError,TypeError) as exc:
            result.append(dict(finding=event["seq"],status="unresolved",facts=[],earliest_id=None,
                hypothesis="独立复核或归因未完成",reason=type(exc).__name__+": "+str(exc)[:200],
                strategy=dict(action="collect_evidence",reason="技术错误；保留原始候选")))
            continue
        result.append(dict(finding=event["seq"],status=d["status"],facts=d["facts"],
            earliest_id=(d.get("earliest") or {}).get("id"),hypothesis=d.get("hypothesis") or d["alternative"],
            alternative=d.get("alternative"),test=d.get("test"),review=d["review"],strategy=d["strategy"]))
    return result


def run_case(case,source,expected,session,out,workers):
    out.mkdir(parents=True,exist_ok=True)
    log=dict(protocol=VERSION,model=MODEL,case=case,session=str(session),phase="prepare",sha256=expected,scans_done=0,traces_done=0)
    def progress():
        log["updated"]=time.time()
        save(out/"progress.json",log)
    progress()
    if filehash(source)!=expected:raise ValueError("Source digest differs from contract")
    store=Harness(session)
    ep=store.latest("episode_video","1")
    if ep is None:raise ValueError("Missing episode in replay")
    native=store.get(ep)["data"]["native"]["path"]
    if filehash(Path(native))!=expected:raise ValueError("Replayed output differs from contracted film")
    segments=read_episode(store,ep,Path.cwd())
    tasks=list(jobs([segments]))
    log.update(phase="discovery",windows=len(tasks),frame_count=sum(len(s["frames"]) for s in segments))
    progress()
    scans=[]
    findings=set()
    problems={}
    def discover(j):
        for attempt in range(2):
            try:return run_job(store,j,judge)
            except (ValueError,KeyError,TypeError,RuntimeError) as exc:
                if not attempt:continue
                if not any(x in str(exc).lower() for x in ("json","citation","dimension","status","finding","evidence","reason","tag","expecting","format","rate","timeout","throttl","400","upload","invalid","limit","429")):raise
                # Keep failed assessments visible and distinct from a clean scan.
                return {"seq":None,"data":{"group":j["group"],"scope":j["scope"],"results":[dict(
                    dimension=k,status="uncertain",reason="scan_error: "+type(exc).__name__+" "+str(exc)[:180],findings=[]) for k in j["cards"]]}}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures={pool.submit(discover,j):j for j in tasks}
        for f in as_completed(futures):
            e=f.result()
            fids=register_findings(store,e) if e["seq"] else []
            findings.update(fids)
            problems.update((p["problem_id"],p) for p in e["data"].get("problem_instances",[]))
            scans.append(dict(group=e["data"]["group"],scope=e["data"]["scope"],seq=e["seq"],results=e["data"]["results"],finding_ids=fids))
            log.update(scans_done=len(scans),findings=len(findings))
            progress()
    missing=set(CARDS)-{r["dimension"] for s in scans for r in s["results"]}
    save(out/"discovery.json",dict(protocol=VERSION,model=MODEL,disabled=DISABLED,absent={k:"not_applicable" for k in sorted(missing)},scans=scans,problem_instances=list(problems.values())))
    buckets=defaultdict(list)
    for seq in sorted(findings):
        e=store.get(seq)
        # Share evidence for adjacent/jointly observed segments, never transfer predicted causes between findings.
        refs=e["data"]["evidence"]
        scope=tuple(sorted({r["segment"] for r in refs if r.get("segment")})) or tuple(sorted(r["seq"] for r in refs))
        buckets[scope].append(e)
    batches=[part for values in buckets.values() for part in groups_of(values,5)]
    log["phase"]="attribution"
    progress()
    traces=[]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures=[pool.submit(batch_trace,store,part,segments) for part in batches]
        for f in as_completed(futures):
            traces.extend(f.result())
            log["traces_done"]=len(traces)
            progress()
    assert {r["finding"] for r in traces}==findings
    detailed=[]
    for r in sorted(traces,key=lambda r:r["finding"]):
        d=store.get(r["finding"])["data"]
        detailed.append(dict(**r,dimension=d["dimension"],observation=d["finding"],
            locations=[{k:x[k] for k in ("id","role","segment","seconds","seq") if k in x} for x in d["evidence"]]))
    save(out/"attribution.json",detailed)
    log.update(phase="complete",outcomes=dict(Counter(r["status"] for r in traces)),
               errors=sum(1 for s in scans if not s["seq"]),unavailable=sum(
                   1 for s in scans for r in s["results"] if r.get("reason")=="provider_declined_input"))
    progress()


def batch_main():
    p=argparse.ArgumentParser()
    p.add_argument("contract",type=Path)
    p.add_argument("source_root",type=Path)
    p.add_argument("out",type=Path)
    p.add_argument("--reuse",type=Path)
    p.add_argument("--workers",type=int,default=4)
    p.add_argument("--case-workers",type=int,default=2)
    args=p.parse_args()
    contract=json.loads(args.contract.read_text())
    args.out.mkdir(parents=True,exist_ok=True)
    def one(case):
        if not re.fullmatch(r"\d+",case):raise ValueError("Invalid story id")
        key="msvbench_"+case
        output=args.out/key
        output.mkdir(exist_ok=True)
        row=contract["inputs"][case]
        done=output/"progress.json"
        if done.exists():
            d=json.loads(done.read_text())
            if d["phase"]=="complete" and d.get("protocol")==VERSION and d["sha256"]==row["sha256"]:return
        session=output/"session"
        candidate=args.reuse/key if args.reuse else None
        if candidate and (candidate/"events.sqlite").exists():
            h=Harness(candidate)
            idx=h.latest("episode_video","1")
            if idx and Path(h.get(idx)["data"]["native"]["path"]).resolve()==Path(row["source"]).resolve():
                session=candidate
        if session==output/"session":
            replay(args.source_root/key,session,Path.cwd())
        run_case(case,row["source"],row["sha256"],session,output,args.workers)
    failures={}
    with ThreadPoolExecutor(max_workers=args.case_workers) as pool:
        results={pool.submit(one,c):c for c in contract["stories"]}
        for f in as_completed(results):
            try:f.result()
            except Exception as exc:
                import traceback
                failures[results[f]]=traceback.format_exc()
            print(results[f],"failed" if results[f] in failures else "complete",flush=True)
    save(args.out/"exit.json",dict(cases=contract["stories"],failures=failures))
    if failures:sys.exit(1)
