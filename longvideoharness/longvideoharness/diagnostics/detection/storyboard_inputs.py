"""Evaluate a storyboard version using only artifacts available before media generation."""
import logging
from pathlib import Path
from longvideoharness.diagnostics.detection.native import item
from longvideoharness.diagnostics.detection.references import reference_scope
from longvideoharness.diagnostics.detection.scanner import job


def storyboard_job(store,board_seq,peer_seqs,selected):
    event=store.get(board_seq)
    seg=event["data"]
    sid=seg["segment_id"]
    rows=[item(f"board-{board_seq}","storyboard",board_seq,segment=sid,scene=seg.get("scene_id"),
               text=[{k:s[k] for k in ("unit_id","content","spoken_line") if k in s} for s in seg["shots"]])]
    for seq in peer_seqs:
        peer=store.get(seq)["data"]
        if peer["segment_id"]!=sid and (not seg.get("scene_id") or seg["scene_id"]!=peer.get("scene_id")):
            continue
        for i,shot in enumerate(peer["shots"]):
            if shot.get("source_text"):
                rows.append(item(f"source-{seq}-{i}","source",seq,text=shot["source_text"],segment=peer["segment_id"]))
        if seq!=board_seq:
            rows.append(item(f"peer-{seq}","neighbor_board",seq,text=[s["content"] for s in peer["shots"]],
                             segment=peer["segment_id"]))
    for i,binding in enumerate(seg.get("visual_plan",{}).get("sources",[])):
        look=binding.get("look_id")
        ev=store.get(selected[look]) if look in selected else None
        d=ev["data"] if ev else {}
        scope=reference_scope("reference_image",binding,asset=ev,metadata={**d.get("native",{}),**binding})
        rows.append(item(f"binding-{board_seq}-{i}","planned_binding",board_seq,text=binding,segment=sid,
                         reference_scope=scope))
        if not ev: continue
        path=d.get("media")
        rows.append(item(f'asset-{ev["seq"]}-{i}',"bound_design",ev["seq"],text=d.get("summary",""),
                    image=path if path and Path(path).is_file() else None,binding=look,segment=sid,
                    reference_scope=scope))
    return job("SBound",sid,rows)


def historical(store,segments):
    boards=[s["board"]["seq"] for s in segments]
    for seq in boards:
        b=store.get(seq)
        if not isinstance(b["data"],dict) or "visual_plan" not in b["data"]: continue
        # Bind to the exact asset snapshots already attached by the storyboard adapter.
        selected={}
        for n in b["inputs"]:
            e=store.get(n)
            if e["kind"]=="asset": selected[e["key"]]=n
        yield storyboard_job(store,seq,boards,selected)


def queue(memory,boards,selected):
    from longvideoharness.diagnostics.detection.references import _worker
    from longvideoharness.diagnostics.diagnosis.provider import judge
    from longvideoharness.diagnostics.detection.scanner import run_job
    from longvideoharness.diagnostics.detection.registry import register_findings
    def run(board):
        try:
            task=storyboard_job(memory.store,board,boards,selected)
            return register_findings(memory.store,run_job(memory.store,task,judge))
        except Exception:
            logging.getLogger(__name__).exception("Storyboard preflight failed for %s",board)
    return [_worker.submit(run,b) for b in boards]


def verified_binding_repair(store,finding,decision,rows):
    """Consume the native editor's independently verified, literal source edits for this finding."""
    from longvideoharness.diagnostics.repair.verified_binding_edits import verified_binding_repair as apply
    return apply(store,finding,decision,rows)
