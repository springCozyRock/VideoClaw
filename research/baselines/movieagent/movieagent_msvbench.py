"""MovieAgent MSVBench adapter. Run with LongVideoMemory/.venvs/vimax_api/bin/python."""
import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "benchmarks/msvbench/Dataset"
ARCHIVE = ROOT / "experiments/movieagent_msvbench_aligned"
OUT = ROOT / "experiments/movieagent_msvbench20_flash_auto_camera"
LVM = ROOT.parent / "LongVideoMemory"
VIMAX = ROOT / "experiments/vimax_msvbench20_20261129/baselines/agent_baselines"
FLASH_PROVIDER = ROOT / "experiments/scriptagent_msvbench20_ds41flash_20261204/baselines/agent_baselines/provider.py"
LEGACY = LVM / "experiments/agent_baselines_20261027/movieagent/msvbench08"
SCORE = ROOT / "experiments/scriptagent_msvbench20_ds41flash_20261204/score.sh"

sys.path.insert(0, str(LVM / "baselines/agent_baselines"))
import movieagent_api as movie
import movieagent_wan_auto as auto
from provider import save


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read(path):
    return json.loads(path.read_text())


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1048576), b""):
            h.update(block)
    return h.hexdigest()


def fixed(path, data):
    if path.exists() and read(path) != data:
        raise ValueError(f"Existing run has different inputs or code: {path}")
    if not path.exists():
        save(path, data)


def prepare(story, run):
    upstream = read(movie.UPSTREAM.parent / "UPSTREAM.json")
    for item in upstream["files"]:
        if sha(movie.UPSTREAM.parent / item["path"]) != item["sha256"]:
            raise ValueError(f"Upstream source changed: {item['path']}")
    original, manifest = module("msvreader", VIMAX / "msvbench_reader.py").read_story(DATA, story)
    shots = [dict(s, duration_request=-1) for s in manifest["shots"]]
    config = dict(host="movieagent", case="msvbench"+story, style="", shots=shots,
                  timing="wan_auto", memory_enabled=False, resolution="1280x720",
                  upstream_commit=upstream["commit"], models=dict(planning="deepseek-v4.1-flash",
                  vlm="qwen3.8-flash", image="wan2.7-image", video="wan3.0-video"),
                  generation_vlm_stage=None, benchmark_judge="qwen3.8-flash", source_hashes={
                      str(p): sha(p) for p in [Path(__file__), Path(movie.__file__), Path(auto.__file__),
                      VIMAX / "msvbench_reader.py", FLASH_PROVIDER,
                      Path(movie.__file__).with_name("run.py")]})
    cast = [c["name"] for c in original["characters"]]
    if any(n in {"", ".", ".."} or Path(n).name != n for n in cast):
        raise ValueError("Unsafe character asset path")
    sections = ["Official benchmark script:", json.dumps(original, ensure_ascii=False),
                "Ordered shot prompts and camera instructions:"]
    for shot in shots:
        sections.append(f"[SOURCE_SHOT_{shot['idx']:03d}] "
                        f"{shot['description']} Camera: {shot['camera']}")
    fixed(run / "config.json", config)
    fixed(run / "inputs/original.json", original)
    fixed(run / "inputs/manifest.json", manifest)
    fixed(run / "inputs/movie_script.json", dict(MovieScript="\n".join(sections), Character=cast))
    return config


