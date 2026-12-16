"""Read the exact frozen upstream generation inputs; never resample cases."""
import hashlib
import json
from copy import deepcopy
from pathlib import Path


def load(path):
    return json.loads(path.read_text())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verified_case(batch, key):
    entries = {c["key"]:c for c in load(batch/"manifest.json")["cases"]}
    entry = entries[key]
    folder = batch/"inputs"/key
    hashes = load(batch/"input_hashes.json")
    files = ["canonical.json","request.json"]
    if entry["benchmark"]=="msvbench":
        files.append("script_intervention.json")
    if {p.name for p in folder.glob("*.json")} != set(files):
        raise ValueError(f"{key}: unexpected inputs")
    for filename in files:
        path=folder/filename
        if digest(path)!=hashes[str(path.relative_to(batch))]:
            raise ValueError(f"Frozen input differs: {path}")
    canonical=load(folder/"canonical.json")
    for path,expected in canonical["source_hashes"].items():
        if digest(Path(path))!=expected:
            raise ValueError(f"Dataset differs: {path}")
    for ref in canonical["references"]:
        if digest(Path(ref["path"]))!=ref["sha256"]:
            raise ValueError(f"Reference differs: {ref['path']}")
    return entry,canonical,load(folder/"request.json"),load(folder/files[2]) if len(files)>2 else None


def episode_timing(canonical):
    # The published duration of a DirectorBench case is for its single film.
    seconds = canonical.get("original_record", {}).get("duration_sec")
    # Published JSON contains both 60 and 60.0. Do not round fractional targets.
    if isinstance(seconds, float) and seconds.is_integer():
        seconds = int(seconds)
    return {"episode_target_duration_s": seconds} if seconds is not None else {}


def import_msv(script, canonical):
    """Derive scene metadata from published clip grouping; retain imported text and IDs."""
    from core.production import catalog
    script = deepcopy(script)
    script["asset_planning_pending"] = True
    assets=catalog(script)
    for ref in canonical["references"]:
        entity = ref["character_id"]
        base = next(a for a in assets.values() if a["entity_id"] == entity and not a["base"])
        base.setdefault("source_refs", []).append(dict(path=ref["path"], sha256=ref["sha256"],
                                                       purpose=base["name"] + "的身份与外观"))
    ep=script["episodes"][0]
    lines=ep["content"].splitlines()
    from core.entity_intake import msv_action
    clues = dict(characters={}, locations={}, actions={})
    shot_number = 0
    cursor=0
    scenes=[]
    for n,scene in enumerate(canonical["original_script"]["script"],1):
        end=cursor+2+len(scene["clips"])
        block=lines[cursor:end]
        if len(block)!=2+len(scene["clips"]) or not block[0].startswith(f"第1集-第{n}场 "):
            raise ValueError("Frozen MSV scene header mismatch")
        source_id = scene["environment"]
        setting = "set_" + str(source_id)
        cast = sorted({"char_"+str(cid) for clip in scene["clips"] for cid in clip.get("characters", [])})
        scene_id = f"sc_01_{n:02d}"
        clues["locations"].setdefault(setting, []).append(scene_id)
        shot_ids = []
        for clip in scene["clips"]:
            shot_number += 1
            shot_id = f"shot_{shot_number:03d}"
            shot_ids.append(shot_id)
            for cid in clip.get("characters", []):
                clues["characters"].setdefault("char_" + str(cid), []).append(shot_id)
            clues["actions"][shot_id] = msv_action(clip["description"])
        scenes.append(dict(scene_id=scene_id, shot_ids=shot_ids, location=assets[setting+"_00"]["name"],
                           source_environment_id=source_id, source_setting_id=setting, cast_ids=cast,
                           content="\n".join(block),start_line=cursor+1,end_line=end))
        cursor=end
    if cursor!=len(lines):
        raise ValueError("Frozen MSV scene coverage mismatch")
    ep["scenes"]=scenes
    script["entity_clues"] = clues
    script["material_register"] = [dict(kind="image", role="visual", entity_id=asset["entity_id"],
                                         name=Path(ref["path"]).name, sha256=ref["sha256"], purpose=ref["purpose"])
                                   for asset in assets.values() for ref in asset.get("source_refs", [])]
    script["asset_catalog"]=assets
    return script
