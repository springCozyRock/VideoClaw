"""Evidence-backed world-space relations at segment openings (one SQLite store per run)."""
from collections import defaultdict
from hashlib import sha256
from math import isfinite
import json
import os
from pathlib import Path
import tempfile

from longvideoharness.memory.l4_transcripts.store import unpack

KIND = "spatial_segment"
NEEDS = ("blocking", "interaction")


def _position(value):
    if len(value) != 2 or any(type(n) is not int or n < 1 for n in value):
        raise ValueError("Use [episode number, segment number]")
    return tuple(value)


def record_segment(store, *, scene, position, participants, facts, evidence, parents, entity_types=None, continuity_id=None):
    """Replace the segment's complete projection when its selected inputs change."""
    ep, segment = _position(position)
    if not scene or not parents or not isinstance(participants, dict):
        raise ValueError("Expected a scene, participant ID/name map, and versioned sources")
    entity_types = entity_types or {}
    if not set(entity_types)<=participants.keys() or not set(entity_types.values())<={"characters","settings","props","other"}:
        raise ValueError("Invalid entity type")
    for evidence_id, ref in evidence.items():
        if not evidence_id or ref["seq"] not in parents or ref["role"] not in ("frame", "source"):
            raise ValueError("Evidence must refer to a supplied source version")
        if ref["role"]=="frame" and (not isfinite(ref["seconds"]) or ref["seconds"]<0 or not ref["media"]):
            raise ValueError("Expected a timestamped media reference")
    for fact in facts:
        roles = fact["roles"]
        ref = evidence[fact["evidence"]]
        if fact["subject"] not in roles or not set(roles) <= participants.keys():
            raise ValueError("Unknown participant or missing subject role")
        if fact["need"] not in NEEDS or fact["state"] not in ("observed", "planned", "unclear"):
            raise ValueError("Unsupported state or need")
        if not fact["text"].strip() or not all(isinstance(v,str) and v.strip() for v in roles.values()):
            raise ValueError("Expected a description and named participant roles")
        if (fact["state"] == "planned") != (ref["role"] == "source"):
            raise ValueError("Plans require a source; observations require frames")
        if ref["role"] == "source" and (not fact.get("quote") or fact["quote"] not in ref["text"]):
            raise ValueError("Plan is not anchored to its source")
    return store.record(KIND, f"{ep}/{segment}", dict(scene=scene, participants=participants,
        facts=facts, evidence=evidence, entity_types=entity_types,
        **({"continuity_id": continuity_id} if continuity_id else {})), inputs=parents,
        entities=participants, position=[ep,segment])


def _snapshot(store, as_of):
    with store.connect() as db:
        db.execute("BEGIN")
        end = db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
        cutoff = min(end, as_of) if as_of is not None else end
        # A changed selection or plan invalidates its derived representation immediately.
        rows = db.execute("""SELECT e.* FROM events e JOIN
          (SELECT max(seq) seq FROM events WHERE kind=? AND seq<=? GROUP BY key) v USING(seq)
          WHERE NOT EXISTS (
            SELECT 1 FROM json_each(e.inputs) i JOIN events parent ON i.value=parent.seq
            JOIN events newer ON newer.kind=parent.kind AND newer.key=parent.key
              AND newer.seq>parent.seq AND newer.seq<=?)""", (KIND,cutoff,cutoff))
        return cutoff, sorted(map(unpack,rows), key=lambda r:r["position"])


