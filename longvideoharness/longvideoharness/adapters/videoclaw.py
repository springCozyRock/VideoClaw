"""Translate native artifacts while retaining their versions and source fields."""
from pathlib import Path
import json

from ..dreaming import prepare
from ..dreaming.worker import schedule
from ..memory.l3_representations.story_events import participants
from ..memory.l3_representations.world_state.events import PHASES, normalize


class VideoClaw:
    def __init__(self, store, media_root, *, replay=False):
        self.replay = replay
        self.store = store
        self.media_root = Path(media_root).resolve()

    def media(self, path):
        return str((self.media_root / path).resolve()) if path else None

    def _visual_edit(self, row):
        if not row.get("user_visual_prompt"):
            return []
        return [self.store.record("user_edit", "visual/" + row["id"],
                                  dict(field="user_visual_prompt", value=row["user_visual_prompt"]))]

    def assets(self, artifact):
        selected = {}
        for group in ("characters","settings","props"):
            for row in artifact.get(group, []):
                key = row["id"]
                path = row.get("selected")
                data = dict(summary=row.get("description",""), media=self.media(path),
                            entity=row.get("entity_id",key), group=group, native=row)
                seq = self.store.record("asset",key,data,entities=[data["entity"]],
                                        inputs=self._visual_edit(row))
                if path:
                    self.store.after_artifact(seq, require_pass=not self.replay)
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
        source_ids = [self.store.record("source", f"{key}/{shot['unit_id']}",
                                        dict(text=shot.get("source_text","")), position=pos+[i], inputs=[script_seq] if script_seq else [])
                      for i,shot in enumerate(seg["shots"],1)]
        segment = self.store.record("storyboard_"+phase,key,seg,inputs=source_ids+ids+([decision] if decision else []),position=pos)
        story_ids = []
        for i,shot in enumerate(seg["shots"],1):
            visible, actions, entities = participants(shot, assets)
            relevant = [a for a in assets if a["data"]["group"] != "characters"
                        or visible is None or a["data"]["entity"] in visible]
            bindings = [dict(seq=a["seq"], description=a["data"]["summary"])
                        for a in relevant if a["data"]["group"] == "characters"]
            refs = [a["seq"] for a in relevant]
            event = dict(summary=shot["content"], unit=shot["unit_id"], character_bindings=bindings,
                         board=segment, segment=key, scene=seg.get("scene_id"), visible_cast=visible,
                         actions=actions, available_refs=ids, asset_refs=refs, phase=phase,
                         source_text=shot.get("source_text",""), source_field=f"shots[{i-1}].content")
            events = [normalize(**change) for change in shot.get("world_events", [])]
            for beat in actions:
                if beat.get("roles") and beat.get("phase") in PHASES and beat.get("action"):
                    events.append(normalize(beat["action"], beat["roles"], beat["phase"],
                                            beat.get("changes", ()), beat.get("event_id")))
            # A selected asset is not proof of presence. Only use an explicit shot binding.
            for person in shot.get("visible_cast", []):
                entity = person["entity_id"]
                bound = {a["key"] for a in relevant if a["data"]["entity"] == entity}
                look = person.get("look_id") or (next(iter(bound)) if len(bound) == 1 else None)
                if look in bound:
                    events.append(normalize("appearance", {"actor": entity}, "completed",
                                            [dict(entity=entity, field="look_id", value=look)]))
            if events:
                event["events"] = events
            if seg.get("continuity_id"):
                event["continuity_id"] = seg["continuity_id"]
            story_ids.append(self.store.record("story_event", f"{key}/{shot['unit_id']}", event,
                             inputs=[segment,source_ids[i-1],*refs],entities=entities,position=pos+[i]))
        if phase == "reviewed":
            self.store.after_artifact(segment, require_pass=True)
        return segment, story_ids

    def context(self, segments, selected, phase="draft", *, script_seq=None):
        # Reuse evidence across a whole-episode review, keeping shot-specific issues local.
        if script_seq:
            self.store.after_artifact(script_seq, require_pass=not self.replay)
        references, groups, inputs = {}, [], []
        for seg in segments:
            segment, shots = self.segment(seg,selected,phase,script_seq=script_seq)
            inputs.append(segment)
            shot_refs = []
            for seq in shots:
                ev = self.store.get(seq)
                ctx = self.store.before_step(
                    key=ev["key"], task="continuity_review", entities=ev["entities"],
                    references=ev["data"]["asset_refs"], position=ev["position"],
                    scene=ev["data"]["scene"], as_of=seq, budget=5000,
                    media_slots=len(ev["data"]["asset_refs"]))
                inputs.append(ctx["seq"])
                if ctx["gaps"]:
                    groups.append(dict(segment=seg["segment_id"],unit=ev["data"]["unit"],
                                       missing_evidence=ctx["gaps"],instruction="指定证据未进入上下文，相关结论待核实。"))
                for item in ctx["items"]:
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
            # Only link matching source units for a changed or directly supplied board.
            sources = []
            for shot in seg.get("shots", ()):
                unit = key + "/" + shot["unit_id"]
                ref = self.store.latest("source", unit)
                if ref and self.store.get(ref)["data"]["text"] == shot.get("source_text"):
                    sources.append(ref)
            parents = [self.store.record("storyboard_input", key, seg, inputs=sources)]
        for row in materials:
            previous = self.store.latest("asset",row.get("brief",{}).get("look_id",""))
            media = self.media(row.get("selected"))
            asset_inputs = [previous] if previous and self.store.get(previous)["data"]["media"]==media else []
            # A frame can be traced back independently of the later submitted video.
            if row.get("role") != "entity":
                asset_inputs.insert(0, parents[0])
            parents.append(self.store.record("material",row["id"],dict(native=row,media=media),
                                             inputs=asset_inputs + self._visual_edit(row)))
        if materials:
            self.store.after_artifact(parents[0], require_pass=not self.replay)
            for version in parents[1:]:
                self.store.after_artifact(version, require_pass=not self.replay)
        return parents

    def before_submit(self, context, request):
        """Check the exact ordered image slots immediately before a new submission."""
        event = self.store.get(context)
        if event["kind"] != "video_context":
            return  # Paid repair commands use a separate reservation and attachment check.
        expected = event["data"]
        if expected.get("supplements"):
            from .shot_video import validate_supplements
            validate_supplements(expected["supplements"])
        images = request.get("reference_image_paths") or [
            request[k] for k in ("image_path", "last_image_path") if request.get(k)]
        missing = [line for line in expected.get("text", []) if line not in request.get("prompt", "")]
        record = dict(expected=[self.media(p) for p in expected.get("media", [])],
                      actual=[self.media(p) for p in images], missing=missing)
        seq = self.store.record("submission_check", event["key"], record, inputs=[context])
        return self.store.after_artifact(seq, require_pass=True)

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
            self.store.after_artifact(seq, require_pass=not self.replay)
            parents.append(seq)
        seq = self.store.record("episode_video", str(video["episode"]),
                                dict(native=video, cuts=cuts), inputs=parents)
        self.store.after_artifact(seq)
        if not self.replay:
            self.store.schedule_dream()
        return seq

    def assembly(self, videos):
        versions = [self.episode(video) for video in videos if video.get("manifest")]
        if versions and len(versions) == len(videos):
            seq = self.store.record("short_drama", "selected",
                                    dict(episodes=[v["episode"] for v in videos]), inputs=versions)
            self.store.after_artifact(seq)
            return seq

    def video_context(self, seg, materials):
        """Use only bindings that match this segment and its exact selected references."""
        from ..memory.l1_context.video_references import describe
        return describe(self.store, seg, materials, self.media)

    def anticipate(self, segments, artifacts, extract, model):
        from longvideoharness.memory.l1_context.reference_selection import UnverifiedSceneEvidence, prepare_scene
        settings = {r["id"] for r in artifacts.get("character_design",{}).get("settings",[])}
        groups = {}
        visuals = {}
        for seg in segments:
            if seg["generation_mode"] != "multiref2v":
                continue
            for binding in seg["visual_plan"]["sources"]:
                look = binding["look_id"]
                if look in settings:
                    scope = (seg["scene_id"],look)
                    sources = groups.setdefault(scope,{})
                    for shot in seg["shots"]:
                        uid = seg["segment_id"]+"/"+shot["unit_id"]
                        sources[uid] = shot.get("source_text","")
                        visuals[uid] = shot.get("content","")
        script = self.store.record("script","script",artifacts["script_generation"])
        notes = {}
        for scope, sources in groups.items():
            scoped_visuals = {k:visuals[k] for k in sources}
            try:
                notes[scope] = prepare_scene(self.store,*scope,sources,extract,model,[script],visuals=scoped_visuals)
            except UnverifiedSceneEvidence as exc:
                key = "/".join(scope)
                parents = [self.store.latest(kind,key) for kind in ("scene_sources","scene_shot_visuals")]
                self.store.record("forecast_unresolved",key,dict(reason=str(exc),model=model),inputs=parents)
        return notes

    def select_context(self, seg, rows, artifacts, notes, inspect, model, eligible, *, protocol=None):
        from longvideoharness.memory.l1_context.reference_selection import applies_to_segment, candidate_version, decide
        assets = {r["id"]:r for group in ("characters","settings","props")
                  for r in artifacts["character_design"].get(group,[])}
        slots = []
        board = self.video_inputs(seg,[])[0]
        # Rebuild provider attachment order from the segment bindings, including repeated looks.
        remaining = list(rows)
        ordered = []
        for binding in seg["visual_plan"]["sources"]:
            row = next((r for r in remaining if r["brief"]==binding and r["role"]=="entity"),None)
            if row is None:
                raise ValueError("Missing Adaptive material slot for storyboard binding")
            remaining.remove(row)
            ordered.append(row)
        if remaining:
            raise ValueError("Unexpected material slots for Adaptive segment")
        for row in ordered:
            look = row["brief"]["look_id"]
            asset = assets[look]
            paths = list(dict.fromkeys([row.get("selected"),*row.get("versions",[]),
                                         asset.get("selected"),*asset.get("versions",[])]))
            # Prefer individually accepted versions. For ties retain the project's established look.
            paths.sort(key=lambda p: asset.get("records",{}).get(p,{}).get("review",{}).get("is_acceptable") is not True)
            versions = [candidate_version(self.store,self.media_root,look,p) for p in paths
                        if p and Path(self.media(p)).is_file() and eligible(p)]
            origins = []
            for version in versions:
                path = self.store.get(version)["data"]["path"]
                native = asset.get("records",{}).get(path)
                source = self.store.latest("asset",look)
                parents = [version]
                if source:
                    snapshot = self.store.get(source)["data"]["native"]
                    if path in snapshot.get("versions",[]) or path == snapshot.get("selected"):
                        parents.append(source)
                origins.append(self.store.record("reference_origin",str(version),
                    dict(look=look,path=path,record=native),inputs=parents))
            slots.append(dict(id=row["id"],look=look,candidates=versions,origins=origins))
        scoped = {look:seq for (scene,look),seq in notes.items() if scene==seg["scene_id"]
                  and applies_to_segment(self.store.get(seq)["data"], seg)}
        return decide(self.store,seg,board,slots,scoped,inspect,model,**({"protocol":protocol} if protocol else {}))

    def at_time(self, episode, seconds):
        """Locate a cut in the concat manifest, using measured input container durations."""
        import math
        import subprocess
        from longvideoharness.repair.verification.cut_observation import submitted_request
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("Expected a nonnegative episode time")
        seq = self.store.latest("episode_video",str(episode))
        if not seq:
            raise KeyError(episode)
        result = self.store.get(seq)
        start = 0.0
        for cut, clip in zip(result["data"]["cuts"],result["inputs"]):
            path = self.store.get(clip)["data"]["media"]
            length = float(subprocess.check_output(["ffprobe","-v","error","-show_entries","format=duration",
                           "-of","default=nw=1:nk=1",path],text=True))
            if start <= seconds < start+length:
                return dict(episode=seq,clip=clip,media=path,start=start,end=start+length,
                            offset=seconds-start,request=submitted_request(self.store,clip))
            start += length
        raise ValueError("Time outside the recorded episode")
