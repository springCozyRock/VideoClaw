"""VideoClaw services for the Harness missing-reference loop."""
import argparse
from hashlib import sha256
from copy import deepcopy
from pathlib import Path

from PIL import Image

from config import project_dashscope_key
from core.harness_hooks import capture_repair_receipt, inspect_reference
from core.production_media import allowed_reference, project_style, safe_key, video_request
from longvideoharness import Harness
from longvideoharness.adapters.videoclaw import VideoClaw
from longvideoharness.repair import MissingReferenceRepair
from models.image_client import ImageClient
from models.video_client import VideoClient


def enqueue(adapter, seg, rows, artifacts, notes, data, decision, edit):
    settings = {k:data[k] for k in ("session_id","llm_model","vlm_model","image_it2i_model","video_model",
        "video_ratio","video_resolution","non_graphic","voice_references","video_references") if k in data}
    settings["style"] = project_style(data)
    looks = {r["brief"]["look_id"] for r in rows}
    design = {g:[a for a in artifacts["character_design"].get(g,[]) if a["id"] in looks]
              for g in ("characters","settings","props")}
    snapshot = dict(segment=seg,rows=rows,design=design,settings=settings,edit=edit,
                    notes={look:seq for (scene,look),seq in notes.items() if scene==seg["scene_id"]})
    loop = MissingReferenceRepair(adapter.store,ProductionServices(adapter))
    return loop,loop.enqueue(decision["seq"],snapshot)


