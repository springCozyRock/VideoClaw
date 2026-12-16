"""Execute one versioned repair round on replayed, confirmed visual findings without changing the original cut."""
import argparse
import json
import secrets
from pathlib import Path

from longvideoharness.adapters.production import production_host
from longvideoharness.repair.planning.video_candidates import accepted_round, editable, prepare_text, prepare_media, reserve_round
from longvideoharness import Harness
from longvideoharness.repair.planning.video_candidates.round_reservation import settle_round
from longvideoharness.repair.attribution.evidence import intervention_key
from longvideoharness.repair.planning.attempt_budget import policy, snapshot
from longvideoharness.adapters.videoclaw import VideoClaw
from longvideoharness.memory.l1_context.reference_selection import fingerprint
from longvideoharness.repair.detection.native import read_episode, frames, filehash, contact_sheet
from longvideoharness.repair.detection.protocol import require_episode_finding
from longvideoharness.repair.attribution.provider import judge
from longvideoharness.repair.planning.plan import steps
from longvideoharness.repair.detection.scanner import pick


def compare(store, paths, affected, rules):
    from longvideoharness.repair.verification.comparison import compare as verify
    return verify(store, paths, affected, rules, judge)


def run(store,episode,trace,label,data, *, candidate_only=False):
    h=store.get(trace)
    if h["kind"]!="diagnostic_hypothesis": raise ValueError("Expected a diagnosis")
    finding = require_episode_finding(store.get(h["inputs"][0])["data"])
    result=h["data"]["result"]
    strategy=result["strategy"]
    if result["review"]["verdict"]!="confirmed" or strategy["action"]!="repair" or not editable(strategy,data):
        raise ValueError("No executable confirmed plan")
    output=store.path.parent/"repair_trials"/str(trace)
    output.mkdir(parents=True,exist_ok=True)
    trial_key=f"{trace}/{label}"
    old=store.latest("repair_trial_verdict",trial_key)
    if old and not candidate_only:
        previous=store.get(old)["data"]
        if previous.get("delivery")!="unclear" or previous.get("review_protocol")=="sheet-fallback-v1": return previous
    baseline=store.get(episode)
    segments=read_episode(store,episode,Path.cwd())
    source={s["id"]:s for s in segments}
    affected=set(strategy["affected_segments"])
    if not affected or not affected<=set(source): raise ValueError("Plan targets outside this episode")
    cited={r.get("segment") for r in finding["evidence"]}&set(source)
    paths={}
    work=[]
    for s in segments:
        sid=s["id"]
        if sid not in affected|cited: continue
        clip=store.get(s["clip"])["data"]["media"]
        paths[sid]=[clip,clip]
        if sid not in affected: continue
        rid=s["request"]["seq"]
        original=store.get(rid)["data"]
        params=original.get("params")
        if params is None:
            params={k:v for k,v in original.items() if k not in ("prompt","save_path")}
        native=dict(params=params,submitted_prompt=s["request"]["text"],segment_id=sid,
                    materials=[dict(id=r.get("brief",{}).get("look_id") if isinstance(r.get("brief"),dict) else None,
                                    selected=r.get("image")) for r in s["images"]])
        sub=dict(strategy,edits=[e for e in steps(strategy) if e["target"].get("segment")==sid])
        board_record=store.get(s["board"]["seq"])["data"]
        mode=board_record.get("generation_mode") or ("multiref2v" if
            all(r["role"] in ("reference_image","attachment") for r in s["images"]) else "keyframes")
        context=dict(segment_id=sid,shots=s["board"]["text"],generation_mode=mode)
        for edit in sub["edits"]:
            target=edit["target"]
            row=next((r for r in h["data"]["items"] if r["id"]==target["id"] and r["seq"]==target["seq"]),None)
            live=next((r for r in [s["board"],s["request"],*s["images"]] if r["id"]==target["id"] and r["seq"]==target["seq"]),None)
            if not row or not live or row.get("sha256")!=live.get("sha256"):
                raise ValueError("Plan does not address the replayed artifact version")
        board,prompt=prepare_text(context,native,sub)
        key=fingerprint([sid,s["clip"]])
        work.append((sid,native,sub,board,prompt,key,s["clip"]))
    events=[]
    replacements={}
    for sid,native,sub,board,prompt,key,version in work:
        dest=str((output/f"{sid}-{label}.mp4").resolve())
        rid = key+"-"+label
        params = native["params"]
        prior = store.latest("best3_video_render",rid)
        if not prior:
            if policy(store)=="on" and (label!="B" or snapshot(store,"video",sid,history=1).used>=2):
                raise ValueError("Third automatic draw requires new evidence and independent admission")
            params = prepare_media(store,trace,native,sub,data,dest)
            if params is None:
                raise ValueError("Reference edit failed visual acceptance; original preserved")
        command,fresh=reserve_round(store,key,rid,dest,prompt,[version,trace],params=params,segment=sid,
                                    change=intervention_key(sub),max_draws=2 if policy(store)=="on" else 3)
        if not command or store.get(command)["data"]["path"]!=dest:
            raise ValueError("Round already reserved or assembled")
        saved=store.latest("best3_round_request",key+"-"+label)
        if fresh:
            saved=store.record("best3_round_request",key+"-"+label,dict(params=params,prompt=prompt,board=board,
                strategy=sub,action="repair"),inputs=[command])
            production_host().submit_video(VideoClaw(store, Path.cwd()), sid, command, prompt, dest, params)
        elif not production_host().usable_video(dest):
            receipt=accepted_round(store,command)
            if not receipt: raise ValueError("Uncertain existing round; no duplicate submission")
            production_host().resume_video(json.loads(receipt["data"])["task_id"],dest)
        if not saved or not production_host().usable_video(dest): raise ValueError("Incomplete candidate")
        settle_round(store,command,dest)
        events.append(saved)
        paths[sid][1]=dest
        replacements[sid]=dict(request=saved, media=dest, sha256=filehash(dest))
    if candidate_only:
        from .candidate import assemble
        return assemble(store, episode, trace, segments, replacements, output)
    verdict=compare(store,paths,affected,{k:strategy[k] for k in ("fixed","prediction","falsifier")})
    verdict.update(review_protocol="sheet-fallback-v1",trace=trace,round=label,paths=paths,edits=steps(strategy),checksums={s:[filehash(p) for p in pair] for s,pair in paths.items()})
    store.record("repair_trial_verdict",trial_key,verdict,inputs=[trace,*events])
    return verdict


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session",type=Path)
    parser.add_argument("trace",type=int)
    parser.add_argument("--episode",default="1")
    parser.add_argument("--round",choices=("B","C"),default="B")
    parser.add_argument("--image-model",default="wan2.7-image")
    args=parser.parse_args()
    store=Harness(args.session.resolve())
    ep=store.latest("episode_video",args.episode)
    result=run(store,ep,args.trace,args.round,dict(image_it2i_model=args.image_model,session_id="lvh_repair_trial"))
    print(json.dumps(result,ensure_ascii=False))
