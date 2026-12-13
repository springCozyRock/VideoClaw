"""Describe bounded, episode-relative evidence; render only when a judge needs it."""
from math import ceil
import json
import os
import subprocess
import tempfile
from pathlib import Path
from functools import lru_cache

from longvideoharness.diagnostics.detection.native import digest, filehash


def timeline(movie, cache, seq, sha256=None):
    details = subprocess.check_output(["ffprobe","-v","error","-show_entries",
        "stream=codec_type:format=duration","-of","json",str(movie)],text=True)
    data = json.loads(details)
    return dict(path=str(movie), cache=str(cache), seq=seq, sha256=sha256 or filehash(movie),
                duration=float(data["format"]["duration"]),
                has_audio=any(s["codec_type"]=="audio" for s in data["streams"]))


def window_end(start, stop, limit=16):
    """Split a long span evenly so the final window has usable media."""
    count = max(1, ceil((stop-start)/limit))
    return stop if count==1 else start+(stop-start)/count


def evidence(sides, mode, start, end):
    source = sides[0].get("timeline")
    if not source:
        return [], "缺少所选成片的时间轴"
    if mode in ("audio","av") and not source["has_audio"]:
        return [], "成片没有音轨"
    origin = source.get("episode_offset", 0)
    end = min(origin + source["duration"], end)
    start, end = round(start,6), round(end,6)
    if end <= start or any(min(end,s["end"])<=max(start,s["start"]) for s in sides):
        return [], "所选时间窗未覆盖所需片段"
    window = dict(source=source["path"], cache=source["cache"], mode=mode, start=round(start-origin,6),
                  end=round(end-origin,6), sha256=source["sha256"])
    if origin:
        window["episode_offset"] = origin
    rows = []
    for s in sides:
        first, last = round(max(start,s["start"]),6), round(min(end,s["end"]),6)
        rows.append(dict(id=f"{s['id']}-{mode}-{first:g}-{last:g}", role="output_"+mode,
            seq=source["seq"], clip=s.get("clip",source["seq"]), episode=s.get("episode"), original_has_audio=source["has_audio"], segment=s["id"], seconds=first, end_seconds=last,
            covers_segment=(first==round(s["start"],6) and abs(last-s["end"])<=.05),
            segment_offset=round(first-s["start"],6), local_start=round(first-start,6), local_end=round(last-start,6), window=window,
            sha256=source["sha256"]))
    return rows, None


def render(window):
    mode = window["mode"]
    root = Path(window["cache"])
    root.mkdir(parents=True,exist_ok=True)
    key = digest(["timeline-1",window["sha256"],mode,window["start"],window["end"]])
    dest = root/(key+(".wav" if mode=="audio" else ".mp4"))
    if dest.is_file():
        return str(dest)
    with tempfile.TemporaryDirectory(dir=root) as folder:
        tmp = Path(folder)/dest.name
        args = ["ffmpeg","-nostdin","-v","error","-ss",str(window["start"]),"-i",window["source"],
                "-t",str(round(window["end"]-window["start"],6))]
        if mode=="audio":
            args += ["-map","0:a:0","-vn","-ac","1","-ar","24000","-c:a","pcm_s16le"]
        else:
            # Keep long clips inside the provider's base64 attachment limit.
            seconds = window["end"] - window["start"]
            video_kbps = min(1800, max(1, int(52_000 / seconds) - (96 if mode == "av" else 0)))
            args += ["-map","0:v:0","-vf","scale='min(768,iw)':-2,scale=trunc(iw/2)*2:ih",
                     "-c:v","libx264","-threads","1","-pix_fmt","yuv420p","-crf","21",
                     "-maxrate",f"{video_kbps}k","-bufsize",f"{video_kbps}k"]
            args += ["-map","0:a:0","-c:a","aac","-b:a","96k","-max_muxing_queue_size","4096"] if mode=="av" else ["-an"]
        subprocess.run([*args,str(tmp)],check=True)
        os.replace(tmp,dest)
    return str(dest)


def digital_silence(row):
    window = row["window"]
    return _silent(window["source"], row["sha256"], window["start"] + row["local_start"],
                   window["start"] + row["local_end"])


@lru_cache(maxsize=512)
def _silent(path, version, start, end):
    pcm = subprocess.check_output(["ffmpeg","-nostdin","-v","error","-ss",str(start),"-i",path,
        "-t",str(end-start),"-map","0:a:0","-vn","-c:a","pcm_s16le","-f","s16le","-"])
    return not pcm.strip(b"\x00")
