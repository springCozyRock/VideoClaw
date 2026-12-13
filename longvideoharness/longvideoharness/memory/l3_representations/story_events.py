"""Two queries over shot-level events. Position and transcript sequence are independent."""
from longvideoharness.memory.l4_transcripts.store import encode, unpack
from . import spatial


def participants(shot, assets):
    """A segment binding is available evidence, not proof of a character's presence."""
    looks = {a["key"]: a["data"]["entity"] for a in assets}
    visible = None
    if "visible_cast" in shot:
        visible = list(dict.fromkeys(c["entity_id"] for c in shot["visible_cast"]))
    actions = []
    for beat in shot.get("performance_beats", []):
        actor = looks.get(beat.get("actor_look_id"))
        actions.append(dict(beat, entity_id=actor))
    entities = list(visible or [])
    for action in actions:
        actor = action["entity_id"]
        if actor and actor not in entities and visible is None:
            entities.append(actor)
    return visible, actions, entities


def _planned(store, cutoff):
    with store.connect() as db:
        # A replacement board may omit entire units. Do not resurrect those units.
        boards = dict(db.execute("""
            SELECT key,max(seq) FROM events WHERE seq<=?
            AND kind IN ('storyboard_draft','storyboard_reviewed','storyboard_saved')
            GROUP BY key""", (cutoff,)))
        rows = db.execute("""
            SELECT * FROM events WHERE seq IN (
              SELECT max(seq) FROM events WHERE kind='story_event' AND seq<=? GROUP BY key
            )""", (cutoff,))
        for row in rows:
            e = unpack(row)
            d = e["data"]
            if "board" in d and boards.get(d["segment"], d["board"]) != d["board"]:
                continue
            # Legacy VideoClaw records used all segment references as entities.
            entities = [] if "asset_refs" in d and "visible_cast" not in d else e["entities"]
            yield dict(seq=e["seq"], position=e["position"], scene=d.get("scene"),
                       entities=entities, state="planned", text=d.get("summary", ""),
                       actions=d.get("actions", []), visible_cast=d.get("visible_cast"))


def _events(store, as_of):
    cutoff, snapshots = spatial._snapshot(store, as_of)
    rows = list(_planned(store, cutoff))
    for event in snapshots:
        data = event["data"]
        for fact in data["facts"]:
            ref = data["evidence"][fact["evidence"]]
            rows.append(dict(seq=event["seq"], position=event["position"], scene=data["scene"],
                             entities=list(fact["roles"]), roles=fact["roles"], text=fact["text"],
                             state="unknown" if fact["state"] == "unclear" else fact["state"],
                             reference=ref))

    def ordering(row):
        pos = tuple(row["position"])
        if len(pos) == 2 and "reference" in row:
            pos += (float("inf"),)
        return pos, row.get("reference", {}).get("seconds", 0), row["seq"]
    return cutoff, sorted(rows, key=ordering, reverse=True)


def retrieve(store, *, task, entities=(), position=(), as_of=None, scene=None, budget=5000):
    """Timeline matches one entity. Story events require all specified participants."""
    wanted = set(entities)
    if task == "entity_timeline" and len(wanted) != 1:
        raise ValueError("entity_timeline needs exactly one entity")
    if budget < 2:
        raise ValueError("budget must allow an empty list")
    cutoff, rows = _events(store, as_of)
    items = []
    used = 2
    for row in rows:
        if scene is not None and row["scene"] != scene:
            continue
        if position and tuple(row["position"]) > tuple(position):
            continue
        if len(position) > 2 and "reference" in row and tuple(row["position"]) == tuple(position[:2]):
            continue
        if not wanted.issubset(row["entities"]):
            continue
        used += len(encode(row)) + (2 if items else 0)
        if used > budget:
            return dict(task=task, as_of=cutoff, items=items[::-1], gaps=[dict(seq=row["seq"], reason="budget")])
        items.append(row)
    return dict(task=task, as_of=cutoff, items=items[::-1], gaps=[])


def related(store, entities, position, scene, cutoff):
    """Only earlier shots and completed earlier segments can inform this shot."""
    wanted = set(entities)
    _, events = _events(store, cutoff)
    for row in events:
        if scene is not None and row["scene"] != scene:
            continue
        pos = row["position"]
        if not pos or tuple(pos) >= tuple(position[:len(pos)]) or pos[0] != position[0]:
            continue
        if wanted.intersection(row["entities"]):
            yield row
