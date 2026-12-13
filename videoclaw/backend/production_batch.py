"""Benchmark generation from verified upstream cases. Does not import benchmark judges."""
import argparse
import asyncio
import collections
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from config import settings, project_dashscope_key
from benchmark_case import DEFAULT, ROOT, BACKEND
from core.benchmark_inputs import verified_case, load, digest, import_msv, episode_timing
from core.production_media import save_record, usable_video
from core.production import MODELS


class SelectionRequired(Exception):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


def credentials():
    from config import Config, settings
    settings.DASHSCOPE_API_KEY = project_dashscope_key()
    if not settings.DASHSCOPE_API_KEY:
        raise RuntimeError("Project DashScope key not configured")
    Config.DASHSCOPE_API_KEY = settings.DASHSCOPE_API_KEY
    os.environ["DASHSCOPE_API_KEY"] = settings.DASHSCOPE_API_KEY


def verify_movie(path):
    report=subprocess.check_output(["ffprobe","-v","error","-show_entries","stream=codec_type:format=duration",
                                    "-of","json",str(path)],text=True)
    metadata=json.loads(report)
    duration=float(metadata["format"]["duration"])
    if duration<=0 or not any(s["codec_type"]=="video" for s in metadata["streams"]):
        raise ValueError("Missing video stream")
    subprocess.run(["ffmpeg","-nostdin","-v","error","-xerror","-i",str(path),"-map","0:v:0","-f","null","-"],check=True)
    return duration


