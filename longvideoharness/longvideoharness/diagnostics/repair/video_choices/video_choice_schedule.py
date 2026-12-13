"""Schedule background video alternatives for a confirmed clip defect."""
import json
from pathlib import Path

from longvideoharness.adaptive import fingerprint
from longvideoharness.cue_ahead import cue
from longvideoharness.diagnostics.detection.native import filehash
from longvideoharness.diagnostics.learning import experience as repair_experience
from longvideoharness.diagnostics.repair.plan import acceptance


def rank_videos(paths, criteria, store, *, boundary=None):
    from longvideoharness.diagnostics.repair import video_choices as api
    from longvideoharness.diagnostics.verification.ranking import rank_videos as verify
    return verify(paths, criteria, store, api.judge, boundary=boundary)

def schedule_video_choices(memory, seg, clip, version, ticket, data, *, approved=None):
    if (not ticket and approved is None) or not data["video_model"].startswith("wan") or not clip.get("records",{}).get(clip["selected"]):
        return
    store=memory.store
    baseline=clip["selected"]
    native=clip["records"][baseline]
    # Budget is per original video version, even when a later review is revised.
    key=approved["key"] if approved else fingerprint([seg["segment_id"],version])
    clip["best3_video"]=dict(key=key,baseline=baseline)
    def repair(_):
        from longvideoharness.diagnostics.repair import video_choices as api
        review=approved["review"] if approved else store.get(ticket[1].result())["data"]["review"]
        observed=store.get(review)["data"]
        failures={r["id"]:r for r in observed["results"] if r["status"]=="conflict"}
        boundary=approved.get("boundary") if approved else None
        if boundary:
            neighbor=boundary["neighbor"]
            if (boundary["finding"]["status"]!="supported" or
                    filehash(Path(neighbor["window"]["source"]))!=neighbor["sha256"]):
                return dict(selected=baseline)
            failures[approved["target"]["id"]]=dict(observation=boundary["finding"]["reason"])
        targets=[t for t in observed["targets"] if t["id"] in failures]
        if not targets: return dict(selected=baseline)
        from config import project_dashscope_key
        from core.harness_hooks import TracedClient, capture_repair_receipt
        from core.production_media import usable_video
        from models.video_client import VideoClient
        paths=[baseline]
        winner=baseline
        feedback=[failures[t["id"]]["observation"] for t in targets]
        plans=[]
        for t in ([] if approved else targets):
            plan_id,strategy=api.live_strategy(memory,seg,native,review,observed,t)
            if strategy.get("impact")=="low":
                continue
            if strategy["action"]=="retry_original_once" or (strategy["action"]=="repair" and api.editable(strategy,data)):
                plans.append((plan_id,strategy,t))
        # Act only on diagnosed changes. An unrelated prompt change cannot repair a wrong source image.
        impact_order={"high":0,"medium":1,"unknown":2}
        plans.sort(key=lambda p:(p[1]["action"]!="repair",impact_order.get(p[1].get("impact","unknown"),2)))
        if approved:
            plans=[(approved["plan"],approved["strategy"],approved["target"])]
        if not plans: return dict(selected=baseline)
        for label in (("B",) if approved else ("B","C")):
            if store.latest("best3_assembly",key): break
            rid=key+"-"+label
            path=str(Path(baseline).with_name(Path(baseline).stem+"_"+label+".mp4"))
            if approved:
                path=str(Path(baseline).with_name(Path(baseline).stem+"_film_"+key+".mp4"))
            plan_id,strategy,target=plans[0]
            action=strategy["action"]
            if action=="retry_original_once" and label!="B":
                break
            prompt=native["submitted_prompt"]
            candidate_board=seg
            if action=="repair":
                candidate_board,prompt=api.prepare_text(seg,native,strategy)
            params=native["params"]
            if action=="retry_original_once":
                original=api.original_request(store,version,native)
                if not original: break
                prompt,params=original["prompt"],original["params"]
            command,fresh=api.reserve_round(store,key,rid,path,prompt,[version,review,plan_id],
                                        action=action,params=params,film=approved["film"] if approved else None,
                                        units=approved["units"] if approved else 1, limit=approved["limit"] if approved else 5)
            if command is None: break
            if fresh:
                if action=="repair":
                    params=api.prepare_media(store,command,native,strategy,data,path)
                    if params is None: break
                if store.latest("best3_assembly",key): break
                store.record("best3_round_request",rid,dict(prompt=prompt,params=params,action=action,board=candidate_board,strategy=strategy),inputs=[command])
                client=TracedClient(VideoClient(dashscope_api_key=project_dashscope_key()),memory,seg["segment_id"],[command])
                with capture_repair_receipt(lambda _:None):
                    client.generate_video(prompt=prompt,save_path=path,**params)
            else:
                saved=store.latest("best3_round_request",rid)
                request=store.get(saved or command)["data"]
                prompt=request["prompt"]
                params=request.get("params") or native["params"]
                if not usable_video(path):
                    receipt=api.accepted_round(store,command)
                    if receipt:
                        client=VideoClient(dashscope_api_key=project_dashscope_key())
                        client.Dashscope_client.resume_video(json.loads(receipt["data"])["task_id"],path)
            if not usable_video(path): break  # an uncertain paid attempt is never submitted twice
            stored=store.latest("best3_video_candidate",rid)
            if stored is None:
                record=dict(native,storyboard_candidate=candidate_board,params=params,submitted_prompt=prompt,original_prompt=prompt,rewrite=None)
                if params.get("reference_image_paths")!=native["params"].get("reference_image_paths"):
                    before=native["params"]["reference_image_paths"]
                    after=params["reference_image_paths"]
                    record["materials"]=[dict(m,selected=after[i]) if i<len(before) and m.get("selected")==before[i]
                                         else m for i,m in enumerate(native.get("materials",[]))]
                receipt=api.accepted_round(store,command)
                parents=[receipt[0]] if receipt else [command]
                result=store.record("video_result",seg["segment_id"],dict(media=memory.media(path),native=record),inputs=parents)
                candidate=store.record("clip_version",memory.media(path),dict(media=memory.media(path),native=record),inputs=[result])
                stored=store.record("best3_video_candidate",rid,dict(path=path,record=record),inputs=[candidate])
            paths.append(path)
            criteria=observed["targets"]
            ranking=api.rank_videos(paths,criteria,store,**({"boundary":boundary} if boundary else {}))
            if approved and ranking.get("best")=="B":
                req="R"+str(criteria.index(target)+1)
                order=ranking.get("presentation_order",[])
                base_label="ABC"[order.index(0)] if 0 in order else ""
                if ranking.get("versions",{}).get(base_label,{}).get(req,{}).get("verdict")!="conflict":
                    ranking=dict(ranking,best="A",resolved=False,reason="Chosen target was not verified on original")
            winner=paths["ABC".index(ranking["best"])]
            diagnosis=store.get(plan_id)["data"].get("decision",{})
            sig=(diagnosis.get("experience") or {}).get("signature")
            experience=repair_experience.trial(sig,diagnosis,strategy,ranking,
                    "R"+str(criteria.index(target)+1),len(paths)-1)
            store.record("best3_video_rank",key,dict(experience=experience,paths=list(paths),winner=winner,criteria_ids=[t["id"] for t in criteria],ranking=ranking,acceptance=acceptance(strategy,winner,ranking["resolved"])),inputs=[review,stored])
            if ranking["resolved"]: break
            feedback=[ranking.get("reason","")]
            if action=="retry_original_once":
                # A repeated symptom is evidence of persistence, not an upstream diagnosis.
                # C may be used only if the new render supports a specific repair.
                samples=api.frames(Path(path),store.path.parent/"cue-frames")
                again=dict(observed,frames=[dict(id=f"candidate/{t:.3f}",image=str(p),sha256=filehash(p)) for t,p in samples])
                again["results"]=[dict(id=target["id"],observation=feedback[0],frame_ids=[r["id"] for r in again["frames"]])]
                next_id,next_plan=api.live_strategy(memory,seg,native,stored,again,target)
                if next_plan["action"]!="repair" or not api.editable(next_plan,data): break
                plans=[(next_id,next_plan,target)]
        return dict(selected=winner)
    if approved:
        return repair(None)
    def launch(future):
        if not future.cancelled() and future.exception() is None and not store.latest("best3_assembly",key):
            cue(store,"video-choices",[key],repair)
    ticket[1].add_done_callback(launch)
