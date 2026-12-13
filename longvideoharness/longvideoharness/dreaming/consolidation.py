"""Incremental, offline preparation. Findings are review candidates with evidence."""
import re
from longvideoharness.memory.l4_transcripts.store import encode, unpack


# Bind colours to clothing words to avoid matching a red gate or a blue jewel.
COLORS = {"red": r"深红|绯红|红色|赤红|crimson|red", "green": r"青绿|碧绿|绿色|cyan-green|green",
          "white": r"白色|雪白|white", "black": r"黑色|漆黑|black", "blue": r"蓝色|深蓝|blue"}
CLOTHING = r"宫装|古装|衣袍|外袍|衣裙|长裙|costume|robe|dress"


def clothing(text):
    return {name for name, color in COLORS.items()
            if re.search(r"(?:" + color + r")[^，。；、,.;]{0,32}?(?:" + CLOTHING + r")", text, re.I)}


def prepare(event):
    d = event["data"]
    checks = []
    # A single character binding makes this limited comparison attributable.
    bindings = d.get("character_bindings", [])
    if len(bindings) == 1:
        b = bindings[0]
        expected = clothing(b["description"])
        seen = clothing(d.get("summary", ""))
        change = re.search(r"换上|换成|换穿|更衣|changes? into|changed into", d.get("source_text",""), re.I)
        if expected and seen and expected.isdisjoint(seen) and not change:
            checks.append(dict(field="costume", status="needs_review", asset_seq=b["seq"],
                               story_seq=event["seq"], source_field=d.get("source_field"),
                               expected=sorted(expected), described=sorted(seen)))
    return dict(summary=d.get("summary",""), entities=event["entities"], checks=checks,
                reference_text=d.get("summary","")[:220] if event["kind"]=="asset" else "",
                asset_refs=d.get("asset_refs", []))


def dream(store, batch_size=64):
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT cursor FROM progress WHERE id=1").fetchone()
        start = row[0] if row else 0
        rows = db.execute("SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT ?", (start,batch_size)).fetchall()
        prepared = 0
        for raw in rows:
            event = unpack(raw)
            if event["kind"] == "best3_video_rank":
                from longvideoharness.memory.l2_notes.notes import consolidate_trial
                consolidate_trial(store, db, event)
            if event["kind"] == "repair_loop_report":
                from longvideoharness.memory.l2_notes.notes import consolidate_episode
                consolidate_episode(store, db, event)
            if event["kind"] == "validation":
                from longvideoharness.repair.verification.cut_observation import consolidate
                consolidate(store,db,event)
            if event["kind"] in ("asset","story_event","note"):
                db.execute("INSERT OR REPLACE INTO prepared VALUES(?,?)", (event["seq"], encode(prepare(event))))
                prepared += 1
        end = rows[-1]["seq"] if rows else start
        db.execute("INSERT OR REPLACE INTO progress VALUES(1,?)", (end,))
    return dict(cursor=end, processed=len(rows), prepared=prepared)
