"""Resolve one value per field, keeping intent separate from observed outcomes."""
from .events import select, snapshot

LOCAL = {"blocking", "interaction", "gaze", "position", "motion"}


def resolve(rows, *, entity, position, fields, scene=None, continuity_id=None):
    latest, planned, gaps = {}, {}, []
    history = select(rows, position=position, entities=[entity], continuity_id=continuity_id)
    for event in history:
        for change in event["changes"]:
            field = change["field"]
            if change["entity"] != entity or field not in fields:
                continue
            value = change["value"]
            item = dict(value=value, state=event["state"], position=event["position"],
                        seq=event["seq"], source=event["source"], action=event["action"])
            if field in LOCAL:
                e, s = item["position"][:2]
                if not scene or scene != event["scene"] or e != position[0] or position[1] - s > 1:
                    item.update(state="unknown", value=None, reason="discontinuity")
            if value is None or event["state"] == "unknown":
                item.update(state="unknown", value=None, reason="uncertain_change")
            if event["state"] == "planned":
                planned[field] = item
            else:
                latest[field] = item
    for field in fields:
        fact = latest.setdefault(field, dict(state="unknown", value=None, reason="missing"))
        plan = planned.get(field)
        if plan and fact["state"] == "observed" and plan["value"] != fact["value"]:
            # A later declared change prevents stale inheritance, but cannot prove completion.
            if tuple(plan["position"])[:2] > tuple(fact["position"])[:2] or (
                    len(fact["position"]) == 3 and tuple(plan["position"]) > tuple(fact["position"])):
                latest[field] = fact = dict(state="unknown", value=None, reason="change_unconfirmed",
                                            seq=plan["seq"], previous=fact["seq"])
            elif plan["position"] == fact["position"]:
                gaps.append(dict(field=field, reason="plan_conflict", plan=plan["seq"], observed=fact["seq"]))
        if fact["state"] == "unknown":
            gaps.append(dict(field=field, reason=fact["reason"]))
    return dict(entity=entity, fields=latest, plans=planned, gaps=gaps)


def retrieve(store, *, task, as_of=None, **query):
    cutoff, rows = snapshot(store, as_of)
    if task == "world_events":
        return dict(task=task, as_of=cutoff, items=select(rows, **query))
    return dict(task=task, as_of=cutoff, **resolve(rows, **query))
