"""VideoClaw Transcript adapter. Only ancestors of selected episode versions are exposed."""
import bisect
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path




def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def filehash(path):
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1048576), b""):
            h.update(block)
    return h.hexdigest()


def ancestors(store, seq):
    stack, seen = [seq], set()
    while stack:
        index = stack.pop()
        if index not in seen:
            seen.add(index)
            event = store.get(index)
            yield event
            stack.extend(reversed(event["inputs"]))


def item(uid, role, seq, *, text=None, image=None, **meta):
    row = dict(id=uid, role=role, seq=seq, **meta)
    if text is not None:
        row["text"] = text
    if image:
        row.update(image=str(image), sha256=filehash(image))
    return row


def frames(path, root):
    version = filehash(path)
    folder = root / version
    if not (folder / "index.json").exists():
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            target = Path(tmp) / "frames"
            target.mkdir()
            # Select the first presented frame at or after each whole second.
            cmd = ["ffmpeg","-nostdin","-hide_banner","-nostats","-i",str(path),"-an",
                "-vf","setpts=PTS-STARTPTS,select='gte(t,selected_n)',showinfo,scale=768:-2",
                "-vsync","vfr","-threads","1","-q:v","3",str(target/"%06d.jpg")]
            proc = subprocess.run(cmd,capture_output=True,text=True)
            if proc.returncode and "vsync" in proc.stderr and "Unrecognized option" in proc.stderr:
                cmd[cmd.index("-vsync")]="-fps_mode"
                proc=subprocess.run(cmd,capture_output=True,text=True)
            proc.check_returncode()
            times = [float(t) for t in re.findall(r"\bn:\s*\d+\s+pts:\s*-?\d+\s+pts_time:\s*([.\deE+-]+)",proc.stderr)]
            if not times or len(times) != len(list(target.glob("*.jpg"))):
                raise ValueError("Frame timestamps could not be verified")
            (target/"index.json").write_text(json.dumps(times))
            try:
                os.rename(target,folder)
            except OSError:
                if not (folder/"index.json").exists():
                    raise
    return [(t, folder/f"{i:06}.jpg") for i,t in enumerate(json.loads((folder/"index.json").read_text()),1)]


def duration(path):
    return float(subprocess.check_output(["ffprobe","-v","error","-show_entries","format=duration",
        "-of","default=nk=1:nw=1",str(path)], text=True))


def read_episode(store, seq, media_root):
    from longvideoharness.learning import submitted_request
    event = store.get(seq)
    root = Path(media_root)
    ep = event["key"]
    data = event["data"]
    movie = data.get("media") or data["native"]["path"]
    from longvideoharness.diagnostics.detection.media import timeline
    segments, ends, end = [], [], 0
    for ordinal, clip in enumerate(event["inputs"],1):
        selected = store.get(clip)
        start = end
        clip_track = timeline((root / selected["data"]["media"]).resolve(),
                              store.path.parent / "diagnostic_media", clip)
        clip_track["episode_offset"] = start
        end += clip_track["duration"]
        ends.append(end)
        rid = submitted_request(store,clip)
        chain = list(ancestors(store,rid))
        from longvideoharness.diagnostics.detection.references import request_inputs
        segments.append(dict(**request_inputs(chain,root),episode=ep,clip=clip,
                             start=start,end=end,frames=[],clip_timeline=clip_track))
    if not segments:
        raise ValueError("Episode has no selected-clip provenance")
    from longvideoharness.diagnostics.detection.references import selected_job
    selected = timeline((root/movie).resolve(),store.path.parent/"diagnostic_media",seq)
    from longvideoharness.diagnostics.detection.alignment import add_native_script, observed_cuts
    add_native_script(store,event,segments)
    cuts=observed_cuts(selected["path"],selected["cache"],selected["sha256"])
    for segment in segments:
        segment["cuts"]=[t for t in cuts if segment["start"]+.12<t<segment["end"]-.12]
        segment["timeline"] = selected
    with store.connect() as db:
        assets = [r[0] for r in db.execute("SELECT max(seq) FROM events WHERE kind='asset' AND seq<=? GROUP BY key",(seq,))]
    segments[0]["selected_assets"] = list(filter(None,(selected_job(store.get(n),root) for n in assets)))
    for i,(t,p) in enumerate(frames((root/movie).resolve(),store.path.parent/"diagnostic_frames")):
        seg = segments[min(bisect.bisect_right(ends,t),len(segments)-1)]
        seg["frames"].append(item(f"e{ep}-f{i:05}","output_frame",seq,image=p,segment=seg["id"],
                                  episode=ep,scene=seg.get("scene"),seconds=t,offset=round(t-seg["start"],6),clip=seg["clip"]))
    from longvideoharness.diagnostics.detection.storyboard_inputs import historical
    segments[0]["board_checks"]=list(historical(store,segments))
    return segments


def contact_sheet(rows):
    """Print unambiguous evidence IDs beside pixels; the labels do not describe their content."""
    from PIL import Image, ImageDraw
    base = Path(rows[0]["image"]).parent
    path = base/("sheet-"+digest([(r["id"],r["sha256"]) for r in rows])+".jpg")
    if not path.exists():
        w,h = 360,236
        cols = min(2,len(rows))
        sheet = Image.new("RGB",(cols*w,((len(rows)+cols-1)//cols)*h),"black")
        draw = ImageDraw.Draw(sheet)
        for idx,r in enumerate(rows):
            x,y=(idx%cols)*w,(idx//cols)*h
            draw.text((x+3,y+2),r["id"],fill="white")
            with Image.open(r["image"]) as im:
                im.thumbnail((w,h-20))
                sheet.paste(im,(x+(w-im.width)//2,y+18))
        with tempfile.NamedTemporaryFile(dir=base,suffix=".jpg",delete=False) as stream:
            sheet.save(stream,"JPEG",quality=90)
            name = stream.name
        os.replace(name,path)
    return str(path)
