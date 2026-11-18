"""Read the exact frozen upstream generation inputs; never resample cases."""
import hashlib
import json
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


def import_msv(script, canonical):
    """Derive scene metadata from published clip grouping; retain imported text and IDs."""
    from core.production import catalog
    assets=catalog(script)
    refs={r["character_id"]:r for r in canonical["references"]}
    for look in assets.values():
        if look["group"]=="characters":
            ref=refs[look["entity_id"]]
            look.update(reference_file=ref["path"],reference_sha256=ref["sha256"])
    ep=script["episodes"][0]
    lines=ep["content"].splitlines()
    cursor=0
    scenes=[]
    for n,scene in enumerate(canonical["original_script"]["script"],1):
        end=cursor+2+len(scene["clips"])
        block=lines[cursor:end]
        if len(block)!=2+len(scene["clips"]) or not block[0].startswith(f"第1集-第{n}场 "):
            raise ValueError("Frozen MSV scene header mismatch")
        setting="set_"+str(scene["environment"])
        cast={"char_"+str(cid) for clip in scene["clips"] for cid in clip.get("characters",[])}
        scene_assets=[k for k,v in assets.items() if v["entity_id"] in cast|{setting}]
        scenes.append(dict(scene_id=f"sc_01_{n:02d}",setting_id=setting,assets=scene_assets,
                           content="\n".join(block),start_line=cursor+1,end_line=end))
        cursor=end
    if cursor!=len(lines):
        raise ValueError("Frozen MSV scene coverage mismatch")
    ep["scenes"]=scenes
    script["asset_catalog"]=assets
    return script