async def generate(args,key,folder):
    from core.agents.script_agent import ScriptWriterAgent
    from core.agents.character_agent import CharacterDesignerAgent
    from core.agents.storyboard_agent import StoryboardAgent
    from core.agents.reference_agent import ReferenceGeneratorAgent
    from core.agents.video_agent import VideoDirectorAgent
    from core.agents.editor_agent import VideoEditorAgent
    entry,canonical,request,intervention=verified_case(DEFAULT,key)
    sid="bench_"+hashlib.sha256(str(folder.resolve()).encode()).hexdigest()[:20]
    models=dict(video_model=args.model,video_generation_mode="segment",enable_concurrency=False)
    if getattr(args, "production_check", False):
        if os.environ.get("LONGVIDEOHARNESS_ROOT"):
            raise ValueError("Run standalone production checks with LONGVIDEOHARNESS_ROOT unset")
        models["production_gate"] = str(folder.resolve())
    start = folder / "inputs.json"
    saved = load(start) if start.exists() else None
    override = getattr(args, "llm_model", None)
    if saved is None:
        models = settings.request_model_defaults() | models
        models["llm_model"] = override or settings.LLM_MODEL
    elif "llm_model" in saved["overrides"]:
        models = saved["overrides"] | models
        models["llm_model"] = override or saved["overrides"]["llm_model"]
    elif override and override != saved["raw_request"].get("llm_model"):
        raise ValueError("请选择新输出目录以更改已固定的实验 LLM")
    data=dict(request) | models | episode_timing(canonical) | {"session_id":sid,"_cache_production_steps":True,"image_budget_fallback":"best_available"}
    data["non_graphic"] = entry["benchmark"] == "directorbench"
    evidence=dict(case=entry,raw_request=request,overrides=models,session_id=sid,
                  frozen_files={p.name:digest(p) for p in (DEFAULT/"inputs"/key).glob("*.json")})
    if saved is not None and saved!=evidence:
        raise RuntimeError("Frozen run contract has changed")
    save_record(start,evidence)
    video_folder = BACKEND / "code/result/video" / sid
    started_video = video_folder.is_dir() and any(video_folder.glob("seg_*"))
    # Pin policy once per case; paid video inputs already submitted keep their original contract.
    rollout_file = folder / "production_settings.json"
    data["msv_shot_cast"] = getattr(args, "msv_shot_cast", True) and saved is None
    if rollout_file.exists():
        data["msv_shot_cast"] = load(rollout_file).get("msv_shot_cast", False)
        data["non_graphic"] = load(rollout_file)["non_graphic"]
    else:
        data["non_graphic"] = data["non_graphic"] and not started_video
    save_record(rollout_file,dict(non_graphic=data["non_graphic"],msv_shot_cast=data["msv_shot_cast"],segment_workers=1,case_workers=args.case_workers,
                                  legacy_storyboard=(folder/"storyboard.json").exists() and not any(
                                      "spoken_line" in shot for ep in load(folder/"storyboard.json")["episodes"]
                                      for seg in ep["segments"] for shot in seg["shots"])))
    artifacts={}
    stages=[("script_generation",ScriptWriterAgent),("character_design",CharacterDesignerAgent),
            ("storyboard",StoryboardAgent),("reference_generation",ReferenceGeneratorAgent),
            ("video_generation",VideoDirectorAgent),("post_production",VideoEditorAgent)]
    for stage,Agent in stages:
        snapshot=folder/(stage+".json")
        if snapshot.exists():
            saved = load(snapshot)
            if stage == "video_generation":
                missing = [clip for clip in saved.get("clips",[]) if not usable_video(clip.get("selected"))]
                if missing:
                    for clip in missing:
                        clip.update(status="waiting", missing_video=clip.get("selected"), selected="")
                    save_record(folder/(stage+".review.json"), saved)
                    raise SelectionRequired("video_generation: cached clip unavailable; restore or explicitly regenerate it")
            if stage != "reference_generation" or not data["non_graphic"] or saved.get("non_graphic_checked"):
                artifacts[stage]=saved
                continue
        save_record(folder/"status.json",dict(state="running",case=key,stage=stage,updated=now()))
        agent=Agent()
        print(now(),key,stage,flush=True)
        def progress(phase,message,percent=None,data=None):
            save_record(folder/"progress.json",dict(stage=stage,phase=phase,message=message,updated=now()))
        agent.set_progress_callback(progress)
        iv=None
        if stage=="script_generation" and intervention:
            script=import_msv(intervention["modifications"]["modified_script"],canonical)
            for look in script["asset_catalog"].values():
                for ref in look.get("source_refs", []):
                    source = Path(ref["path"])
                    target = BACKEND / "code/result/image" / sid / "sources" / (ref["sha256"] + source.suffix)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
                    ref["path"] = str(target)
            iv={"modified_script":script}
        response=await agent.process(dict(data,_session_meta=data,_session_artifacts=artifacts),iv)
        if not response.get("stage_completed"):
            save_record(folder/(stage+".review.json"),response["payload"])
            raise SelectionRequired(f"{stage}: manual selection required")
        artifact=response["payload"]
        if stage=="storyboard" and entry["benchmark"]=="msvbench":
            markers=[re.findall(r"\[MSVBench shot (\d+)\]",shot["source_text"]) for ep in artifact["episodes"]
                     for seg in ep["segments"] for shot in seg["shots"]]
            if markers!=[[f"{i:03d}"] for i in range(1,len(canonical["shots"])+1)]:
                raise ValueError("MSVBench published shot order changed")
        artifacts[stage]=artifact
        save_record(snapshot,artifact)
    outputs=artifacts["post_production"]["final_videos"]
    finals=[]
    for video in outputs:
        path=Path(video["path"]).resolve()
        manifest = Path(video["manifest"]).resolve()
        episode = next(e for e in artifacts["storyboard"]["episodes"] if e["episode_number"] == video["episode"])
        planned = episode["segments"]
        cuts = load(manifest)["clips"]
        if [c["segment_id"] for c in cuts] != [s["segment_id"] for s in planned]:
            raise ValueError("成片采用的片段与分镜顺序不一致")
        duration = verify_movie(path)
        expected = sum(s["total_duration"] for s in planned)
        if abs(duration - expected) > max(1, len(planned) * 0.25):
            raise ValueError(f"成片时长 {duration:.2f} 秒与计划 {expected} 秒不匹配")
        finals.append(dict(path=str(path),manifest=str(manifest),duration=duration,expected_duration=expected))
    if not finals:
        raise ValueError("No final film")
    save_record(folder/"status.json",dict(state="complete",finals=finals,updated=now()))