def retrieve(store, *, task, scene, entities, position, as_of=None, need=NEEDS, budget=5000):
    ep, segment = _position(position)
    if task != "segment_opening" or not set(need) <= set(NEEDS) or budget < 0:
        raise ValueError("Invalid opening query")
    cutoff, rows = _snapshot(store, as_of)
    facts = defaultdict(list)
    last = {}
    for row in rows:
        p = row["position"]
        if p[0] != ep or p[1] >= segment:
            continue
        last[p[1]] = row["data"]["scene"]
        if row["data"]["scene"] != scene:
            continue
        for f in row["data"]["facts"]:
            if f["need"] in need:
                ref = row["data"]["evidence"][f["evidence"]]
                participants = f["roles"] if f["need"]=="interaction" else [f["subject"]]
                for entity in participants:
                    facts[entity, f["need"]].append(dict(f, reference=ref,
                        segment=p[1], representation=row["seq"]))
    results = []
    gaps = []
    for subject in dict.fromkeys(entities):
        for topic in dict.fromkeys(need):
            group = facts[subject,topic]
            obs = [f for f in group if f["state"]=="observed"]
            latest = max(obs, key=lambda f:(f["segment"],f["reference"]["seconds"]), default=None)
            observed_at = latest["segment"] if latest else 0
            plans = [f for f in group if f["state"]=="planned" and f["segment"]>=observed_at]
            unclear = [f for f in group if f["state"]=="unclear" and (not latest or
                (f["segment"],f["reference"]["seconds"]) >= (observed_at,latest["reference"]["seconds"]))]
            # Earlier information is returned as history across gaps, never as confirmed opening state.
            adjacent = observed_at == segment - 1 and last.get(observed_at) == scene
            status = "last_observed" if latest and adjacent and not unclear else "unknown"
            item = dict(subject=subject, need=topic, status=status, observed=latest,
                        plans=plans[-2:], uncertainty=unclear[-1:])
            if len(json.dumps(results+[item],ensure_ascii=False)) <= budget:
                results.append(item)
            else:
                gaps.append(dict(subject=subject,need=topic,reason="budget"))
    return dict(task=task, scene=scene, as_of=cutoff, position=[ep,segment], items=results,gaps=gaps)


def _name(value):
    return sha256(value.encode()).hexdigest()[:20]


def export_memory(store):
    """Publish a coherent, versioned Markdown snapshot with relative evidence links."""
    import fcntl
    root = store.path.parent / "spatial_views"
    root.mkdir(exist_ok=True)
    with (root/"export.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        _, rows = _snapshot(store,None)
        snapshot = root / _name(json.dumps([row["seq"] for row in rows]))
        if not snapshot.exists():
            with tempfile.TemporaryDirectory(dir=root) as temp:
                folder = Path(temp)/"memory"
                for sub in ("entities","episodes","events","evidence"):
                    (folder/sub).mkdir(parents=True,exist_ok=True)
                timelines, episodes, labels, types = defaultdict(list),defaultdict(list),{},{}
                for r in rows:
                    d=r["data"]
                    labels.update(d["participants"])
                    types.update(d.get("entity_types",{}))
                    name=f"Ev{r['seq']}.md"
                    ep,seg=r["position"]
                    title=f"Episode {ep} · Segment {seg} · {d['scene']}"
                    page=[f"# {title}", "", f"Transcript seq {r['seq']} · inputs {r['inputs']}"]
                    episodes[ep].append(f"- [{title}](../events/{name})")
                    for ordinal,f in enumerate(d["facts"],1):
                        ref=d["evidence"][f["evidence"]]
                        line=f"{f['state']} · {f['text']}"
                        origin=f"seq {ref['seq']}"
                        if ref["role"]=="frame":
                            origin+=f" @ {ref['seconds']}s"
                            path=Path(ref["media"]).resolve()
                            link=folder/"evidence"/(_name(str(path))+path.suffix)
                            if path.is_file() and not link.is_symlink():
                                link.symlink_to(path)
                            if link.is_symlink():
                                origin=f"[{origin}](../evidence/{link.name})"
                        else:
                            origin+=f" · {f['quote']}"
                        fact_name=f"Ev{r['seq']}-{ordinal}.md"
                        details=[f"# {line}", "", f"Segment [{title}]({name})", "", f"Evidence: {origin}", "",
                                 *[f"- {entity}: {role}" for entity,role in f["roles"].items()]]
                        (folder/"events"/fact_name).write_text("\n".join(details)+"\n")
                        page.append(f"- [{line}]({fact_name})")
                        for entity in f["roles"]:
                            timelines[entity].append(f"- [{ep}.{seg}](../../events/{fact_name}) {line}")
                    (folder/"events"/name).write_text("\n".join(page)+"\n")
                profile=["# Entities",""]
                for entity,label in sorted(labels.items()):
                    file=types.get(entity,"other")+"/"+_name(entity)+".md"
                    (folder/"entities"/file).parent.mkdir(exist_ok=True)
                    profile.append(f"- [{label} ({entity})](entities/{file})")
                    (folder/"entities"/file).write_text("\n".join([f"# {label} ({entity})","",*timelines[entity]])+"\n")
                (folder/"profile.md").write_text("\n".join(profile)+"\n")
                for ep, lines in episodes.items():
                    (folder/"episodes"/f"Ep{ep}.md").write_text("\n".join([f"# Episode {ep}","",*lines])+"\n")
                folder.rename(snapshot)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            link=Path(tmp)/"current"
            link.symlink_to(snapshot.resolve(),target_is_directory=True)
            os.replace(link,root/"current")
    return snapshot
