"""One physical item may have a detail view and a single place in a wider design."""


def coordinate_props(catalog, scenes):
    """Resolve look IDs, never infer identity from substrings of descriptions."""
    for key, asset in catalog.items():
        links = asset.get("prop_links", [])
        if not isinstance(links, list) or (links and asset["group"] == "props"):
            raise ValueError(f"{key}: only characters and settings can have a list of prop_links")
        seen = set()
        normalized = []
        for link in links:
            if not isinstance(link, dict) or not isinstance(link.get("look_id"), str):
                raise ValueError(f"{key}: a prop link needs a look_id")
            ref = link["look_id"]
            prop = catalog.get(ref)
            if not prop or prop["group"] != "props" or prop["entity_id"] in seen:
                raise ValueError(f"{key}: choose one existing look per linked prop, received {ref}")
            seen.add(prop["entity_id"])
            placement = link.get("placement")
            if link.get("use") not in ("match", "reserve") or not isinstance(placement, str) or not placement.strip():
                raise ValueError(f"{key}/{ref}: supply match or reserve and a physical placement")
            normalized.append(dict(look_id=ref, use=link["use"], placement=placement.strip()))
        if normalized:
            asset["prop_links"] = normalized

    for scene in scenes:
        keys = scene["assets"]
        props = [key for key in keys if catalog[key]["group"] == "props"]
        owners = {}
        for key in keys:
            asset = catalog[key]
            if asset["group"] == "props":
                continue
            linked = set()
            for link in asset.get("prop_links", []):
                prop = catalog[link["look_id"]]["entity_id"]
                linked.add(prop)
                if link["use"] == "match":
                    ref = link["look_id"]
                    owner = asset["entity_id"]
                    if owners.setdefault(prop, owner) != owner:
                        raise ValueError(f"{prop} cannot be fixed to both {owners[prop]} and {owner} in the same scene")
                    if any(catalog[p]["entity_id"] == prop and p != ref for p in props):
                        raise ValueError(f"{key} fixes {ref} in place. Use its matching detail or another owner look.")
            # Independently staged items should not also be baked into a reusable set.
            if asset["group"] == "settings" and asset["entity_id"] == scene.get("setting_id"):
                for ref in props:
                    prop = catalog[ref]["entity_id"]
                    if prop not in linked:
                        asset.setdefault("prop_links", []).append(
                            dict(look_id=ref, use="reserve", placement="Staged separately in the shot.")
                        )
                        linked.add(prop)


def prop_context(asset, catalog):
    return [dict(link, name=catalog[link["look_id"]]["name"])
            for link in asset.get("prop_links", [])]


def prop_sources(links, rows):
    result = []
    for link in links:
        if link["use"] == "match":
            prop = rows[link["look_id"]]
            purpose = (f"Use this design exactly once for {link['name']}. {link['placement']} "
                       "Match silhouette, material, markings and relative size. Ignore its background.")
            result.append(dict(name=link["name"], selected=prop.get("selected"), purpose=purpose))
    return result


def bind_shared_details(sources, catalog):
    """Mark two views of a single object before frame and video prompts are compiled."""
    selected = {item["look_id"] for item in sources}
    items = [s["look_id"] for s in sources if catalog[s["look_id"]]["group"] == "props"]
    for item in sources:
        item.pop("detail_looks", None)
        item.pop("staged_looks", None)
        links = catalog[item["look_id"]].get("prop_links", [])
        reserved = {catalog[link["look_id"]]["entity_id"] for link in links if link["use"] == "reserve"}
        staged = [key for key in items if catalog[key]["entity_id"] in reserved]
        if staged:
            item["staged_looks"] = staged
        details = [link["look_id"] for link in links
                   if link["use"] == "match" and link["look_id"] in selected]
        if details:
            item["detail_looks"] = details