def monitor(out, bench):
    expected = sum(c["benchmark"] == bench for c in load(DEFAULT / "manifest.json")["cases"])
    while True:
        counts = collections.Counter()
        active = []
        finished_seconds = []
        for p in sorted((out / bench).glob("*/status.json")):
            state = load(p)
            counts[state["state"]] += 1
            if state["state"] == "complete":
                for film in state["finals"]:
                    if not Path(film["path"]).is_file():
                        active.append(dict(case=p.parent.name, error="成片文件丢失"))
                    finished_seconds.append(film["duration"])
            else:
                progress = p.with_name("progress.json")
                active.append(dict(case=p.parent.name, status=state, progress=load(progress) if progress.exists() else None))
        lock = (out / (bench + ".lock")).open("a")
        import fcntl
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            worker_alive = False
        except BlockingIOError:
            worker_alive = True
        finally:
            lock.close()
        record = dict(time=now(), expected=expected, counts=counts, worker_alive=worker_alive, active=active,
                      finished_seconds=sum(finished_seconds), free_gib=round(shutil.disk_usage(out).free / 2**30, 2))
        with (out / (bench + ".health.jsonl")).open("a") as log:
            print(json.dumps(record, ensure_ascii=False), file=log)
        if counts["complete"] == expected and not active:
            return
        time.sleep(900)


def supervise(out, bench, llm_model=None, *, selected=(), model="wan3.0-video", workers=1):
    """Resume after a recoverable stop. The production worker owns the serial lock."""
    import fcntl
    import sys
    scope = set(selected) or {p.parent.name for p in (out / bench).glob("*/status.json")}
    if not scope:
        raise ValueError("No existing cases to supervise; specify --case")
    expected = len(scope)
    statefile = out / (bench + ".recovery.json")
    while True:
        with (out / (bench + ".lock")).open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                idle = True
            except BlockingIOError:
                idle = False
        if idle:
            cases = {p.parent.name:load(p) for p in (out / bench).glob("*/status.json") if p.parent.name in scope}
            complete = sum(s["state"] == "complete" for s in cases.values())
            if complete == expected:
                save_record(statefile, dict(state="complete",updated=now(),complete=complete))
                return
            errors = []
            unresolved = []
            transient = ("timed out","timeout","rate increased","throttl","429","nameresolutionerror","temporary failure in name resolution","failed to resolve","needs recovery")
            for name, case_state in cases.items():
                if case_state["state"] in ("needs_review", "provider_rejected"):
                    unresolved.append(f"{name}: {case_state['state']}")
                if case_state["state"] != "blocked":
                    continue
                error = case_state.get("error","").lower()
                errors.append(error)
                folder = out / bench / name
                invalid_shots = error in ("'shots'", "'keyframes'", "'panels'", "'visual_plan'")
                recoverable_schema = invalid_shots and (folder/"character_design.json").exists() and not (folder/"storyboard.json").exists()
                if not recoverable_schema and not any(t in error for t in transient):
                    unresolved.append(error)
            uncertain = []
            for name,state in cases.items():
                if state["state"] == "complete":
                    continue
                evidence = out / bench / name / "inputs.json"
                if evidence.exists():
                    folder = BACKEND / "code/result/video" / load(evidence)["session_id"]
                    for receipt in folder.glob("*.pending"):
                        try:
                            entry = load(receipt)
                        except (OSError, ValueError):
                            entry = None
                        if not isinstance(entry,dict) or not (entry.get("task_id") or entry.get("state")=="rendered"):
                            uncertain.append(str(receipt))
            previous = load(statefile) if statefile.exists() else {}
            attempt = previous.get("attempt",0)
            if uncertain or unresolved or attempt >= 2:
                save_record(statefile,dict(state="needs_attention",complete=complete,attempt=attempt,
                                          updated=now(),errors=errors+unresolved,video_receipts=uncertain))
                return
            else:
                save_record(statefile,dict(state="resuming",complete=complete,attempt=attempt+1,updated=now()))
                with (out / (bench + ".log")).open("a") as log:
                    subprocess.run([sys.executable,"-u",str(Path(__file__).resolve()),bench,"--out",str(out),"--model",model,"--case-workers",str(workers),"--recover-only",
                                    *[arg for name in sorted(scope) for arg in ("--case",name)],
                                    *(["--llm-model",llm_model] if llm_model else [])],
                                   cwd=BACKEND,stdout=log,stderr=subprocess.STDOUT)
        time.sleep(900)


