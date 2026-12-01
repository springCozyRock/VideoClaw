"""Translate native artifacts while retaining their versions and source fields."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import logging
import threading

from ..dreaming import prepare

log = logging.getLogger(__name__)
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="longvideoharness")
_lock = threading.Lock()
_pending = {}


def schedule(store):
    # Coalesce receipts for the same run, including arrivals during a batch.
    with _lock:
        if store.path in _pending:
            _pending[store.path] = True
            return
        _pending[store.path] = False
    def run():
        try:
            while True:
                result = store.dream()
                with _lock:
                    if result["processed"] < 64 and not _pending[store.path]:
                        del _pending[store.path]
                        return
                    _pending[store.path] = False
        except Exception:
            with _lock:
                _pending.pop(store.path, None)
            log.exception("Background memory preparation failed")
    _worker.submit(run)


class VideoClaw:
    def __init__(self, store, media_root):
        self.store = store
        self.media_root = Path(media_root).resolve()

    def media(self, path):
        return str((self.media_root / path).resolve()) if path else None

    def assets(self, artifact):
        selected = {}
        for group in ("characters","settings","props"):
            for row in artifact.get(group, []):
                key = row["id"]
                path = row.get("selected")
                data = dict(summary=row.get("description",""), media=self.media(path),
                            entity=row.get("entity_id",key), group=group, native=row)
                seq = self.store.record("asset",key,data,entities=[data["entity"]])
                if path:
                    selected[key] = seq
                    self.store.record("note", "look/"+key,
                                      dict(task="continuity_review",summary=f"{key}: {data['summary']}"),
                                      inputs=[seq],entities=[data["entity"]])
        return selected

    def segment(self, seg, selected, phase, *, script_seq=None, decision=None):
        """Record input snapshots first, then a segment and its individual story events."""
        key = seg["segment_id"]
        pos = [seg["episode_number"],seg["segment_number"]]
        sources = seg.get("visual_plan",{}).get("sources",[])
        assets = [self.store.get(selected[s["look_id"]]) for s in sources if s["look_id"] in selected]
        ids = [a["seq"] for a in assets]
        entities = [a["data"]["entity"] for a in assets]
        source_ids = [self.store.record("source", f"{key}/{shot['unit_id']}",
                                        dict(text=shot.get("source_text","")), position=pos+[i], inputs=[script_seq] if script_seq else [])
                      for i,shot in enumerate(seg["shots"],1)]
        segment = self.store.record("storyboard_"+phase,key,seg,inputs=source_ids+ids+([decision] if decision else []),position=pos)
        bindings = [dict(seq=a["seq"],description=a["data"]["summary"])
                    for a in assets if a["data"]["group"]=="characters"]
        story_ids = []
        for i,shot in enumerate(seg["shots"],1):
            event = dict(summary=shot["content"], unit=shot["unit_id"], character_bindings=bindings,
                         asset_refs=ids, source_text=shot.get("source_text",""), source_field=f"shots[{i-1}].content", phase=phase)
            story_ids.append(self.store.record("story_event", f"{key}/{shot['unit_id']}", event,
                             inputs=[segment,source_ids[i-1],*ids],entities=entities,position=pos+[i]))
        return segment, story_ids

    def context(self, segments, selected, phase="draft", *, script_seq=None):
        # Reuse evidence across a whole-episode review, keeping shot-specific issues local.
        references, groups, inputs = {}, [], []
        for seg in segments:
            segment, shots = self.segment(seg,selected,phase,script_seq=script_seq)
            inputs.append(segment)
            shot_refs = []
            for seq in shots:
                ev = self.store.get(seq)
                ctx = self.store.retrieve(task="continuity_review", entities=ev["entities"],
                            evidence=ev["data"]["asset_refs"], position=ev["position"],as_of=seq,budget=5000)
                for item in ctx["items"]:
                    if item["kind"] in ("asset","note") or (
                            item["kind"]=="story_event" and item["position"] < ev["position"]
                            and len(shot_refs) < len(ev["data"]["asset_refs"])*2 + 1):
                        references[str(item["seq"])] = item
                        shot_refs.append(item["seq"])
                for check in prepare(ev)["checks"]:
                    groups.append(dict(segment=seg["segment_id"],unit=ev["data"]["unit"],
                                       check=check, instruction="结合本镜原文核对是否有换装依据。"))
                    inputs.append(seq)
            groups.append(dict(segment=seg["segment_id"],evidence=list(dict.fromkeys(shot_refs))))
        return dict(evidence=references,segments=groups), list(dict.fromkeys(inputs+list(map(int,references))))

    def video_inputs(self, seg, materials):
        key = seg["segment_id"]
        segment = self.store.latest("storyboard_reviewed",key) or self.store.latest("storyboard_saved",key)
        parents = [segment] if segment and self.store.get(segment)["data"] == seg else []
        if not parents:
            parents = [self.store.record("storyboard_input",key,seg)]
        for row in materials:
            previous = self.store.latest("asset",row.get("brief",{}).get("look_id",""))
            media = self.media(row.get("selected"))
            asset_inputs = [previous] if previous and self.store.get(previous)["data"]["media"]==media else []
            parents.append(self.store.record("material",row["id"],dict(native=row,media=media),
                                             inputs=asset_inputs))
        return parents

    def episode(self, video):
        manifest = Path(self.media(video["manifest"]))
        cuts = json.loads(manifest.read_text())["clips"] if manifest.is_file() else []
        parents = []
        for cut in cuts:
            path = cut["path"] if isinstance(cut,dict) else cut
            key = self.media(path)
            seq = self.store.latest("clip_version",key)
            if seq is None:
                seq = self.store.record("clip_version",key,dict(media=key,native=cut))
            parents.append(seq)
        return self.store.record("episode_video",str(video["episode"]),dict(native=video,cuts=cuts),
                                 inputs=parents)

    def video_context(self, seg, materials):
        """Use only bindings that match this segment and its exact selected references."""
        if seg["generation_mode"] != "multiref2v":
            return [], []
        evidence = []
        refs = []
        for index,row in enumerate(materials,1):
            key = row.get("brief",{}).get("look_id")
            seq = self.store.latest("asset",key)
            if not seq:
                continue
            asset = self.store.get(seq)["data"]
            if asset["media"] != self.media(row["selected"]) or not asset["summary"]:
                continue
            with self.store.connect() as db:
                row = db.execute("SELECT note FROM prepared WHERE seq=?", (seq,)).fetchone()
            brief = json.loads(row[0])["reference_text"] if row else asset["summary"][:220]
            evidence.append(f"参考图{index}（{key}）已选造型或场景：{brief}")
            refs.append(seq)
        return evidence[:3], refs[:3]
