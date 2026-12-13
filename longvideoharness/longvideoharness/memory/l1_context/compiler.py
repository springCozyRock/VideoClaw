"""Choose references and compact, attributed constraints for a single request."""
from longvideoharness.memory.l4_transcripts.store import encode
from longvideoharness.memory.l3_representations.story_events import related
from . import evidence


def compile_context(store, *, key, task, position, entities=(), scene=None, as_of=None,
                    references=(), budget=2500, media_slots=3, history_limit=2):
    """Pin all reads to one cutoff. The character budget covers the serialized items."""
    if any(type(i) is not int or i < 0 for i in (media_slots, history_limit)):
        raise ValueError("Limits must be nonnegative integers")
    references = list(dict.fromkeys(references))
    entities = list(dict.fromkeys(entities))
    base = evidence.retrieve(store, task=task, entities=entities, position=position,
                             as_of=as_of, evidence=references, budget=budget, include_story=False)
    items, gaps = [], base["gaps"]
    slots = 0
    for item in base["items"]:
        # Only explicitly requested versions can occupy a visual input slot.
        if (item["kind"] == "asset" or item.get("media")) and item["seq"] not in references:
            continue
        if item.get("media"):
            if slots == media_slots:
                gaps.append(dict(seq=item["seq"], reason="media_slots"))
                continue
            slots += 1
        items.append(item)
    if entities and position and history_limit:
        included = set()
        for row in related(store, entities, position, scene, base["as_of"]):
            # The host indexes each included summary by its single L4 version.
            if row["seq"] in included:
                continue
            item = dict(seq=row["seq"], kind="story_event", text=row["text"][:280],
                        position=row["position"], state=row["state"], entities=row["entities"])
            if len(encode([*items, item])) > budget:
                gaps.append(dict(seq=row["seq"], reason="budget"))
                continue
            items.append(item)
            included.add(row["seq"])
            history_limit -= 1
            if history_limit == 0:
                break
    result = dict(task=task, items=items, gaps=gaps, as_of=base["as_of"],
                  requested=references, scene=scene, budget=budget, media_slots=media_slots)
    parents = list(dict.fromkeys(i["seq"] for i in items))
    seq = store.record("context_compiled", key, result, inputs=parents,
                       entities=entities, position=position)
    return dict(result, seq=seq)