def shared_views(sources, label="Image "):
    """Number the actual attachments after filtering out off-screen actors."""
    labels = {item["look_id"]: f"{label}{i}" for i, item in enumerate(sources, 1) if "look_id" in item}
    fixed = {ref for item in sources for ref in item.get("detail_looks", [])}
    notes = [f"{labels[ref]} details the same object in {label}{i}. Show it once."
             for i, item in enumerate(sources, 1)
             for ref in item.get("detail_looks", []) if ref in labels]
    staged = {ref for item in sources for ref in item.get("staged_looks", [])} - fixed
    separate = [value for key, value in labels.items() if key in staged]
    if separate:
        notes.append("Separately staged designs: " + ", ".join(separate) +
                     ". Follow the shot for visibility, count and placement. Preserve each item's "
                     "identity through movement or handover. Avoid duplicate copies.")
    return notes


def reserve_entries(catalog):
    """Limit the conflict check to designs that must leave a movable object out."""
    entries = {}
    for key, asset in catalog.items():
        separate = {link["look_id"]: catalog[link["look_id"]]["name"]
                    for link in asset.get("prop_links", []) if link["use"] == "reserve"}
        if separate:
            entries[key] = dict(description=asset["description"], separate=separate)
    return entries


def ownership_candidates(catalog, scenes):
    """Only consider co-staged details or explicitly declared reservations."""
    entries = reserve_entries(catalog)
    props = {k: a for k, a in catalog.items() if a["group"] == "props"}
    if not props:
        return {}
    for sid, scene in (scenes or {"": {"assets": list(catalog)}}).items():
        keys = scene["assets"]
        details = [k for k in keys if k in props]
        for key in keys:
            owner = catalog[key]
            if owner["group"] == "props" or not details:
                continue
            fixed = {props[l["look_id"]]["entity_id"] for l in owner.get("prop_links", [])
                     if l["use"] == "match"}
            refs = {k: props[k]["name"] for k in details if props[k]["entity_id"] not in fixed}
            if not refs:
                continue
            row = entries.setdefault(key, dict(description=owner["description"], separate={}))
            row["separate"].update(refs)
            if sid and owner["group"] == "characters" and scene.get("appearance"):
                row.setdefault("scenes", {})[sid] = dict(items=list(refs), appearance=scene["appearance"])
    for key, row in entries.items():
        row.update(name=catalog[key]["name"], group=catalog[key]["group"], has_source=bool(catalog[key].get("source_refs")))
        row["details"] = {ref: props[ref]["description"] for ref in row["separate"]}
    return entries


def reservation_request(entries):
    """Index possible overlaps. A shared term is only a retrieval cue."""
    import re
    proposals = []
    for key, entry in entries.items():
        for ref, name in entry["separate"].items():
            details = entry["details"][ref]
            # A named personal object cannot erase another character's similar belongings.
            if (entry["group"] == "characters" and entry["name"] not in name
                    and any(t["group"] == "characters" and len(t["name"]) >= 2 and t["name"] in name
                            for t in entries.values())):
                continue
            terms = name + " " + details[:100]
            words = set(re.findall(r"[a-zA-Z]{4,}", terms.lower()))
            han = set(re.findall(r"[\u3400-\u9fff]", name))
            pairs = set(re.findall(r"(?=([\u3400-\u9fff]{2}))", terms))
            def overlaps(text):
                return (words.intersection(re.findall(r"[a-zA-Z]{4,}", text.lower()))
                        or han.intersection(text) or any(word in text for word in pairs))

            def add(text, task):
                proposals.append(dict(number=len(proposals)+1, owner=key, item=ref, name=entry["name"],
                                      prop=name, design=details[:140], task=task, excerpt=text))

            for part in re.split(r"(?<=[，,。；;!?！？])|(?<=\.)\s+", entry["description"]):
                if overlaps(part):
                    add(part.strip(), "design")
            if entry.get("has_source"):
                for scene in entry.get("scenes", {}).values():
                    if ref in scene["items"] and overlaps(scene["appearance"]):
                        add(scene["appearance"], "source")
    return proposals


