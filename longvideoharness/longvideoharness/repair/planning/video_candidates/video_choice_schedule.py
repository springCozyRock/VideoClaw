"""Schedule background video alternatives for a confirmed clip defect."""
import json
from pathlib import Path

from longvideoharness.adapters.production import production_host
from longvideoharness.memory.l1_context.reference_selection import fingerprint
from longvideoharness.background_jobs import cue
from longvideoharness.repair.detection.native import filehash
from longvideoharness.repair.attribution.evidence import route, intervention_key
from longvideoharness.repair.planning.attempt_budget import policy, active_version
from longvideoharness.repair.verification.acceptance import accept
from .round_reservation import settle_round


def rank_videos(paths, criteria, store, *, boundary=None):
    from longvideoharness.repair.planning import video_candidates as api
    from longvideoharness.repair.verification.ranking import rank_videos as verify
    return verify(paths, criteria, store, api.judge, boundary=boundary)

def schedule_video_choices(memory, seg, clip, version, ticket, data, *, approved=None):
    if (not ticket and approved is None) or not data["video_model"].startswith("wan") or not clip.get("records",{}).get(clip["selected"]):
        return
    store=memory.store
    baseline=clip["selected"]
    native=clip["records"][baseline]
    mode = policy(store)
    sid = seg["segment_id"]
    history = max(1, len(set(clip.get("versions", ())) | set(clip.get("records", {}))))
    key=approved["key"] if approved else fingerprint([seg["segment_id"],version])
    clip["best3_video"]=dict(key=key,baseline=baseline)
    def repair(_):
        from longvideoharness.repair.planning import video_candidates as api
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
        paths=[baseline]
        winner=baseline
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
        # A single admission executes exactly one candidate. A failed B is never
        # permission to replay the same plan as C.
        def run_candidate(label):
            nonlocal winner
            if store.latest("best3_assembly",key): return
            rid=key+"-"+label
            path=str(Path(baseline).with_name(Path(baseline).stem+"_"+label+".mp4"))
            if approved:
                path=str(Path(baseline).with_name(Path(baseline).stem+"_film_"+key+".mp4"))
            plan_id,strategy,target=plans[0]
            action=strategy["action"]
            if action=="retry_original_once" and label!="B":
                return
            existing = store.latest("best3_video_render", rid)
            if not existing and mode == "on":
                from ...verification.cut_observation import submitted_request
                request_id = submitted_request(store, version)
                snapshot = store.latest("submitted_media_snapshot", str(request_id))
                actual_hashes = production_host().media_snapshot(native["params"])
                if actual_hashes is None or (actual_hashes or snapshot) and (
                        not snapshot or store.get(snapshot)["data"]["hashes"] != actual_hashes):
                    store.record("repair_stop", sid, dict(reason="attachment_version_changed"),
                                 inputs=[version,plan_id])
                    return
            if not existing and mode != "off":
                decision = route(store, sid, version, review, target, plan_id, strategy,
                                 mode=mode, history=history)
                if mode == "on" and not decision["videos"]:
                    return
            prompt=native["submitted_prompt"]
            candidate_board=seg
            if action=="repair":
                candidate_board,prompt=api.prepare_text(seg,native,strategy)
            params=native["params"]
            if action=="retry_original_once":
                original=api.original_request(store,version,native)
                if not original: return
                prompt,params=original["prompt"],original["params"]
            if not existing and action == "repair":
                params = api.prepare_media(store, plan_id, native, strategy, data, path)
                if params is None:
                    return
            dependency = [neighbor["segment"],neighbor["seq"]] if boundary else None
            command,fresh=api.reserve_round(store,key,rid,path,prompt,[version,review,plan_id],
                                        action=action,params=params,segment=sid, history=history,
                                        change=intervention_key(strategy), dependency=dependency,
                                        max_draws=2 if mode=="on" else 3, film=approved["film"] if approved else None,
                                        units=approved["units"] if approved else 1, limit=approved["limit"] if approved else 5)
            if command is None: return
            if fresh:
                if store.latest("best3_assembly",key):
                    from longvideoharness.repair.planning.attempt_budget import close
                    close(store, store.get(command)["data"]["reservation"], state="not_submitted")
                    return
                store.record("best3_round_request",rid,dict(prompt=prompt,params=params,action=action,board=candidate_board,strategy=strategy),inputs=[command])
                production_host().submit_video(memory, seg["segment_id"], command, prompt, path, params)
            else:
                saved=store.latest("best3_round_request",rid)
                request=store.get(saved or command)["data"]
                prompt=request["prompt"]
                params=request.get("params") or native["params"]
                if not production_host().usable_video(path):
                    receipt=api.accepted_round(store,command)
                    if receipt:
                        production_host().resume_video(json.loads(receipt["data"])["task_id"],path)
            if not production_host().usable_video(path): return  # an uncertain paid attempt is never submitted twice
            settle_round(store, command, path)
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
            ranking = accept(ranking, criteria, target, strict=mode=="on")
            verify = data.get("_verify_candidate")
            if verify and ranking.get("best") == "B" and not verify(path, store.get(stored)["data"]["record"]):
                ranking = dict(ranking, best="A", resolved=False, comparison_status="failed_redetection",
                               reason="Candidate failed independent redetection")
            with store.connect() as db:
                stale = (not active_version(db, sid, version)
                         or dependency and not active_version(db, *dependency))
            if stale or clip.get("selected") != baseline or store.latest("best3_assembly",key):
                ranking = dict(ranking, best="A", resolved=False, comparison_status="stale",
                               reason="Selection changed during comparison")
            winner=paths["ABC".index(ranking["best"])]
            from longvideoharness.repair.verification.outcome import record_comparison
            record_comparison(store, key, review=review, candidate=stored, plan=plan_id,
                              version=version, strategy=strategy, paths=paths, winner=winner,
                              criteria=criteria, target=target, ranking=ranking)
            if not ranking["resolved"]:
                store.record("repair_stop", sid, dict(reason="new_evidence_and_different_plan_required",
                             original=version, candidate=stored), inputs=[stored, plan_id])
        run_candidate("B")
        return dict(selected=winner)
    if approved:
        return repair(None)
    def launch(future):
        if not future.cancelled() and future.exception() is None and not store.latest("best3_assembly",key):
            cue(store,"video-choices",[key],repair)
    ticket[1].add_done_callback(launch)
