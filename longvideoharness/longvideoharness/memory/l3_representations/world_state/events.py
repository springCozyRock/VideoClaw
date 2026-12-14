"""Versioned, role-aware events. A common frame alone never establishes an action."""
from math import isfinite

from ...l4_transcripts.store import unpack

BOARDS = ("storyboard_saved", "storyboard_reviewed", "storyboard_draft")
PHASES = {"started", "ongoing", "completed", "unknown"}


def point(position):
    if len(position) != 3 or any(type(n) is not int or n < 1 for n in position):
        raise ValueError("Expected positive [episode, segment, shot] indices")
    return tuple(position)


def normalize(action, roles, phase, changes=(), event_id=None):
    if not isinstance(roles, dict) or not roles or not all(
            isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
            for k, v in roles.items()):
        raise ValueError("Expected role -> stable entity id")
    if phase not in PHASES or not isinstance(action, str) or not action.strip():
        raise ValueError("Expected an action and explicit event phase")
    updates = []
    for change in changes:
        if change["entity"] not in roles.values() or not change["field"]:
            raise ValueError("Only a participant's fields can change")
        updates.append(dict(entity=change["entity"], field=change["field"], value=change["value"]))
    if action == "transfer":
        if not {"giver", "receiver", "object"} <= roles.keys() or len(set(
                roles[k] for k in ("giver", "receiver", "object"))) != 3:
            raise ValueError("Transfer needs distinct giver, receiver and object")
        if any(c["field"] == "holder" for c in updates):
            raise ValueError("Transfer determines holder from phase and receiver")
        updates.append(dict(entity=roles["object"], field="holder",
                            value=roles["receiver"] if phase == "completed" else None))
    return dict(action=action, roles=dict(roles), phase=phase, changes=updates, event_id=event_id)


def record(store, *, segment, position, scene, source, action, roles, phase,
           changes=(), event_id=None, seconds=None, continuity_id=None, uncertain=False):
    """Only a selected video can establish observations. A board records intent."""
    point(position)
    parent = store.get(source)
    if parent["key"] != segment:
        raise ValueError("Evidence belongs to a different segment")
    if parent["kind"] == "clip_selection":
        if type(seconds) not in (int, float) or not isfinite(seconds) or seconds < 0:
            raise ValueError("An observation needs the selected clip timestamp")
        state = "unknown" if uncertain else "observed"
    elif parent["kind"] in BOARDS:
        state = "planned"
    else:
        raise ValueError("Expected selected clip or board evidence")
    if store.latest(parent["kind"], segment) != source:
        raise ValueError("Superseded evidence")
    data = normalize(action, roles, phase, changes, event_id)
    data.update(segment=segment, scene=scene, state=state, seconds=seconds,
                continuity_id=continuity_id)
    identity = event_id or (action, sorted(roles.items()))
    key = f"{segment}/{position[2]}/{identity}/{phase}/{source}/{seconds}"
    return store.record("world_event", key, data, inputs=[source], position=position,
                        entities=roles.values())


def snapshot(store, as_of=None):
    """Pin one production cutoff. Read no video bytes, prompts or rejected takes."""
    kinds = (*BOARDS, "story_event", "world_event", "spatial_segment", "clip_selection",
             "spatial_board", "asset", "visual_view")
    with store.connect() as db:
        db.execute("BEGIN")
        end = db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
        cutoff = end if as_of is None else min(end, as_of)
        sql = "SELECT * FROM events WHERE seq IN (SELECT max(seq) FROM events WHERE seq<=? " \
              "AND kind IN (" + ",".join("?" for _ in kinds) + ") GROUP BY kind,key) ORDER BY seq"
        rows = [unpack(r) for r in db.execute(sql, (cutoff, *kinds))]
    boards = {r["key"]: r["seq"] for r in rows if r["kind"] in BOARDS}
    live = {r["seq"] for r in rows if r["kind"] not in BOARDS or boards[r["key"]] == r["seq"]}
    # A stale co-participant or source must not silently survive a board/asset change.
    for r in rows:
        kind, data = r["kind"], r["data"]
        if kind == "story_event" and (data.get("board") != boards.get(data.get("segment"))
                                      or not set(data.get("asset_refs", ())) <= live):
            live.discard(r["seq"])
        if kind in ("visual_view", "world_event", "spatial_segment") and not set(r["inputs"]) <= live:
            live.discard(r["seq"])
    return cutoff, [r for r in rows if r["seq"] in live]


def project(rows):
    for row in rows:
        d, kind = row["data"], row["kind"]
        common = dict(seq=row["seq"], position=row["position"], scene=d.get("scene"),
                      continuity_id=d.get("continuity_id"))
        if kind == "world_event":
            yield dict(d, **common, source=row["inputs"][0])
        if kind == "story_event":
            for action in d.get("events", []):
                yield dict(action, **common, source=d["board"], state="planned")
        if kind == "spatial_segment":
            for fact in d["facts"]:
                ref = d["evidence"][fact["evidence"]]
                if fact["state"] == "planned":
                    continue
                state = "observed" if fact["state"] == "observed" else "unknown"
                # Spatial observations are segment exits, after all shots in this segment.
                relation = fact.get("event")
                if relation:
                    try:
                        action = normalize(**relation)
                    except (ValueError, KeyError, TypeError):
                        action = None
                    if action and set(action["roles"].values()) <= fact["roles"].keys():
                        yield dict(action, **common, state=state, source=ref["seq"], seconds=ref["seconds"])
                change = dict(entity=fact["subject"], field=fact["need"], value=fact["text"])
                yield dict(common, action=fact["need"], roles={"subject": fact["subject"]},
                           state=state, changes=[change], source=ref["seq"], seconds=ref["seconds"],
                           phase="unknown", participants=fact["roles"])


def select(rows, *, position, entities=(), roles=None, action=None, event_id=None,
           continuity_id=None, scene=None, phase=None):
    """Read the opening of a shot. Exclude its own result, future shots and other storylines."""
    start = point(position)
    matches = []
    # Once a declared break has occurred, later segments cannot revive the old continuity.
    boundary = max((tuple(r["position"][:2]) for r in rows if r["kind"] in BOARDS
                    and r["position"] and tuple(r["position"][:2]) <= start[:2]
                    and r["data"].get("continuity_id") == continuity_id
                    and (r["data"].get("time_jump") or r["data"].get("continuity_break"))),
                   default=())
    for event in project(rows):
        p = tuple(event["position"])
        if p >= start[:len(p)] or p[:2] < boundary:
            continue
        if continuity_id != event.get("continuity_id") or (not continuity_id and p[0] != start[0]):
            continue
        if scene is not None and event["scene"] != scene:
            continue
        if any(value is not None and event.get(key) != value
               for key, value in (("action", action), ("event_id", event_id), ("phase", phase))):
            continue
        if not set(entities).issubset(event["roles"].values()):
            continue
        if any(event["roles"].get(k) != v for k, v in (roles or {}).items()):
            continue
        matches.append(event)
    return sorted(matches, key=lambda e: (*e["position"][:2],
                  e["position"][2] if len(e["position"]) == 3 else float("inf"),
                  e.get("seconds") or 0, e["seq"]))
