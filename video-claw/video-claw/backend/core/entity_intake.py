"""Source-linked observations used to plan reusable artwork."""
import re


def check_mentions(mentions, evidence_text):
    if not isinstance(mentions, list):
        raise ValueError("Supply an entities array for each paragraph")
    for item in mentions:
        if not isinstance(item, dict) or item.get("kind") not in ("character", "location", "prop"):
            raise ValueError("An entity needs kind character, location or prop")
        if not isinstance(item.get("name"), str) or not item["name"].strip():
            raise ValueError("Each entity needs a source name")
        quote = item.get("evidence", "")
        if not isinstance(quote, str) or (quote and quote not in evidence_text):
            raise ValueError("Copy supporting evidence verbatim from this paragraph or source, or omit it")


def story_evidence(episodes):
    index = {}
    excerpts = {}
    for ep in episodes:
        for p in ep["paragraphs"]:
            pid = p["paragraph_id"]
            if "entities" not in p:
                # Old or manually edited text has no current index.
                excerpts[pid] = p["content"]
                continue
            for item in p["entities"]:
                key = (item["kind"], item["name"])
                row = index.setdefault(key, dict(kind=key[0], name=key[1], paragraphs=[]))
                if pid not in row["paragraphs"]:
                    row["paragraphs"].append(pid)
                quote = item.get("evidence")
                if quote:
                    row.setdefault("evidence", {}).setdefault(pid, [])
                    if quote not in row["evidence"][pid]:
                        row["evidence"][pid].append(quote)
    return dict(entities=list(index.values()), unindexed_paragraphs=excerpts)


def msv_action(description):
    return re.split(r"(?:^|(?<=[.!?。！？])\s+|\n\s*)(?:Setting|Camera)\s*[:：]", description,
                    maxsplit=1, flags=re.IGNORECASE)[0].strip()


def msv_props(agent, data, script):
    """Fill only the missing prop annotations from the frozen action text."""
    from core.production import validated_ask
    hints = script["entity_clues"]
    if "props" in hints:
        return
    actions = hints["actions"]
    def validate(rows):
        if not isinstance(rows, list):
            raise ValueError("Return an array of prop mentions")
        for row in rows:
            if not isinstance(row,dict) or not isinstance(row.get("name"),str) or not row["name"].strip():
                raise ValueError("A prop needs its source name")
            shot = row.get("shot")
            quote = row.get("evidence")
            if not isinstance(shot,str) or shot not in actions or not isinstance(quote,str) or not quote.strip() or quote not in actions[shot]:
                raise ValueError("Use a listed shot ID and copy its supporting words verbatim")
        return rows
    hints["props"] = validated_ask(agent, dict(data, _cache_production_steps=True), "msv_props", validate,
                                   category="script", actions=actions, validation_feedback="") if actions else []
    hints.pop("actions")
