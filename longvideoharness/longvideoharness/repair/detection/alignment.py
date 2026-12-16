"""Lossless source inventory and explicitly labelled design / edit coordinates."""
import math
import re
from pathlib import Path
from longvideoharness.repair.detection.native import item


def bind_source(store, segments, text):
    """Only a separately supplied, episode-specific original can establish fidelity."""
    if isinstance(text, str) and text.strip():
        ep = str(segments[0]["episode"])
        seq = store.record("episode_source", ep, {"text": text})
        segments[0]["original_source"] = item(f"ep{ep}-original", "original_source", seq,
                                              text=text, episode=segments[0]["episode"])


def bind_script(segments, content, seq):
    if not isinstance(content,str) or not content.strip():
        return
    inventory=[]
    for m in re.finditer(r"[^\r\n]+",content):
        quote=m.group().strip()
        if not quote:
            continue
        # Each entry retains verbatim source, including material omitted by every storyboard.
        offset=m.start()+m.group().index(quote)
        matches=[]
        for s in segments:
            for r in s["source"]:
                text=r.get("text")
                if isinstance(text,str) and text.strip() and (text.strip() in quote or quote in text):
                    matches.append(s["id"])
                    break
        inventory.append(item(f"ep{segments[0]['episode']}-script-{offset}","script_span",seq,
                              text=quote,char_start=offset,char_end=offset+len(quote),
                              matched_segments=matches,episode=segments[0]["episode"]))
    segments[0]["script_inventory"]=inventory


def unit_ranges(s):
    rows=s["board"].get("text")
    if not isinstance(rows,list) or not rows:
        return []
    try:
        durations=[float(r["duration"]) for r in rows]
    except (KeyError,TypeError,ValueError):
        return []
    if not all(math.isfinite(x) and x>0 for x in durations):
        return []
    scale=(s["end"]-s["start"])/sum(durations)
    units=[]
    t=s["start"]
    for i,(row,duration) in enumerate(zip(rows,durations)):
        end=t+duration*scale if i<len(rows)-1 else s["end"]
        units.append(dict(unit=row.get("unit_id",i+1),index=i,start=t,end=end,shot=row))
        t=end
    return units


def focus(s, units):
    if not units:
        return [*s["source"],s["board"]]
    selected={str(u["unit"]) for u in units}
    sources=[r for r in s["source"] if str(r.get("unit","")) in selected]
    board=dict(s["board"],text=[u["shot"] for u in units],segment=s["id"],
               timing="design_estimate",units=[{k:u[k] for k in ("unit","start","end")} for u in units])
    return [*(sources or s["source"]),board]


def assigned_units(k,units):
    brief=k.get("brief")
    ids=set()
    if isinstance(brief,dict):
        shot=brief.get("shot") or {}
        ids.add(str(brief.get("unit_id") or shot.get("unit_id","")))
        ids.update(str(p.get("unit_id","")) for p in brief.get("panels",[]) if isinstance(p,dict))
    chosen=[u for u in units if str(u["unit"]) in ids]
    if not chosen and k["role"] in ("first_frame","last_frame") and units:
        chosen=[units[0] if k["role"]=="first_frame" else units[-1]]
    return chosen


def frame_context(s,k,units):
    return focus(s,assigned_units(k,units))


def add_native_script(store, episode, segments):
    from longvideoharness.repair.detection.native import ancestors
    script=next((e for e in ancestors(store,episode["seq"]) if e["kind"]=="script"),None)
    if not script:
        # A standalone script is usable only when the session has one unambiguous version.
        with store.connect() as db:
            ids=[r[0] for r in db.execute("SELECT seq FROM events WHERE kind='script' AND seq<=?",(episode["seq"],))]
        if len(ids)==1:
            script=store.get(ids[0])
    if script:
        ep=next((e for e in script["data"].get("episodes",[]) if str(e.get("episode_number"))==episode["key"]),{})
        bind_script(segments,ep.get("content"),script["seq"])
        bind_source(store,segments,ep.get("source_text"))


def observed_cuts(movie, cache, version):
    import json, os, subprocess, tempfile
    root=Path(cache)
    root.mkdir(parents=True,exist_ok=True)
    path=root/(version+"-scene-v1.json")
    if not path.is_file():
        proc=subprocess.run(["ffmpeg","-nostdin","-hide_banner","-i",str(movie),"-an","-vf",
            "setpts=PTS-STARTPTS,scale=160:-2,select='gt(scene,0.35)',showinfo","-f","null","-"],
            capture_output=True,text=True,check=True)
        cuts=[float(t) for t in re.findall(r"\bn:\s*\d+\s+pts:\s*-?\d+\s+pts_time:\s*([.\deE+-]+)",proc.stderr)]
        with tempfile.NamedTemporaryFile(mode="w",dir=root,delete=False) as tmp:
            json.dump(cuts,tmp)
        os.replace(tmp.name,path)
    return json.loads(path.read_text())


def relevant_frames(images,units,active):
    if not active or not units:
        return images
    ids={str(u["unit"]) for u in active}
    matched=[]
    for k in images:
        if k["role"] in ("first_frame","last_frame","keyframe","grid"):
            assigned={str(u["unit"]) for u in assigned_units(k,units)}
            if assigned and not assigned.intersection(ids):
                continue
        matched.append(k)
    return matched


def region_detail(row,box,cache):
    """Preserve the original image and derive a bounded native-resolution inspection crop."""
    import os,tempfile
    from PIL import Image
    from longvideoharness.repair.detection.native import digest
    if not (isinstance(box,list) and len(box)==4 and all(type(v) in (float,int) for v in box)
            and 0<=box[0]<box[2]<=1 and 0<=box[1]<box[3]<=1):
        return None
    root=Path(cache)
    root.mkdir(parents=True,exist_ok=True)
    key=digest([row["sha256"],box])
    path=root/(key+".png")
    if not path.exists():
        with Image.open(row["image"]) as im:
            w,h=im.size
            bounds=(int(w*box[0]),int(h*box[1]),math.ceil(w*box[2]),math.ceil(h*box[3]))
            if min(bounds[2]-bounds[0],bounds[3]-bounds[1])<2: return None
            with tempfile.NamedTemporaryFile(dir=root,suffix=".png",delete=False) as out:
                im.crop(bounds).save(out,format="PNG")
        os.replace(out.name,path)
    return item(row["id"]+"-detail-"+key[:8],"evidence_detail",row["seq"],image=path,
                source_id=row["id"],region=box,segment=row.get("segment"))
