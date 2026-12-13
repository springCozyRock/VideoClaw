"""Generate MovieAgent stories and score each verified export as soon as it is ready."""
import ast
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import movieagent_msvbench as m

OUT, LOG = m.OUT, m.OUT/"logs"
STORIES = sorted(p.stem for p in (m.DATA/"script").glob("[0-9][0-9].json"))
BASE = m.FLASH_PROVIDER.parents[2]
CPU = {"physical_plausibility", "physical_interaction_accuracy", "visual_attribute_consistency"}
HEAVY = {"camera_control", "vqa", "story_video_consistency", "background_consistency"}


def run(args, log, env=None):
    with (LOG/log).open("a") as output:
        return subprocess.call(args, cwd=m.ROOT, env=env, stdout=output, stderr=subprocess.STDOUT)


def generate(story, repair=False):
    dest = OUT/"MovieAgent"/story
    if not (dest/"first_start.json").exists():
        m.save(dest/"first_start.json", {"started_at":time.time()})
    if repair:
        rc = run([sys.executable, str(Path(__file__).with_name("movieagent_repair.py")), story],
                 f"repair_{story}.log")
        if rc:
            return rc
    return run([sys.executable, m.__file__, "generate", "--story", story], f"generate_{story}.log")


def score(story, metric, device):
    dest = OUT/"MovieAgent"/story
    env = dict(os.environ, CUDA_VISIBLE_DEVICES=device, MSVBENCH_CAMERA_MAX_FRAMES="32",
               HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", OMP_NUM_THREADS="2",
               OPENBLAS_NUM_THREADS="2", TMPDIR=str(OUT/"tmp"))
    args = ["bash",str(m.SCORE),"--method","MovieAgent","--story",story,"--metric",metric,
            "--videos",str(dest/"evaluation_shots"),"--output-root",str(OUT/"scores_canonical"),
            "--prompt",str(m.DATA/"prompt"/f"{story}.txt"),"--script",str(m.DATA/"script"/f"{story}.json"),
            "--camera",str(m.DATA/"camera"/f"{story}.txt"),"--characters",str(m.DATA/"characters"/story)]
    if metric == "state_shift_persistence":
        args += ["--complete-movie",str(dest/"final.mp4")]
    return run(args,f"score_{story}_{metric}.log",env)


def available_cards():
    p = subprocess.run(["nvidia-smi","--query-gpu=index,memory.free,utilization.gpu",
                        "--format=csv,noheader,nounits"],capture_output=True,text=True)
    return sorted((tuple(map(int,l.split(","))) for l in p.stdout.splitlines()), key=lambda row:-row[1]) if p.returncode==0 else []


def main():
    sys.path.insert(0,str(BASE))
    import generation_metrics as economics
    economics.ROOT = OUT
    LOG.mkdir(exist_ok=True)
    (OUT/"tmp").mkdir(exist_ok=True)
    for s in STORIES:
        r=OUT/"MovieAgent"/s
        r.mkdir(parents=True,exist_ok=True)
        m.prepare(s,r)
    m.fixed(OUT/"settings.json",dict(stories=STORIES, generation_workers=2, scoring_workers=2,
            rate_card=str(BASE/"cost_summary.py"), scope="generation only; costs estimated in USD"))
    link=OUT/"generation"
    if not link.exists():
        link.symlink_to("MovieAgent",target_is_directory=True)
    tree=ast.parse((m.ROOT/"scripts/run_msvbench.py").read_text())
    registry=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign)
                  and any(getattr(t,"id",None)=="REGISTRY" for t in n.targets))
    metrics=list(dict.fromkeys(["visual_attribute_consistency","dover",*registry]))
    assert len(metrics)==19
    retry_validated = sys.argv[1:] == ["--retry-validated"]
    repair = retry_validated or sys.argv[1:] == ["--repair"]
    ledger=OUT/("queue_revalidated.json" if retry_validated else "queue_repair.json" if repair else "queue_canonical.json")
    previous=m.read(ledger) if ledger.exists() else {}
    completed=previous.get("generation",{})
    scored=previous.get("evaluation",{})
    live_gen, live_score={},{}
    order=["22",*[s for s in STORIES if s!="22"]]
    if repair:
        attempted=m.read(OUT/"queue_canonical.json")["generation"]
        order=sorted((s for s in STORIES if attempted.get(s)==1 and s!="09"),
                     key=lambda s:len(m.read(OUT/"MovieAgent"/s/"config.json")["shots"]))
        if retry_validated:
            failed=m.read(OUT/"queue_repair.json")["generation"]
            order=[s for s in order if failed.get(s)==1 and (OUT/"MovieAgent"/s/"plan_repair/applied.json").exists()]
    with ThreadPoolExecutor(2) as generators, ThreadPoolExecutor(2) as evaluators:
        while True:
            for s,f in list(live_gen.items()):
                if f.done():
                    completed[s]=f.result()
                    del live_gen[s]
            for k,(f,dev) in list(live_score.items()):
                if f.done():
                    rc=f.result()
                    p=OUT/"scores_canonical"/"MovieAgent"/k/"status.json"
                    scored[k]=dict(exit=rc,status=m.read(p)["status"] if p.exists() else "NO_RESULT")
                    del live_score[k]
            room=shutil.disk_usage(OUT).free>1024**3
            for s in order:
                if not room or len(live_gen)>=2:break
                if s not in completed and s not in live_gen:
                    live_gen[s]=generators.submit(generate,s,repair)
            ready=[s for s in order if completed.get(s)==0 and (OUT/"MovieAgent"/s/"export.json").is_file()]
            if room and ready and len(live_score)<2:
                cards=available_cards()
                for metric in metrics:
                    for s in ready:
                        k=f"{s}/{metric}"
                        if k in scored or k in live_score or len(live_score)>=2:continue
                        busy={dev for _,dev in live_score.values()}
                        dev="-1" if metric in CPU else next((str(i) for i,free,util in cards if str(i) not in busy
                              and util<50 and free>=(36 if metric in HEAVY else 12)*1024),None)
                        if dev is not None:
                            live_score[k]=(evaluators.submit(score,s,metric,dev),dev)
            done=len(completed)==len(order) and len(scored)==len(ready)*len(metrics)
            m.save(ledger,dict(updated=time.time(),generation=completed,evaluation=scored,
                generating=list(live_gen),evaluating=list(live_score),ready=ready,
                disk_free=shutil.disk_usage(OUT).free,queue_finished=done))
            try:
                if (not repair or m.read(OUT/"queue_canonical.json").get("queue_finished")) and (
                    not retry_validated or m.read(OUT/"queue_repair.json").get("queue_finished")):
                    economics.main()
            except (OSError,ValueError,KeyError,subprocess.SubprocessError) as exc:
                print("Metrics refresh:",type(exc).__name__,str(exc)[:140],flush=True)
            if done:return
            time.sleep(10)


if __name__=="__main__":
    OUT.mkdir(parents=True,exist_ok=True)
    lock_name={"--repair":"queue_repair.lock","--retry-validated":"queue_revalidated.lock"}.get(
        sys.argv[1] if len(sys.argv)>1 else "", "queue_canonical.lock")
    with (OUT/lock_name).open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        main()