def proposed_exclusions(entries, proposals, answer):
    """Only allow second review of a valid owner, detail and indexed source excerpt."""
    seen = set()
    for vote in answer["confirmed"]:
        index = vote.get("number") if isinstance(vote, dict) else None
        if type(index) is not int or not 1 <= index <= len(proposals) or index in seen:
            continue
        seen.add(index)
        row = proposals[index-1]
        text = row["excerpt"]
        context = entries[row["owner"]]["description"] if row["task"] == "design" else text
        yield dict(row, context=context)


def apply_reservations(catalog, entries, proposals, answer, first=None):
    """Edit only the drawing instructions. Keep the screenplay and the owner record intact."""
    import re
    edits = {}
    accepted = []
    initial = {vote.get("number"): vote.get("quote") for vote in (first or {}).get("confirmed", [])
               if isinstance(vote, dict) and type(vote.get("number")) is int}
    allowed = {row["number"]: row for row in proposals}
    for vote in answer["confirmed"]:
        index = vote.get("number") if isinstance(vote, dict) else None
        if type(index) is not int or index not in allowed:
            continue
        row = allowed[index]
        key, ref = row["owner"], row["item"]
        if row["task"] == "design":
            original = entries[key]["description"]
            quote = vote.get("quote")
            if not isinstance(quote, str) or len(quote.strip()) < 2 or quote not in original:
                continue
            # A second reader can expand a noun to an entire clause, losing both its
            # surroundings. Keep the smaller agreed span and just its joining word.
            narrow = initial.get(index)
            if (quote == row["excerpt"] and isinstance(narrow, str) and len(narrow.strip()) >= 2
                    and quote.count(narrow) == 1):
                left, _, right = quote.partition(narrow)
                if re.search(r"\w", left) and re.search(r"\w", right):
                    join = re.match(r"\s+(and|or|plus)\s+", right, re.I)
                    lead = re.search(r"\b(and|with|beside|near|around|plus|by)\s+$", left, re.I)
                    quote = narrow + join[0] if join else (lead[0] if lead else "") + narrow
            if re.search(r"\b(no|not|without|absent|omit|exclude|empty|unless)\b|没有|不含|不画|未放|留空",
                         row["excerpt"] + " " + quote, re.I):
                continue
            if re.search(r"[。！？!?]|\.(?:\s|$)", quote.strip()[:-1]):
                continue
            # Restrict substitutions to the indexed clause, even when the phrase recurs.
            positions = [m.start() for m in re.finditer(re.escape(row["excerpt"]), original)]
            for m in re.finditer(re.escape(quote), original):
                if not any(m.start() < i+len(row["excerpt"]) and i < m.end() for i in positions):
                    continue
                edits.setdefault(key, []).append((m.start(), m.end(), ref))
        else:
            accepted.append((key, ref))
    changes = {}
    for key, spans in edits.items():
        original = entries[key]["description"]
        # Union overlapping intervals in original coordinates before changing any text.
        pieces = []
        end = 0
        for start, stop, _ in sorted(spans):
            if start >= end:
                pieces.append(original[end:start])
            end = max(end, stop)
        text = " ".join([*pieces, original[end:]]).strip()
        if len(text) < len(original)/2:
            continue
        text = re.sub(r"[,;，；]?\s+([.。；，,;])", r"\1", text)
        changes[key] = re.sub(r" {2,}", " ", text).strip(" ,，;；")
        accepted.extend((key, ref) for _, _, ref in spans)
    for key, ref in accepted:
        links = catalog[key].setdefault("prop_links", [])
        if not any(catalog[l["look_id"]]["entity_id"] == catalog[ref]["entity_id"] for l in links):
            links.append(dict(look_id=ref, use="reserve", placement="Staged separately in the shot."))
    return changes
