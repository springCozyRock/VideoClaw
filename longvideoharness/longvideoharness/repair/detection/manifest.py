"""Import another agent's selected artifacts. Times are relative to the final episode."""
import json
from pathlib import Path
from longvideoharness.repair.detection.media import timeline
from longvideoharness.repair.detection.references import reference_scope, use_job, selected_job
from longvideoharness.repair.detection.native import duration, frames, item, filehash


def script_episodes(store, path=None, *, version=None):
    """Text preflight is usable before any keyframe, storyboard or episode movie exists."""
    from .alignment import bind_script, bind_source
    if path:
        raw = json.loads(path.read_text(encoding="utf-8"))["episodes"]
    else:
        version = version or store.latest("script", "script")
        if not version:
            raise ValueError("Missing native script snapshot")
        raw = store.get(version)["data"]["episodes"]
    episodes = []
    seen = set()
    for entry in raw:
        number = str(entry["episode" if path else "episode_number"])
        text = entry.get("script" if path else "content")
        if number in seen or not isinstance(text, str) or not text.strip():
            raise ValueError("Each episode needs a unique number and a nonempty script")
        seen.add(number)
        if path:
            version = store.record("external_script", number, dict(content=text))
        segments = [dict(episode=number, source=[])]
        bind_script(segments,text,version)
        bind_source(store,segments,entry.get("source_text"))
        episodes.append(segments)
    return episodes


def load_manifest(store,path, *, require_video=True):
    doc=json.loads(path.read_text())
    episodes=[]
    for episode in doc["episodes"]:
        number=str(episode["episode"])
        if require_video:
            movie=(path.parent/episode["media"]).resolve()
            end=duration(movie)
            raw=episode.get("segments") or [dict(id="episode-"+number,start=0,end=end)]
            eid=store.record("external_episode",number,dict(media=str(movie),sha256=filehash(movie),
                             segments=raw))
            resolved = timeline(movie,store.path.parent/"diagnostic_media",eid)
        else:
            raw = episode.get("segments") or [dict(id="episode-"+number)]
            eid = store.record("external_inputs",number,dict(segments=raw))
            resolved = None
        assets = {}
        for asset in episode.get("selected_assets",[]):
            key = str(asset["id"])
            if key in assets:
                raise ValueError("Repeated selected asset id")
            media = (path.parent/asset["media"]).resolve()
            payload = dict(media=str(media),summary=asset.get("brief",""),sha256=filehash(media),native=asset)
            seq = store.record("external_asset",number+"/"+key,payload,inputs=[eid])
            assets[key] = selected_job(store.get(seq),path.parent)
        segments=[]
        for i,s in enumerate(raw):
            if require_video and (i==0 and s["start"]!=0 or i and abs(s["start"]-raw[i-1]["end"])>.001
                    or s["end"]<=s["start"]):
                raise ValueError("Segment timestamps must partition the episode")
            sid=str(s["id"])
            def textrow(role,text):
                seq=store.record("external_"+role,number+"/"+sid,text,inputs=[eid])
                return item(f"external-{seq}",role,seq,text=text,segment=sid,episode=number,scene=s.get("scene"))
            inputs=[]
            origins={}
            image_prompts={}
            for n,attachment in enumerate(s.get("attachments",[])):
                media=(path.parent/attachment["media"]).resolve()
                role=attachment["role"]
                if role not in ("reference_image","first_frame","last_frame","keyframe","grid","attachment"):
                    raise ValueError("Unknown attachment role")
                scope=reference_scope(role,attachment.get("brief"),metadata=attachment)
                seq=store.record("external_attachment",f"{number}/{sid}/{n}",dict(media=str(media),
                                 role=role,sha256=filehash(media),reference_scope=scope),inputs=[eid])
                inputs.append(item(f"{sid}-attachment-{n+1}",role,seq,image=media,brief=attachment.get("brief",""),request_image_number=n+1,
                                   segment=sid,episode=number,scene=s.get("scene"),reference_scope=scope))
                if isinstance(attachment.get("image_prompt"),str) and attachment["image_prompt"].strip():
                    uid = inputs[-1]["id"]
                    image_prompts[uid] = item(uid+"-image-prompt","image_prompt",seq,segment=sid,text=attachment["image_prompt"])
                origin_ids = attachment.get("source_asset_ids",[])
                origins[inputs[-1]["id"]] = [r for key in origin_ids for r in assets[key]["items"]
                                              if r["role"]=="selected_asset"]
            segments.append(dict(id=sid,episode=number,scene=s.get("scene"),entities=s.get("entities",[]),
                start=s.get("start"),end=s.get("end"),clip=eid,source=[textrow("source",s["source"])] if s.get("source") else [],
                board=textrow("storyboard",s.get("storyboard")),request=textrow("submitted_prompt",s.get("submitted_prompt")),
                images=inputs,frames=[],timeline=resolved,origins=origins,image_prompts=image_prompts))
            seg = segments[-1]
            seg["uses"] = [use_job(r,origins[r["id"]],[*seg["source"],seg["board"],seg["request"]])
                           for r in inputs]
        from longvideoharness.repair.detection.alignment import bind_script, bind_source, observed_cuts
        if episode.get("script"):
            script=store.record("external_script",number,dict(content=episode["script"]),inputs=[eid])
            bind_script(segments,episode["script"],script)
            bind_source(store,segments,episode.get("source_text"))
        segments[0]["selected_assets"] = list(assets.values())
        from .scheduler import job
        checks = []
        for segment in segments:
            if not segment["board"].get("text"):
                continue
            peers = [other["board"] for other in segments if other is not segment
                     and segment.get("scene") and segment["scene"] == other.get("scene")]
            bindings = [origin for origins in segment["origins"].values() for origin in origins]
            checks.append(job("S2", segment["id"], [segment["board"], *segment["source"],
                          *(dict(peer, role="neighbor_board") for peer in peers), *bindings]))
        segments[0]["board_checks"] = checks
        if not require_video:
            episodes.append(segments)
            continue
        cuts=observed_cuts(movie,resolved["cache"],resolved["sha256"])
        for segment in segments:
            segment["cuts"]=[t for t in cuts if segment["start"]+.12<t<segment["end"]-.12]
        if abs(segments[-1]["end"]-end)>.25:
            raise ValueError("Segment timings do not cover measured media duration")
        index=0
        for i,(t,media) in enumerate(frames(movie,store.path.parent/"diagnostic_frames")):
            while index+1<len(segments) and t>=segments[index]["end"]:
                index+=1
            s=segments[index]
            s["frames"].append(item(f"e{number}-f{i:05}","output_frame",eid,image=media,segment=s["id"],
                                    episode=number,scene=s.get("scene"),seconds=t,offset=t-s["start"],clip=eid))
        episodes.append(segments)
    return episodes
