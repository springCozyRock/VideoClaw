"""Recover failed MovieAgent plans by revising only invalid canonical shot IDs."""
import copy
import fcntl
import hashlib
import json
import re
from pathlib import Path
import movieagent_msvbench as m

MARKER = re.compile(r"\[SOURCE_SHOT_(\d+)\]")
NARRATION = {"Narrator", "Narration", "Voiceover", "Voice-over", "旁白", "画外音"}


def valid(shot, idx, names):
    if not isinstance(shot, dict):
        return False
    visual = shot.get("Plot/Visual Description")
    boxes = shot.get("Involving Characters")
    dialogue = shot.get("Subtitles")
    return (isinstance(visual, str) and MARKER.findall(visual) == [f"{idx:03d}"]
            and all(isinstance(shot.get(k), str) and shot[k].strip() for k in ("Shot Type","Camera Movement"))
            and isinstance(boxes, dict) and set(boxes) <= names
            and isinstance(dialogue, dict) and set(dialogue) <= names | NARRATION)


def revise(provider, source, original, cast, idx, expected):
    instruction = ("Consolidate these MovieAgent drafts for ONE benchmark shot into one continuous shot. "
        "Preserve the official action, camera, dialogue, language and silence. Keep extras in the "
        "visual description. Only use canonical names in Involving Characters, mapping true aliases "
        "to the canonical names. Use empty boxes for a shot of extras only. Only canonical names or "
        "Narrator may speak in Subtitles. Return one JSON object with Involving Characters (name to "
        "normalized box), Plot/Visual Description (begin with the provided marker exactly once), "
        "Shot Type, Camera Movement, Subtitles (object), Coarse Plot and Emotional Enhancement.")
    messages = [dict(role="system",content=instruction),dict(role="user",content=json.dumps(dict(
        source_marker=f"[SOURCE_SHOT_{idx:03d}]",benchmark=source,cast=cast,drafts=original),ensure_ascii=False))]
    names = {c["name"] for c in cast}
    for attempt in range(3):
        response = provider.chat(messages, sample_index=attempt)
        try:
            shot = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", response.strip()))
        except (AttributeError,ValueError):
            continue
        if isinstance(shot,dict) and isinstance(shot.get("Involving Characters"),dict):
            boxes=shot["Involving Characters"]
            extras=set(boxes)-names
            visual=str(shot.get("Plot/Visual Description","")).casefold()
            if expected <= boxes.keys() and all(extra.casefold() in visual for extra in extras):
                shot["Involving Characters"]={name:box for name,box in boxes.items() if name in names}
        if valid(shot,idx,names):
            return shot
    raise ValueError(f"Unable to validate revision for source shot {idx}")


def prepare_recovery(story):
    run=m.OUT/"MovieAgent"/story
    log=run/"plan_repair"
    log.mkdir(exist_ok=True)
    with (run/"adapter.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        plan=run/"native/Step_3_shot_results.json"
        if (log/"applied.json").exists():
            if m.sha(plan)!=m.read(log/"applied.json")["after"]:
                raise ValueError("Unexpected revised plan digest")
            return
        if (run/"export.json").exists() or any((run/"shots").glob("*/video.mp4")):
            raise ValueError("Repair requires a planning failure before media submission")
        cfg=m.read(run/"config.json")
        cast=m.read(run/"inputs/cast.json")
        bank={str(c["id"]):c["name"] for c in m.read(run/"inputs/original.json")["characters"]}
        names={c["name"] for c in cast}
        backup=log/"original_plan.json"
        if not backup.exists():
            m.save(backup,m.read(plan))
        data=m.read(backup)
        entries=m.movie.collect_shots(data)
        groups={}
        for sub,scene,key,shot in entries:
            indices=set(MARKER.findall(shot["Plot/Visual Description"]))
            if len(indices)!=1:
                raise ValueError("Ambiguous source shot")
            idx=int(indices.pop())
            groups.setdefault(idx,[]).append((sub,scene,key,shot))
        removed=[]
        for idx in list(groups):
            if idx >= len(cfg["shots"]):
                for sub,scene,key,_ in groups.pop(idx):
                    del data["Sub-Script"][sub]["Scene Annotation"]["Scene"][scene]["Shot Annotation"]["Shot"][key]
                removed.append(idx)
        if list(groups)!=list(range(len(cfg["shots"]))):
            raise ValueError("Missing or reordered source shots")
        provider=m.planning_provider(cfg,run)
        changed=[]
        for idx,parts in groups.items():
            if len(parts)==1 and valid(parts[0][3],idx,names):
                continue
            target=log/f"shot_{idx+1:02}.json"
            if target.exists():
                revised=m.read(target)
            else:
                source=cfg["shots"][idx]
                expected={bank[str(i)] for i in source["characters"]}
                revised=revise(provider,source,[p[3] for p in parts],cast,idx,expected)
                m.save(target,revised)
            assert valid(revised,idx,names)
            for order,(sub,scene,key,_) in enumerate(parts):
                slots=data["Sub-Script"][sub]["Scene Annotation"]["Scene"][scene]["Shot Annotation"]["Shot"]
                if order==0:
                    slots[key]=revised
                else:
                    del slots[key]
            changed.append(idx+1)
        m.movie.validate_shots(data,cfg,cast)
        m.save(plan,data)
        m.save(log/"applied.json",dict(before=m.sha(backup),after=m.sha(plan),changed_shots=changed,
                                      removed_out_of_range_markers=removed, repair_script=m.sha(Path(__file__))))
        print(story,"validated",len(groups),"shots; revised",changed,flush=True)


if __name__=="__main__":
    import sys
    prepare_recovery(sys.argv[1])
