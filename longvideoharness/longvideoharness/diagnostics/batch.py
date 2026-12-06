"""Run full-coverage discovery and finding-level upstream attribution for a frozen film manifest."""
import argparse
import json
import os
import re
import sys
import time
from collections import Counter,defaultdict
from concurrent.futures import ThreadPoolExecutor,as_completed
from pathlib import Path

from .. import Harness
from ..replay import replay
from .native import digest,filehash,read_episode
from .protocol import MODEL,CARDS
from .scanner import VERSION,jobs,run_job,unique,present,groups_of
from .provider import judge
from .investigation import register_findings

TRACE = """你是制作诊断员。每条已发现的现象均需独立追溯，保留现象，即使根因不确定。
请仅使用真实上游证据。比较参考附件、分镜原文、实际提交文本和成片。区分可直接核实的冲突与因果推测；
不要把属性首次被描述误认为故事明确改变属性，不要仅因观察到的镜头左右变化而推断换机位或布景错误。
缺证据则 status=unresolved。最早上游偏差给出证据id，无可确认上游偏差则填null。
输出精简JSON {"traces":[{"finding":整数,"status":"proposed或unresolved","facts":[{"id":"证据id","fact":"直接事实"}],
"earliest_id":null,"hypothesis":"候选原因或缺少什么证据","alternative":"竞争解释或限制","test":"可区分原因的单变量检查"}]}。
必须覆盖所有finding；事实使用原始编号，不能引用图序号。不要宣布假设已验证。"""


def save(path,data):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2))
    os.replace(tmp,path)


def batch_trace(store,events,segments):
    rows=unique([r for f in events for r in f["data"]["evidence"]])
    segids={r["segment"] for r in rows if "segment" in r}
    other={r["id"] for r in rows}
    for s in segments:
        artifacts=[*s["source"],s["board"],*s["images"],s["request"]]
        if s["id"] in segids or any(r["id"] in other for r in artifacts):
            rows.extend(artifacts)
    rows=unique(rows)
    specs=[dict(finding=e["seq"],dimension=e["data"]["dimension"],observation=e["data"]["finding"]) for e in events]
    sig=digest([TRACE,MODEL,specs,rows])
    prev=store.latest("diagnostic_batch_trace",sig)
    if prev:return store.get(prev)["data"]["traces"]
    meta,images=present(rows)
    prompt=TRACE+"\n发现："+json.dumps(specs,ensure_ascii=False)+"\n实际证据："+meta
    ids={r["id"] for r in rows}
    for attempt in range(2):
        try:
            rr=judge(prompt,images)["traces"]
            if sorted(r["finding"] for r in rr)!=sorted(e["seq"] for e in events):
                raise ValueError("incomplete finding ids")
            for r in rr:
                facts=r["facts"]
                if (r["status"] not in ("proposed","unresolved") or not r.get("hypothesis") or
                    r.get("earliest_id") not in ids|{None} or not isinstance(facts,list)
                    or (r["status"]=="proposed" and (not facts or not r.get("test")))
                    or any(f.get("id") not in ids or not f.get("fact") for f in facts)):
                    raise ValueError("unverified attribution")
            break
        except (ValueError,KeyError,TypeError,RuntimeError) as exc:
            if attempt or "DataInspectionFailed" in str(exc):
                if len(events)>1 and "DataInspectionFailed" not in str(exc):
                    return [r for e in events for r in batch_trace(store,[e],segments)]
                rr=[dict(finding=e["seq"],status="unresolved",facts=[],earliest_id=None,
                         hypothesis="未获得可核验的上游判读",reason=type(exc).__name__+": "+str(exc)[:240]) for e in events]
                break
            prompt+="\n请逐项校验finding编号和证据id，使用合法JSON。"
    store.record("diagnostic_batch_trace",sig,dict(model=MODEL,traces=rr,evidence_index=[
        {k:r[k] for k in ("id","seq","role","segment","seconds","sha256") if k in r} for r in rows]),
        inputs=list(dict.fromkeys([*[e["seq"] for e in events],*[r["seq"] for r in rows]])))
    return rr


def run_case(case,source,expected,session,out,workers):
    out.mkdir(parents=True,exist_ok=True)
    log=dict(case=case,session=str(session),phase="prepare",sha256=expected,scans_done=0,traces_done=0)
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
    def discover(j):
        for attempt in range(2):
            try:return run_job(store,j,judge)
            except (ValueError,KeyError,TypeError,RuntimeError) as exc:
                if not attempt:continue
                if not any(x in str(exc).lower() for x in ("json","citation","dimension","status","finding","evidence","reason","tag","expecting","format","rate","timeout","throttl","400","upload","invalid","limit","429")):raise
                # Keep failed assessments visible and distinct from a clean scan.
                return {"seq":None,"data":{"group":j["group"],"scope":j["scope"],"results":[dict(
                    dimension=k,status="insufficient_evidence",reason="scan_error: "+type(exc).__name__+" "+str(exc)[:180],findings=[]) for k in j["cards"]]}}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures={pool.submit(discover,j):j for j in tasks}
        for f in as_completed(futures):
            e=f.result()
            fids=register_findings(store,e) if e["seq"] else []
            findings.update(fids)
            scans.append(dict(group=e["data"]["group"],scope=e["data"]["scope"],seq=e["seq"],results=e["data"]["results"],finding_ids=fids))
            log.update(scans_done=len(scans),findings=len(findings))
            progress()
    missing=set(CARDS)-{r["dimension"] for s in scans for r in s["results"]}
    save(out/"discovery.json",dict(absent={k:"not_applicable" for k in sorted(missing)},scans=scans))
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


def main():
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
            if d["phase"]=="complete" and d["sha256"]==row["sha256"]:return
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

if __name__=="__main__":
    main()
