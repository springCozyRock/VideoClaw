"""Review the nearest edit in a recorded Adaptive episode."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from core.production_media import review_json
from longvideoharness import Harness
from longvideoharness.adapters.videoclaw import VideoClaw
from longvideoharness.adaptive import fingerprint
from longvideoharness.learning import attribute, observe_cut

PROTOCOL = "reference-cut-v1"


def review(adapter, episode, seconds, scene, look, model, decision=None):
    current = adapter.at_time(episode,seconds)
    near_start = seconds-current["start"] <= current["end"]-seconds
    boundary = current["start"] if near_start else current["end"]
    left = adapter.at_time(episode,boundary-.001)
    right = adapter.at_time(episode,boundary+.001)
    store = adapter.store
    note = store.latest("note",f"anticipation/{scene}/{look}")
    if note is None or not store.get(note)["data"]["summary"]:
        raise ValueError("No grounded anticipation for this scene and look")
    clips = [left["clip"],right["clip"]]
    requests = [left["request"],right["request"]]
    key = fingerprint([clips,note,model,PROTOCOL])
    review_seq = store.latest("cut_review",key)
    if review_seq is None:
        directory = store.path.parent/"cut_frames"/key
        directory.mkdir(parents=True,exist_ok=True)
        frames = []
        for index,side in enumerate((left,right)):
            span = side["end"]-side["start"]
            offsets = [min(t,span*.45) for t in (.18,.65,1.6)]
            times = [span-t for t in reversed(offsets)] if index==0 else offsets
            for i,t in enumerate(times):
                file = directory/f"{index}-{i}.jpg"
                subprocess.run(["ffmpeg","-v","error","-nostdin","-y","-ss",str(t),"-i",side["media"],
                                "-frames:v","1","-vf","scale=768:-2",str(file)],check=True)
                frames.append(dict(clip=side["clip"],time=t,media=str(file),sha256=sha256(file.read_bytes()).hexdigest()))
        def judge(samples,quote):
            prompt = ("Six frames straddle an edit in one room, three from each side. Evaluate the visible "
                      "object against the quoted source requirement. Distinguish material from a printed pattern. "
                      "Allow reversed angles. Evaluate layout only using relationships between the same visible "
                      "landmarks on both sides. Return a JSON object with four string fields. left and right each "
                      "take exactly match, conflict or unclear. layout takes consistent, changed or unclear. "
                      "observation describes the pixel evidence separately for each verdict. Source: "+quote)
            return review_json(prompt,[f["media"] for f in samples],dict(vlm_model=model,session_id=store.path.parent.name))
        review_seq = observe_cut(store,key,clips,frames,note,judge,model)
    evidence = store.get(review_seq)["data"]
    result = dict(boundary=boundary,requests=requests,review_seq=review_seq,review=evidence)
    if decision is not None and "conflict" in (evidence["left"],evidence["right"]):
        result["hypothesis"] = attribute(store,key,review_seq,requests,decision,look,note)
    return result


def main():
    from config import Config
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run",type=Path,help="Existing session directory containing events.sqlite")
    p.add_argument("--episode",type=int,default=1)
    p.add_argument("--seconds",type=float,required=True)
    p.add_argument("--scene",required=True)
    p.add_argument("--look",required=True)
    p.add_argument("--decision",type=int,help="Context decision with assessed candidate versions for attribution")
    p.add_argument("--model",default=Config.VLM_MODEL)
    args = p.parse_args()
    if not (args.run/"events.sqlite").is_file():
        p.error("Session database not found")
    adapter = VideoClaw(Harness(args.run),Path.cwd())
    print(json.dumps(review(adapter,args.episode,args.seconds,args.scene,args.look,args.model,args.decision),
                     ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
