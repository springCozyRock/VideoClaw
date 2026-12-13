"""Assemble a private episode with the same ordered segment-concatenation recipe as VideoClaw."""
import os
from pathlib import Path
import subprocess
import tempfile

from ..detection.native import digest, duration, filehash


def assemble(store, episode, trace, segments, replacements, directory):
    key = digest([episode, trace, replacements])
    old = store.latest("repair_candidate_receipt", key)
    if old:
        receipt = store.get(old)["data"]
        if filehash(receipt["media"]) != receipt["sha256"]:
            raise ValueError("Recorded candidate media changed")
        return receipt
    if not replacements or not set(replacements) <= {s["id"] for s in segments}:
        raise ValueError("Invalid replacement scope")
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    selected, paths, changed = [], [], []
    for s in segments:
        sid = s["id"]
        if sid not in replacements:
            selected.append(s["clip"])
            paths.append(Path(s["clip_timeline"]["path"]))
            continue
        private_key = f"repair/{key}/{sid}"
        patch = replacements[sid]
        path = Path(patch["media"]).resolve()
        if filehash(path) != patch["sha256"]:
            raise ValueError("Rendered candidate no longer matches its receipt")
        request = store.get(patch["request"])
        payload = request["data"]
        parents = []
        old_board = store.get(s["board"]["seq"])
        board = old_board["seq"]
        if s["board"]["text"] != payload["board"]["shots"]:
            raw = old_board["data"]
            edited = {shot["unit_id"]:shot["content"] for shot in payload["board"]["shots"]}
            shots = [dict(row, content=edited[row["unit_id"]]) for row in raw["shots"]]
            board = store.record("storyboard_input", private_key, dict(raw, shots=shots), inputs=[board])
        parents.append(board)
        for row in s["images"]:
            slot = row.get("slot", "")
            if slot.startswith("reference_image_paths["):
                name = payload["params"]["reference_image_paths"][int(slot.split("[")[1][:-1])]
                if Path(name).resolve() != Path(row["image"]).resolve():
                    material = dict(media=str(Path(name).resolve()), sha256=filehash(name),
                                    native=dict(role=row["role"], brief=row.get("brief"), selected=name))
                    parents.append(store.record("material", private_key+"/"+slot, material,
                                                inputs=[row["seq"]]))
        parents.append(s["request"]["seq"])
        submitted = store.record("submitted_request", private_key, dict(prompt=payload["prompt"], params=payload["params"]),
                                 inputs=parents)
        clip = store.record("repair_candidate_clip", private_key, dict(media=str(path), sha256=patch["sha256"]),
                            inputs=[submitted])
        changed.append(dict(segment=sid, storyboard_version=board, submitted_request=submitted,
                            clip_version=clip, media=str(path), sha256=patch["sha256"]))
        selected.append(clip)
        paths.append(path)
    if any("\n" in str(p) or "\r" in str(p) for p in paths):
        raise ValueError("Unsupported newline in concat path")
    movie = directory / (key + ".mp4")
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        listing = Path(temp)/"clips.txt"
        listing.write_text("".join("file '" + str(p).replace("'", "'\\''") + "'\n" for p in paths))
        output = Path(temp)/"episode.mp4"
        subprocess.run(["ffmpeg","-nostdin","-v","error","-f","concat","-safe","0","-i",str(listing),
                        "-c:v","libx264","-preset","fast","-crf","22","-c:a","aac","-pix_fmt","yuv420p",
                        "-movflags","+faststart",str(output)], check=True)
        if abs(duration(output)-sum(duration(p) for p in paths)) > .25:
            raise ValueError("Candidate does not cover its selected segments")
        os.replace(output, movie)
    artifact = dict(media=str(movie), sha256=filehash(movie), replacements=changed)
    seq = store.record("repair_episode_candidate", store.get(episode)["key"], artifact, inputs=selected)
    receipt = dict(artifact, episode_version=seq, original_version=episode, plan=trace)
    store.record("repair_candidate_receipt", key, receipt, inputs=[episode, trace, seq])
    return receipt
