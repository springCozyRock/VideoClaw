"""Retrieve current evidence, with independent production and story cutoffs."""
import json
from longvideoharness.memory.l4_transcripts.store import encode, unpack


def retrieve(store, *, task, entities=(), position=(), as_of=None, evidence=(), budget=5000, include_story=True):
    if budget < 2:
        raise ValueError("budget must allow at least an empty list")
    wanted = set(entities)
    evidence = list(dict.fromkeys(evidence))
    pos = tuple(position)
    with store.connect() as db:
        db.execute("BEGIN")
        watermark = db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
        cutoff = watermark if as_of is None else min(as_of, watermark)
        rows = db.execute("""
            SELECT e.*, p.note AS prepared FROM events e LEFT JOIN prepared p ON p.seq=e.seq
            JOIN (SELECT max(seq) seq FROM events WHERE seq<=? AND kind IN
              ('asset','story_event','note') GROUP BY kind,key) current ON current.seq=e.seq
            ORDER BY e.seq DESC
        """, (cutoff,))
        candidates = []
        for row in rows:
            r = unpack(row)
            if not include_story and r["kind"] == "story_event":
                continue
            explicit = r["seq"] in evidence
            scope = tuple(r["position"])
            if pos and scope and scope > pos:
                continue
            if not explicit and not wanted.intersection(r["entities"]):
                continue
            d = r["data"]
            if evidence and r["kind"] == "note" and r["key"].startswith("look/") and not set(evidence).intersection(r["inputs"]):
                continue
            if r["kind"] == "note" and d.get("task") not in (None, task):
                continue
            if r["kind"] == "note" and d.get("target") and tuple(d["target"]) != pos:
                continue
            if r["kind"] == "asset" and evidence and not explicit:
                continue
            # Do not promote notes derived from superseded versions.
            if r["kind"] == "note" and any(db.execute(
                "SELECT 1 FROM events old JOIN events newer USING(kind,key) WHERE old.seq=? AND newer.seq>old.seq AND newer.seq<=? LIMIT 1",
                (parent, cutoff)).fetchone() for parent in r["inputs"]):
                continue
            item = dict(seq=r["seq"], kind=r["kind"], key=r["key"],
                        text=d.get("summary",""), position=list(scope))
            if d.get("media"):
                item["media"] = d["media"]
            if row["prepared"] and (as_of is None or r["kind"] != "story_event"):
                prepared = json.loads(row["prepared"])
                if prepared.get("checks"):
                    item["checks"] = prepared["checks"]
            priority = (0 if explicit else 1 if r["kind"]=="note" else 2,
                        evidence.index(r["seq"]) if explicit else 0, tuple(-v for v in scope), -r["seq"])
            candidates.append((priority, item))
    items = []
    for _, item in sorted(candidates, key=lambda pair: pair[0]):
        if len(encode([*items,item])) <= budget:
            items.append(item)
    kept = {item["seq"] for item in items}
    available = {item["seq"] for _,item in candidates}
    gaps = [dict(seq=seq, reason="budget" if seq in available else "unavailable_at_scope_or_version")
            for seq in evidence if seq not in kept]
    return dict(task=task, as_of=cutoff, items=items, gaps=gaps)
