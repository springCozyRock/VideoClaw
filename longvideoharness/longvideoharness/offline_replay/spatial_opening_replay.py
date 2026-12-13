"""Replay one segment opening from an immutable episode manifest into an isolated run."""
import argparse
import json
from pathlib import Path
import sqlite3

from longvideoharness.adapters.spatial_videoclaw import observe, opening, participants
from longvideoharness.cut_review.cut_observation import submitted_request
from longvideoharness.diagnostics.detection.native import ancestors
from longvideoharness.event_log.harness import Harness
from longvideoharness.event_log.transcript_store import unpack
from longvideoharness.spatial_memory.segment_spatial_facts import export_memory


class Archive:
    def __init__(self,path):
        self.path=path.resolve()
        self.db=sqlite3.connect(self.path.as_uri()+"?mode=ro",uri=True)
        self.db.row_factory=sqlite3.Row

    def get(self, seq):
        row=self.db.execute("SELECT * FROM events WHERE seq=?",(seq,)).fetchone()
        if row is None:
            raise ValueError(f"Missing event {seq}")
        return unpack(row)


def replay(archive, episode_seq, ordinal, folder):
    if (folder/"events.sqlite").resolve()==archive.path:
        raise ValueError("Replay must use a separate output session")
    episode=archive.get(episode_seq)
    if episode["kind"]!="episode_video" or not 2<=ordinal<=len(episode["inputs"]):
        raise ValueError("Choose a segment with a predecessor in the selected episode")
    store=Harness(folder)
    def native(index):
        clip=archive.get(episode["inputs"][index-1])
        request=submitted_request(archive,clip["seq"])
        board=next(e for e in ancestors(archive,request) if e["kind"] in
                   ("storyboard_input","storyboard_reviewed","storyboard_saved"))
        return board,clip,archive.get(request)
    board,clip,_=native(ordinal-1)
    target,_,request=native(ordinal)
    previous=board["data"]
    origin=store.record("archive_origin",previous["segment_id"],dict(archive=str(archive.path),
        episode_seq=episode_seq,board_seq=board["seq"],clip_seq=clip["seq"]))
    selection=store.record("clip_selection",previous["segment_id"],dict(media=clip["data"]["media"]),inputs=[origin])
    observe(store,previous,selection)
    seg=target["data"]
    query=store.retrieve(task="segment_opening",scene=seg["scene_id"],entities=participants(seg)[0],
                         position=[seg["episode_number"],seg["segment_number"]],budget=16000)
    prompt=request["data"].get("prompt")
    if not prompt:
        raise ValueError("Target request missing submitted prompt")
    constraints,refs=opening(store,seg,prompt)
    report=dict(episode=episode_seq,target=seg["segment_id"],request=request["seq"],query=query,
                constraints=constraints,context_events=refs,memory=str(export_memory(store)))
    (folder/"opening.json").write_text(json.dumps(report,ensure_ascii=False,indent=2))
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive",type=Path)
    p.add_argument("episode_seq",type=int)
    p.add_argument("segment_ordinal",type=int)
    p.add_argument("output",type=Path)
    args=p.parse_args()
    r=replay(Archive(args.archive),args.episode_seq,args.segment_ordinal,args.output)
    print(json.dumps({"target":r["target"],"constraints":r["constraints"],"memory":r["memory"]},ensure_ascii=False))


if __name__=="__main__":
    main()