def run_case(args,case):
    folder=args.out/args.benchmark/case["key"]
    folder.mkdir(parents=True,exist_ok=True)
    status = folder / "status.json"
    if status.exists():
        previous = load(status)
        if previous["state"] == "needs_review" and getattr(args, "recover_only", False):
            return
        if previous["state"] == "complete" and not all(usable_video(v["path"]) for v in previous.get("finals",[])):
            save_record(status,dict(previous,state="needs_review",updated=now(),error="Cached final video unavailable"))
            return
        if previous["state"] in ("complete", "provider_rejected"):
            return
        if "datainspectionfailed" in previous.get("error","").lower():
            save_record(status,dict(previous,state="provider_rejected",case=case["key"],updated=now()))
            return
    try:
        asyncio.run(generate(args,case["key"],folder))
    except SelectionRequired as exc:
        save_record(folder/"status.json",dict(state="needs_review",case=case["key"],updated=now(),error=str(exc)))
        print(now(), case["key"], exc, flush=True)
    except Exception as exc:
        if "datainspectionfailed" in str(exc).lower():
            save_record(status,dict(state="provider_rejected",case=case["key"],updated=now(),error=str(exc)))
            print(now(), case["key"], "provider rejected this input", flush=True)
            return
        import traceback
        traceback.print_exc()
        save_record(folder/"status.json",dict(state="blocked",updated=now(),error=str(exc)))
        # Stop systemic failures before submitting further paid cases.
        raise

def run_batch(args,cases):
    from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
    from multiprocessing import get_context
    from itertools import islice
    if args.case_workers == 1:
        for case in cases:
            run_case(args,case)
        return
    # Linux workers inherit the parent's batch flock, including while draining in-flight work.
    queue = iter(cases)
    with ProcessPoolExecutor(max_workers=args.case_workers,mp_context=get_context("fork")) as pool:
        pending = {pool.submit(run_case,args,case) for case in islice(queue,args.case_workers)}
        while pending:
            done,pending = wait(pending,return_when=FIRST_COMPLETED)
            for future in done:
                future.result()
            pending.update(pool.submit(run_case,args,case) for case in islice(queue,len(done)))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("benchmark",choices=("directorbench","msvbench"))
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--llm-model", help="Override text LLM for a new run")
    parser.add_argument("--model",choices=MODELS,default="wan3.0-video")
    parser.add_argument("--production-check", action="store_true", help="Check native artifacts before handoff; allow one quality retry per artifact")
    parser.add_argument("--monitor",action="store_true",help="Read serial job status and verify output presence every 15 minutes")
    parser.add_argument("--wait-for-worker",action="store_true",help="Wait until the current serial worker exits naturally before continuing unfinished cases")
    parser.add_argument("--case", action="append", default=[], help="Limit execution to the specified case keys (repeatable)")
    parser.add_argument("--recover-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--supervise",action="store_true",help="Recover unattended serial jobs after transient failures")
    parser.add_argument("--case-workers",type=int,choices=(1,2,3),default=3,help="Maximum concurrent benchmark cases; each case renders segments serially")
    args=parser.parse_args()
    if args.production_check and args.supervise:
        parser.error("Use the same production-check command to resume this experiment")
    args.out=args.out.resolve()
    args.out.mkdir(parents=True,exist_ok=True)
    os.chdir(BACKEND)
    cases = [c for c in load(DEFAULT/"manifest.json")["cases"] if c["benchmark"]==args.benchmark]
    if set(args.case) - {c["key"] for c in cases}:
        parser.error("Unknown case for this benchmark")
    if args.case:
        cases = [c for c in cases if c["key"] in args.case]
    if args.supervise:
        return supervise(args.out,args.benchmark,args.llm_model,selected=args.case,model=args.model,workers=args.case_workers)
    if args.monitor:
        return monitor(args.out, args.benchmark)
    credentials()
    import fcntl
    lock=(args.out/(args.benchmark+".lock")).open("a")
    fcntl.flock(lock, fcntl.LOCK_EX if args.wait_for_worker else fcntl.LOCK_EX | fcntl.LOCK_NB)
    run_batch(args,cases)



if __name__=="__main__":
    main()