class ProductionServices:
    def __init__(self, adapter):
        self.adapter = adapter
        self.store = adapter.store

    def directory(self,job,kind):
        sid=safe_key(job["data"]["settings"]["session_id"])
        scope=sha256(str(self.store.path.resolve()).encode()).hexdigest()[:16]
        directory=Path("code/result")/kind/sid/"repairs"/scope/job["key"]
        directory.mkdir(parents=True,exist_ok=True)
        return directory

    def generate_reference(self,job,edit,resume):
        from longvideoharness.repair.planning.attempt_budget import reserve, close, lookup
        folder = self.directory(job,"image")
        source = self.store.get(edit["source"])["data"]
        target = edit.get("look") or source.get("look") or "reference/"+source["sha256"]
        operation = "reference/"+job["key"]
        if resume:
            known = lookup(self.store, "image", target, operation)
            for path in sorted(folder.glob("*")):
                try:
                    with Image.open(path) as image:
                        image.verify()
                    with Image.open(path) as image:
                        image.load()
                except (OSError, ValueError, SyntaxError):
                    continue
                if known:
                    slot, _, settled = known
                    if not settled:
                        close(self.store, slot, path=path.resolve())
                    elif (settled["state"] != "rendered"
                          or Path(settled["path"]).resolve() != path.resolve()):
                        continue
                return str(path.resolve())
            return None
        data = job["data"]["settings"]
        if sha256(Path(source["media"]).read_bytes()).hexdigest()!=source["sha256"]:
            raise ValueError("Repair source image has changed")
        change = sha256((source["sha256"]+edit["prompt"]).encode()).hexdigest()
        slot,fresh = reserve(self.store,"image",target,operation,origin="missing_reference",
                            history=1,limit=3,change=change,inputs=[edit["source"]])
        if not fresh:
            return None
        paths = ImageClient(dashscope_api_key=project_dashscope_key()).generate_image(
            prompt=edit["prompt"],image_paths=[source["media"]],model=data["image_it2i_model"],
            save_dir=str(folder),session_id=data["session_id"],video_ratio=data.get("video_ratio","16:9"),resolution="2K")
        if not paths or not Path(paths[0]).is_file():
            return None
        close(self.store, slot, path=Path(paths[0]).resolve())
        return str(Path(paths[0]).resolve())

    def reselect(self,job,event):
        d=job["data"]
        design=deepcopy(d["design"])
        look,path=event["data"]["look"],event["data"]["path"]
        asset=next(a for rows in design.values() for a in rows if a["id"]==look)
        asset.setdefault("versions",[]).append(path)
        edit=self.store.get(event["inputs"][0])["data"]
        asset.setdefault("records",{})[path]=dict(prompt=edit["prompt"],model=d["settings"]["image_it2i_model"],
            sources=[self.store.get(edit["source"])["data"]["path"]],repair_event=event["seq"])
        data=d["settings"]
        seg=d["segment"]
        return self.adapter.select_context(seg,d["rows"],dict(character_design=design),
            {(seg["scene_id"],k):v for k,v in d["notes"].items()},
            lambda p,q:inspect_reference(p,q,data),data["vlm_model"],
            lambda p:not data.get("non_graphic") or allowed_reference(p,data))

    def render_segment(self,job,event,resume):
        d=job["data"]
        decision=self.store.get(event["data"]["decision"])["data"]
        by_id={r["id"]:r for r in d["rows"]}
        rows=[dict(by_id[c["slot"]],selected=c["path"]) for c in decision["choices"]]
        prompt,params=video_request(d["segment"],rows,d["settings"],d["edit"])
        if decision["text"]:
            prompt += "\n<references>\n[Visual references used in this segment]\n"+"\n".join(decision["text"])+"\n</references>"
        folder=self.directory(job,"video")
        final=folder/"segment.mp4"
        pending=folder/"download.mp4"
        key=job["key"]
        from longvideoharness.repair.planning.attempt_budget import reserve, close
        attempt=self.store.latest("video_attempt",key)
        marker=self.store.latest("reference_reservation",key)
        slot=self.store.get(marker)["data"]["slot"] if marker else None
        if attempt:
            resume=True
            request=self.store.get(attempt)["data"].copy()
            prompt=request.pop("prompt")
            final=Path(request.pop("save_path"))
            params=request
        else:
            if resume:
                return None
            slot,fresh=reserve(self.store,"video",d["segment"]["segment_id"],"reference/"+key,
                               origin="missing_reference",limit=2,inputs=[event["seq"]],seconds=params.get("duration"))
            if not fresh:
                return None
            self.store.record("reference_reservation",key,dict(slot=slot),inputs=[slot])
            attempt=self.store.record("video_attempt",key,dict(params,save_path=str(final),prompt=prompt),
                                      inputs=[event["seq"],self.store.latest("segment_render",key)])
        def receipt(task_id):
            self.store.record("video_accepted",key,dict(task_id=task_id),inputs=[attempt])
        if not final.is_file():
            client=VideoClient(dashscope_api_key=project_dashscope_key())
            if resume:
                accepted=self.store.latest("video_accepted",key)
                if not accepted:
                    return None
                client.Dashscope_client.resume_video(self.store.get(accepted)["data"]["task_id"],str(pending))
            else:
                with capture_repair_receipt(receipt):
                    client.generate_video(prompt=prompt,save_path=str(pending),**params)
            pending.replace(final)
        close(self.store,slot,path=final)
        seg=d["segment"]
        native=dict(segment_id=seg["segment_id"],scene_id=seg["scene_id"],mode=seg["generation_mode"],params=params,
                    original_prompt=prompt,submitted_prompt=prompt,rewrite=None,
                    materials=[{k:r[k] for k in ("id","role","selected","brief")} for r in rows])
        seq=self.store.record("video_result",seg["segment_id"],dict(media=str(final.resolve()),path=str(final),native=native,decision=event["data"]["decision"]),
                              inputs=[self.store.latest("video_accepted",key) or attempt])
        self.store.record("clip_version",str(final.resolve()),dict(media=str(final.resolve())),inputs=[seq])
        return seq


def main():
    parser=argparse.ArgumentParser(description="Resume a persisted Adaptive missing-reference job from the backend directory")
    parser.add_argument("session",type=Path)
    parser.add_argument("request",type=int)
    args=parser.parse_args()
    store=Harness(args.session)
    result=MissingReferenceRepair(store,ProductionServices(VideoClaw(store,Path.cwd()))).run(args.request)
    print(result["data"])
