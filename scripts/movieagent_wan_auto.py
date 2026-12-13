"""Run the pinned MovieAgent planner with variable-duration Wan clips."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import time

import movieagent_api as movie
from provider import save


def measured_duration(info):
    duration = float(info["format"]["duration"])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Invalid measured clip duration")
    return duration


def execute(run, config, provider):
    cast = movie.extract_cast(run, config, provider)
    models = config["models"]
    shots = config["shots"]
    base = movie.load_module("native_base", movie.UPSTREAM / "base_agent.py").BaseAgent
    contract = (
        f"Benchmark contract: preserve all {len(shots)} ordered source shots and their "
        "[SOURCE_SHOT_NNN] markers. Group them into sub-scripts/scenes as appropriate, "
        "but do not merge, duplicate, omit or invent source shots. Copy each marker and "
        "corresponding source details into the relevant Plot. At the shot stage produce "
        "exactly one shot per source marker present in that scene; retain that marker in "
        "Plot/Visual Description. Preserve source dialogue language, cast and silence. "
        "Use only supplied character names. Return the original requested JSON schema, "
        "without markdown fences or text outside JSON."
    )

    class Agent(base):
        def __init__(self, llm_type, system_prompt="", use_history=True, temp=0, top_p=1):
            self.system = system_prompt
            self.messages = []

        def generate(self, message, json_format):
            messages = [{"role": "system", "content": self.system},
                        {"role": "user", "content": message + "\n\n" + contract}]
            for attempt in range(3):
                response = provider.chat(messages, sample_index=attempt)
                try:
                    self.parse_json(response)
                    return response
                except (ValueError, TypeError):
                    if attempt == 2:
                        raise

    class Host(movie.load_native_class(Agent)):
        def update_info(self):
            native = run / "native"
            (native / "video").mkdir(parents=True, exist_ok=True)
            self.video_save_path = str(native / "video")
            self.sub_script_path = str(native / "Step_1_script_results.json")
            self.scene_path = str(native / "Step_2_scene_results.json")
            self.shot_path = str(native / "Step_3_shot_results.json")

        def init_videogen(self):
            pass

    host = Host(argparse.Namespace(LLM=models["planning"], Image2Video=models["video"]),
                sample_model=models["image"], Image2Video=models["video"],
                script_path=str(run/"inputs/movie_script.json"),
                character_photo_path=str(run/"characters"), save_mode="video")
    for stage in (host.ScriptBreak, host.ScenePlanning, host.ShotPlotCreate):
        marker = run / "native" / (stage.__name__ + ".done")
        if not marker.exists():
            save(run/"status.json", dict(status="RUNNING", stage=stage.__name__))
            stage()
            marker.touch()
    plan = movie.validate_shots(json.loads(Path(host.shot_path).read_text()), config, cast)
    for _, _, _, info in plan:
        for field in ("Shot Type", "Camera Movement"):
            if not isinstance(info.get(field), str) or not info[field].strip():
                raise ValueError(f"Missing planned {field} before rendering")
    save(run/"validated_shot_plan.json", dict(ordered_native_keys=[s[:3] for s in plan], count=len(plan)))
    style = config["style"]
    for character in cast:
        name = character["name"]
        target = run/"characters"/name.replace(" ", "_")/"best.png"
        if not target.exists():
            prompt = f"Character reference image, one full-body character, neutral background. {style}\n{name}: {character['description']}"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(provider.image(prompt, [], "character:"+name), target)

    def render(idx, plot, refs, boxes, subtitles, image):
        visual = re.sub(r"\[SOURCE_SHOT_\d{3}\]\s*", "", plot)
        info = plan[idx][3]
        framing = "\nShot type: " + info["Shot Type"]
        movement = "\nCamera movement: " + info["Camera Movement"]
        image_prompt = style+"\n"+visual+framing+"\nCharacter placements (normalized bounding boxes): "+json.dumps(boxes, ensure_ascii=False)
        image.parent.mkdir(parents=True, exist_ok=True)
        if not image.exists():
            shutil.copyfile(provider.image(image_prompt, refs, "shot:"+str(idx)), image)
        folder = run/"shots"/str(idx)
        folder.mkdir(parents=True, exist_ok=True)
        clip = folder/"video.mp4"
        video_prompt = style+"\n"+visual+framing+movement+"\nDialogue (preserve language; empty means silence): "+json.dumps(subtitles, ensure_ascii=False)
        requested = shots[idx]["duration_request"]
        if not clip.exists():
            shutil.copyfile(provider.video(video_prompt, [image], requested), clip)
        duration = measured_duration(movie.probe(clip))
        save(folder/"native_request.json", dict(native_plot=plot, image_prompt=image_prompt,
             video_prompt=video_prompt, character_references=refs, boxes=boxes, native_image_path=str(image),
             shot_type=plan[idx][3]["Shot Type"], camera_movement=plan[idx][3]["Camera Movement"],
             duration_request=requested, actual_seconds=duration))
        return clip, duration

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {}
        class Tools:
            def sample(self, plot, refs, boxes, subtitles, save_path, size):
                idx = int(re.search(r"\[SOURCE_SHOT_(\d{3})\]", plot).group(1))
                futures[idx] = pool.submit(render, idx, plot, refs, boxes, subtitles, Path(save_path))

        host.tools = Tools()
        save(run/"status.json", dict(status="RUNNING", stage="VideoAudioGen"))
        host.VideoAudioGen()
        ordered = [futures[i].result() for i in range(len(shots))]
    final = run/"final.mp4"
    movie.merge([clip for clip, _ in ordered], final)
    info = movie.probe(final)
    save(run/"probe.json", info)
    duration = measured_duration(info)
    if abs(duration - sum(seconds for _, seconds in ordered)) > 1:
        raise ValueError("Final movie duration differs from the measured clips")
    result = subprocess.run(["ffmpeg","-v","error","-i",str(final),"-f","null","-"], capture_output=True, text=True)
    passed = result.returncode == 0 and not result.stderr.strip()
    save(run/"decode_validation.json", dict(returncode=result.returncode, errors=result.stderr, passed=passed))
    if not passed:
        raise ValueError("Final full decode failed")
    save(run/"status.json", dict(status="COMPLETED", video=str(final), duration_sec=duration,
         sha256=movie.digest(final), memory_enabled=False, updated_at=time.time()))
