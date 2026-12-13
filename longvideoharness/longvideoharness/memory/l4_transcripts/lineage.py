"""Follow exact version IDs. Never resolve a historical edge with latest()."""
import json


def ancestors(store, seq):
    """Depth first in input order, including the selected artifact itself."""
    stack, seen = [seq], set()
    while stack:
        index = stack.pop()
        if index not in seen:
            seen.add(index)
            event = store.get(index)
            yield event
            stack.extend(reversed(event["inputs"]))


def downstream(store, seq, *, within=None):
    """Affected IDs in creation order. Limit to a selected cut to exclude rejected takes."""
    store.get(seq)
    allowed = None if within is None else {e["seq"] for e in ancestors(store, within)}
    reached = {seq}
    with store.connect() as db:
        for row in db.execute("SELECT seq,inputs FROM events WHERE seq>? ORDER BY seq", (seq,)):
            if allowed is not None and row["seq"] not in allowed:
                continue
            if reached.intersection(json.loads(row["inputs"])):
                reached.add(row["seq"])
    return sorted(reached - {seq})
