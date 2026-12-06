"""Import another agent's selected artifacts. Times are relative to the final episode."""
import json
from pathlib import Path
from .native import duration, frames, item, filehash


def load_manifest(store,path):
    doc=json.loads(path.read_text())
    episodes=[]
    for episode in doc["episodes"]:
        number=str(episode["episode"])
        movie=(path.parent/episode["media"]).resolve()
        end=duration(movie)
        raw=episode.get("segments") or [dict(id="episode-"+number,start=0,end=end)]
        eid=store.record("external_episode",number,dict(media=str(movie),sha256=filehash(movie),
                         segments=raw))
        segments=[]
        for i,s in enumerate(raw):
            if (i==0 and s["start"]!=0 or i and abs(s["start"]-raw[i-1]["end"])>.001
                    or s["end"]<=s["start"]):
                raise ValueError("Segment timestamps must partition the episode")
            sid=str(s["id"])
            def textrow(role,text):
                seq=store.record("external_"+role,number+"/"+sid,text,inputs=[eid])
                return item(f"external-{seq}",role,seq,text=text)
            inputs=[]
            for n,attachment in enumerate(s.get("attachments",[])):
                media=(path.parent/attachment["media"]).resolve()
                role=attachment["role"]
                if role not in ("reference_image","first_frame","last_frame","keyframe","grid","attachment"):
                    raise ValueError("Unknown attachment role")
                seq=store.record("external_attachment",f"{number}/{sid}/{n}",dict(media=str(media),
                                 role=role,sha256=filehash(media)),inputs=[eid])
                inputs.append(item(f"{sid}-attachment-{n+1}",role,seq,image=media,brief=attachment.get("brief","")))
            segments.append(dict(id=sid,episode=number,scene=s.get("scene"),entities=s.get("entities",[]),
                start=s["start"],end=s["end"],clip=eid,source=[textrow("source",s["source"])] if s.get("source") else [],
                board=textrow("storyboard",s.get("storyboard")),request=textrow("submitted_prompt",s.get("submitted_prompt")),
                images=inputs,frames=[]))
        if abs(segments[-1]["end"]-end)>.25:
            raise ValueError("Segment timings do not cover measured media duration")
        index=0
        for i,(t,media) in enumerate(frames(movie,store.path.parent/"diagnostic_frames")):
            while index+1<len(segments) and t>=segments[index]["end"]:
                index+=1
            s=segments[index]
            s["frames"].append(item(f"e{number}-f{i:05}","output_frame",eid,image=media,segment=s["id"],
                                    seconds=t,offset=t-s["start"],clip=eid))
        episodes.append(segments)
    return episodes
