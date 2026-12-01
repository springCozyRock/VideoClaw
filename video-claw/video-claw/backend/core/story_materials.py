"""Register user attachments and read story-bearing visuals once per version."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from core.production import render
from core.production_media import review_json, safe_key, save_record, signature


def clip_frames(clip, times, folder):
    frames = []
    for index, time in enumerate(times):
        target = Path(folder) / f"{index}.jpg"
        subprocess.run(["ffmpeg","-nostdin","-v","error","-ss",str(time),"-i",clip["path"],
                        "-frames:v","1","-vf","scale=640:-2",str(target)],check=True)
        if target.is_file():
            frames.append(str(target))
    if not frames:
        raise ValueError("参考视频没有可读取的画面")
    return frames


def register_materials(meta, data):
    entries = [] if meta.get("media_story") else [dict(kind="text",role="story",name=meta["story_source_name"])]
    uses = meta.get("material_uses", {})
    images = meta.get("reference_files", []) + meta.get("story_only_images", [])
    clips = meta.get("video_references", []) + meta.get("story_only_videos", [])
    files = [(path,"image",{}) for path in images] + [(c["path"],"video",c) for c in clips]
    for path, kind, clip in files:
        name = Path(path).name
        use = uses.get(name, {})
        role = use.get("role","visual")
        entry = dict(kind=kind,name=name,path=path,role=role,purpose=use.get("purpose") or clip.get("purpose",""))
        if role in ("story","both"):
            prompt = render("script","story_material",brief=meta.get("user_textbox_input",""), purpose=entry["purpose"],role=role)
            digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
            key = signature([prompt,digest,data["vlm_model"]])
            cache = Path("code/result") / "production_steps" / safe_key(data["session_id"]) / ("material_"+key+".json")
            cache.parent.mkdir(parents=True, exist_ok=True)
            if cache.exists():
                observation = json.loads(cache.read_text())
            else:
                with tempfile.TemporaryDirectory() as tmp:
                    times = [round(clip["duration"]*r,3) for r in (.1,.35,.6,.85)] if clip else []
                    frames = clip_frames(clip,times,tmp) if clip else [path]
                    observation = review_json(prompt,frames,data)
                if not isinstance(observation,dict) or not all(isinstance(observation.get(k),str)
                        for k in ("events","visual")) or not observation["events"].strip() or (role == "both" and not observation["visual"].strip()):
                    raise ValueError("剧情附件需要可读的内容观察")
                save_record(cache,observation)
            entry.update(observation=observation,sha256=digest)
        entries.append(entry)
    for speaker,path in meta.get("voice_references",{}).items():
        entries.append(dict(kind="audio",role="voice",name=Path(path).name,speaker=speaker,path=path))
    return entries