def export(story, source, dst):
    cfg = read(source / "config.json")
    prompts = [s for s in (DATA/"prompt"/f"{story}.txt").read_text().splitlines() if s.strip()]
    if cfg["case"] != "msvbench"+story or [s["description"] for s in cfg["shots"]] != prompts:
        raise ValueError("Source prompts differ from official story")
    status = read(source / "status.json")
    if status["status"] != "COMPLETED" or sha(source/"final.mp4") != status["sha256"]:
        raise ValueError("Unverified full movie")
    if not read(source / "decode_validation.json")["passed"]:
        raise ValueError("Full movie decode failed")
    plan = movie.validate_shots(read(source/"native/Step_3_shot_results.json"), cfg,
                                read(source/"inputs/cast.json"))
    clips = []
    for i, (_, _, _, info) in enumerate(plan):
        folder = source/"shots"/str(i)
        if read(folder/"native_request.json")["native_plot"] != info["Plot/Visual Description"]:
            raise ValueError(f"Shot {i} differs from native plan")
        clip = folder/"video.mp4"
        duration = float(movie.probe(clip)["format"]["duration"])
        target = cfg["shots"][i].get("seconds")
        if target is not None and abs(duration-target) > .7:
            raise ValueError(f"Shot {i} duration mismatch")
        entry = dict(name=f"{i+1:02d}.mp4", source=str(clip), sha256=sha(clip))
        if source != LEGACY:
            recorded = read(folder/"native_request.json")
            if recorded["duration_request"] != -1 or duration != recorded["actual_seconds"]:
                raise ValueError(f"Shot {i} duration record mismatch")
            entry.update(duration_request=-1, actual_seconds=duration)
        clips.append(entry)
    dst.mkdir(parents=True, exist_ok=True)
    if {p.name for p in dst.iterdir()} - {x["name"] for x in clips}:
        raise ValueError("Unexpected files in score input directory")
    for x in clips:
        link = dst/x["name"]
        if link.is_symlink() and link.resolve() == Path(x["source"]).resolve():
            continue
        link.symlink_to(x["source"])
    fixed(dst.parent/"export.json", dict(source=str(source), story=story, clips=clips,
          generation_protocol="legacy-20261027" if source==LEGACY else "wan_auto",
          movie_sha256=status["sha256"]))


def planning_provider(config, run):
    transport = module("movieagent_flash_transport", FLASH_PROVIDER)

    class Provider(transport.Provider):
        def chat(self, messages, sample_index=0):
            payload = dict(model=config["models"]["planning"], messages=messages,
                           enable_thinking=False, temperature=0.4, max_tokens=12000)
            if sample_index:
                payload["seed"] = sample_index
            base = self.base.removesuffix("/api/v1")
            if not base.endswith("/compatible-mode/v1"):
                base += "/compatible-mode/v1"
            data, _ = self.call("chat", payload, base + "/chat/completions", role="planning")
            return data["choices"][0]["message"]["content"]

    return Provider(ROOT, run)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["prepare", "generate", "export", "score"])
    p.add_argument("--story", required=True, choices=sorted(x.stem for x in (DATA/"script").glob("[0-9][0-9].json")))
    p.add_argument("--legacy", action="store_true", help="Use the archived Story 08 film for export/score")
    p.add_argument("--metric", help="One registered MSVBench metric for score")
    a = p.parse_args()
    if a.legacy and (a.story != "08" or a.action not in {"export","score"}):
        p.error("--legacy is for Story 08 export/score only")
    if (a.action == "score") != bool(a.metric):
        p.error("--metric is required only for score")
    method = "MovieAgentLegacy" if a.legacy else "MovieAgent"
    experiment = ARCHIVE if a.legacy else OUT
    run = experiment/method/a.story
    run.mkdir(parents=True, exist_ok=True)
    source = LEGACY if a.legacy else run
    dst = run/"evaluation_shots"
    with (run/"adapter.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not a.legacy:
            config = prepare(a.story, run)
        if a.action == "prepare":
            print(a.story, len(config["shots"]), "shots prepared")
            return
        if a.action == "generate":
            status = run/"status.json"
            if not status.exists() or read(status).get("status") != "COMPLETED":
                auto.execute(run, config, planning_provider(config, run))
        export(a.story, source, dst)
    if a.action == "score":
        cmd = ["bash", str(SCORE), "--method", method, "--story", a.story, "--metric", a.metric,
               "--videos", str(dst), "--output-root", str(experiment/"scores")]
        if a.metric == "state_shift_persistence":
            cmd += ["--complete-movie", str(source/"final.mp4")]
        env = dict(os.environ, MSVBENCH_CAMERA_MAX_FRAMES="32")
        subprocess.run(cmd, cwd=ROOT, env=env, check=True)


if __name__ == "__main__":
    main()
