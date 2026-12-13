"""Replay saved VideoClaw outputs without invoking a model."""
import argparse
import json
from pathlib import Path

from longvideoharness.adapters.videoclaw import VideoClaw
from longvideoharness.event_log.harness import Harness


def replay(folder, output, media_root):
    def read(stage):
        return json.loads((folder / (stage+".json")).read_text())
    h = Harness(output)
    adapter = VideoClaw(h,media_root)
    script = read("script_generation")
    script_seq = h.record("script","script",script)
    selected = adapter.assets(read("character_design"))
    reports = []
    for episode in read("storyboard")["episodes"]:
        # Only the saved storyboard is available. Never label this as an actual
        # pre-review draft, review request or review decision.
        ctx, upstream = adapter.context(episode["segments"],selected,"saved",script_seq=script_seq)
        h.record("replay_context",str(episode["episode_number"]),ctx,inputs=upstream)
        reports.extend(group for group in ctx["segments"] if "check" in group)
    refs = read("reference_generation")["scenes"]
    segments = {seg["segment_id"]:seg for ep in read("storyboard")["episodes"] for seg in ep["segments"]}
    result_ids = {}
    for clip in read("video_generation")["clips"]:
        rec = clip["records"][clip["selected"]]
        key = rec["segment_id"]
        materials = rec["materials"] if "materials" in rec else [r for r in refs if r["segment_id"]==key]
        snapshots = {r["id"]:r for r in refs if r["segment_id"]==key}
        enriched = []
        for mat in materials:
            selected_path = mat.get("selected")
            version = snapshots.get(mat["id"],{}).get("records",{}).get(selected_path)
            enriched.append(dict(mat,records={selected_path:version}) if version else mat)
        materials = enriched
        parents = adapter.video_inputs(segments[key],materials)
        rid = h.record("submitted_request",key,dict(prompt=rec["submitted_prompt"],params=rec["params"],
                       materials=materials, original_prompt=rec.get("original_prompt")),inputs=parents)
        result_ids[clip["selected"]] = h.record("video_result",key,
                 dict(media=adapter.media(clip["selected"]),observation=rec.get("observation")),inputs=[rid])
        media = adapter.media(clip["selected"])
        h.record("clip_version",media,dict(media=media),inputs=[result_ids[clip["selected"]]])
    if (folder/"post_production.json").exists():
        for video in read("post_production").get("final_videos",[]):
            adapter.episode(video)
    while h.dream()["processed"]:
        pass
    return dict(database=str(h.path),segments=len(segments),clips=len(result_ids),review_candidates=reports)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("folder",type=Path)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--media-root",type=Path,required=True)
    args = p.parse_args()
    print(json.dumps(replay(args.folder,args.output,args.media_root),ensure_ascii=False,indent=2))

if __name__=="__main__":
    main()
