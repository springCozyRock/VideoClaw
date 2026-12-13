"""Compose only material descriptions that match the actual selected file."""
import json


def describe(store, seg, materials, resolve):
    if seg["generation_mode"] != "multiref2v":
        return [], []
    evidence = []
    refs = []
    for index, row in enumerate(materials, 1):
        key = row.get("brief", {}).get("look_id")
        seq = store.latest("asset", key)
        if not seq:
            continue
        asset = store.get(seq)["data"]
        if asset["media"] != resolve(row["selected"]) or not asset["summary"]:
            continue
        with store.connect() as db:
            prepared = db.execute("SELECT note FROM prepared WHERE seq=?", (seq,)).fetchone()
        brief = json.loads(prepared[0])["reference_text"] if prepared else asset["summary"][:220]
        evidence.append(f"参考图{index}（{key}）已选造型或场景：{brief}")
        refs.append(seq)
    return evidence[:3], refs[:3]
