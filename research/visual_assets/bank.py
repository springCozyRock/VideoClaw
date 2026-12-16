"""Read frozen designs, with no production engine or model dependency."""
import hashlib
import json
from pathlib import Path

GROUPS = ("characters", "settings", "props")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def verified(path, expected):
    data = path.read_bytes()
    if digest(data) != expected:
        raise ValueError(f"Fingerprint mismatch: {path.name}")
    return data


def inside(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"Outside supplied root: {name}")
    return path


def media_path(root, name):
    # VideoClaw's code/ can be a symlink to preserved media.
    path = (root / name).resolve()
    if not any(path.is_relative_to(p.resolve()) for p in (root, root / "code" / "result" / "image")):
        raise ValueError("Media outside supplied root")
    return path


def inspect_bank(payload, media):
    """Keep missing looks in denominators. Only selected bytes enter the assessment."""
    body = payload.get("payload", payload)
    plan = body.get("asset_plan") or {}
    rows = {}
    for group in GROUPS:
        for row in body.get(group, []):
            key = row["id"]
            if key in rows:
                raise ValueError(f"Duplicate look {key}")
            rows[key] = (group, row)
    catalog = plan.get("asset_catalog") or {
        key: dict(row, group=group) for key, (group, row) in rows.items()}
    if not catalog or set(rows) - set(catalog):
        raise ValueError("Missing asset catalog or unknown look")
    items = []
    pictures = []
    refs = []
    original = {}
    for key, asset in catalog.items():
        group, row = rows.get(key, (asset["group"], {}))
        if group not in GROUPS or group != asset["group"]:
            raise ValueError(f"Wrong group: {key}")
        selected = row.get("selected")
        item = dict(id=key, group=group, base=asset.get("base") or None,
                    links=[{k: link[k] for k in ("look_id", "use", "placement")}
                           for link in asset.get("prop_links", [])],
                    selected=bool(selected))
        items.append(item)
        if not selected:
            continue
        record = row["records"][selected]
        data = verified(media_path(media, selected), record["sha256"])
        item.update(sha256=record["sha256"], number=len(pictures)+1)
        pictures.append((item["number"], data))
        item["description"] = row.get("description") or asset.get("description", "")
        # Keep the source description for audits. Score the published design contract
        # instead of importing production prompts or rewarding duplicated props.
        target = plan.get("drawing_briefs", {}).get(key)
        if target and row.get("description", asset.get("description")) == asset.get("description"):
            item["drawing_design"] = target
        for link in item["links"]:
            if link["use"] == "reserve":
                link["name"] = catalog.get(link["look_id"], {}).get("name", "")
        item["sources"] = []
        for ref in row.get("source_refs", asset.get("source_refs", [])):
            key_hash = ref["sha256"]
            if key_hash not in original:
                label = "R" + str(len(refs)+1)
                refs.append((label, verified(media_path(media, ref["path"]), key_hash)))
                original[key_hash] = label
            item["sources"].append(dict(label=original[key_hash], sha256=key_hash,
                                        purpose=ref.get("purpose", "")))
    by_id = {i["id"]: i for i in items}
    issues = []
    for item in items:
        key = item["id"]
        base = item["base"]
        if base and (base not in by_id or by_id[base]["group"] != item["group"]):
            issues.append([key, "invalid_base", base])
        needs = [base] if base else []
        for link in item["links"]:
            ref = link["look_id"]
            if by_id.get(ref, {}).get("group") != "props" or link["use"] not in ("reserve", "match"):
                issues.append([key, "invalid_link", ref])
            if link["use"] == "match":
                needs.append(ref)
        if item["selected"]:
            rec = rows[key][1]["records"][rows[key][1]["selected"]]
            for other in needs:
                target = by_id.get(other, {})
                if not target.get("selected"):
                    issues.append([key, "missing_parent", other])
                elif target["sha256"] not in (rec.get("source_hashes") or {}).values():
                    issues.append([key, "check_lineage", other])
    scenes = []
    for sid, scene in plan.get("scenes", {}).items():
        ids = scene.get("assets", [])
        missing = [k for k in ids if not by_id.get(k, {}).get("selected")]
        scenes.append(dict(scene=sid, requested=ids, missing=missing,
                           covered=bool(ids) and not missing))
    return dict(style=plan.get("visual_style", ""), assets=items, scenes=scenes,
                dependency_flags=issues), pictures, refs


def blinded(bank):
    """Explicit allow-list. Do not leak old verdicts, fixes, prompts or file names."""
    ids = {row["id"]: row["number"] for row in bank["assets"] if row["selected"]}
    shown = []
    for row in bank["assets"]:
        if not row["selected"]:
            continue
        links = []
        for link in row["links"]:
            number = ids.get(link["look_id"])
            if number or link["use"] == "reserve":
                info = dict(item=number, use=link["use"], placement=link["placement"])
                if link.get("name"):
                    info["name"] = link["name"]
                links.append(info)
        shown.append(dict(number=row["number"], kind=row["group"],
                          design=row.get("drawing_design", row["description"])[:650], base=ids.get(row["base"]),
                          links=links, originals=[dict(label=v["label"], purpose=v["purpose"])
                                                  for v in row["sources"]]))
    together = [list(dict.fromkeys(ids[k] for k in scene["requested"] if k in ids))
                for scene in bank["scenes"]]
    return dict(style=bank["style"], designs=shown, same_scene=[s for s in together if len(s)>1])


def coverage_gaps(bank):
    """How often an absent look is the only missing requirement, without judging the image."""
    from collections import Counter
    counts = Counter()
    for scene in bank["scenes"]:
        gap = set(scene["missing"])
        if len(gap) == 1:
            counts.update(gap)
    return dict(counts.most_common())


def summarize(bank):
    rows = bank["assets"]
    return dict(requested=len(rows), selected=sum(r["selected"] for r in rows),
                scenes=len(bank["scenes"]), covered=sum(s["covered"] for s in bank["scenes"]),
                all_selected=all(r["selected"] for r in rows))
