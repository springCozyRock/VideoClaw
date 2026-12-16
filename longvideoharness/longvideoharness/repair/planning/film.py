"""Admit paid delivery repairs once all selected clips for an episode are known."""
from longvideoharness.adapters.production import production_host
from longvideoharness.prompts import read_prompt
from collections import defaultdict
import fcntl
from pathlib import Path

from longvideoharness.memory.l1_context.reference_selection import fingerprint
from longvideoharness.background_jobs import consume
from longvideoharness.repair.planning.plan import steps
from longvideoharness.memory.l4_transcripts.store import encode
from longvideoharness.repair.planning import video_candidates as choices


def register_review(store, segment, clip, version, ticket):
    clip.pop("best3_video", None)
    if not ticket:
        return
    try:
        review = consume(store, ticket, segment["segment_id"])["review"]
    except Exception as exc:
        store.record("film_review_error", str(version), {"error":type(exc).__name__}, inputs=[version])
        return
    seq = store.record("film_review", str(version), {"segment":segment, "baseline":clip["selected"],
                       "review":review, "version":version}, inputs=[version, review])
    clip["film_review"] = seq


def reserve_budget(store, db, film, rid, units, limit, parents):
    """Called inside reserve_round's BEGIN IMMEDIATE transaction, before any submission."""
    if type(limit) is not int or not 0 <= limit <= 5 or type(units) is not int or units < 1:
        raise ValueError("Invalid film repair allowance")
    used = db.execute("SELECT coalesce(sum(json_extract(data,'$.units')),0) FROM events "
                      "WHERE kind='film_reservation' AND key=?", (film,)).fetchone()[0]
    if used + units > limit:
        return False
    value = {"round":rid, "units":units, "limit":limit}
    store._insert(db, "film_reservation", film, tuple(map(encode,(value, parents, [], []))), parents)
    return True


def proposals(memory, clip, data, neighbors=None):
    from longvideoharness.repair.planning.action import next_action, inspect_boundary
    store = memory.store
    record = store.get(clip["film_review"])["data"]
    baseline = clip.get("selected")
    native = clip.get("records", {}).get(baseline)
    if baseline != record["baseline"] or not native or not Path(baseline).is_file():
        return []
    if not native["params"].get("model","").startswith("wan"):
        return []
    seg, review = record["segment"], record["review"]
    from .attempt_budget import policy as repair_policy, snapshot
    mode = repair_policy(store)
    history = max(1,len(set(clip.get("versions", ())) | set(clip.get("records", {}))))
    if mode == "on":
        usage = snapshot(store,"video",seg["segment_id"],history=history)
        if usage.pending or usage.used >= 2:
            store.record("repair_stop",seg["segment_id"],dict(
                reason="pending_receipt" if usage.pending else "automatic_candidate_limit"),
                inputs=[record["version"],review])
            return []
    observed = store.get(review)["data"]
    issues={v["id"]:v for v in observed["results"]}
    items = []
    for t in observed["targets"]:
        issue=issues.get(t["id"],{})
        decision=next_action(issue)
        action_key=fingerprint([record["version"],review,t])
        boundary_rows=[]
        dependency=None
        if decision["action"]=="keep":
            store.record("film_action",action_key,decision,inputs=[review])
            continue
        if decision["action"]=="inspect":
            neighbor=(neighbors or {}).get(decision["boundary"])
            try:
                verdict,boundary_rows=inspect_boundary(store,review,t,decision,clip,neighbor,choices.judge)
            except Exception as exc:
                verdict=dict(status="unknown",reason="Probe unavailable: "+type(exc).__name__)
            store.record("film_action",action_key,dict(action="inspect",proposal=decision,observation=verdict),
                         inputs=[review,*[r["seq"] for r in boundary_rows]])
            if verdict["status"]!="supported":
                store.record("film_action",action_key,dict(action="keep",reason=verdict["reason"],
                             evidence_status=verdict["status"]),inputs=[review])
                continue
            dependency=neighbor["id"]
        from longvideoharness.memory.l2_notes.experience import policy
        cache = fingerprint(["film-action-v2",policy(),record["version"],review,t,[(r["id"],r["seq"],r["sha256"]) for r in boundary_rows]])
        saved = store.latest("film_proposal", cache)
        if saved:
            item = store.get(saved)["data"]
        else:
            seq, strategy = choices.live_strategy(memory,seg,native,review,observed,t,**({"boundary_rows":boundary_rows} if boundary_rows else {}))
            edits = steps(strategy)
            executable = (strategy.get("action")=="repair" and strategy.get("impact")=="high"
                          and strategy.get("fixed") and strategy.get("falsifier") and strategy.get("prediction")
                          and choices.editable(strategy,data) and set(strategy.get("affected_segments",[])) <= {seg["segment_id"]})
            # Only literal text patches have a provider-level single-submit contract in this route.
            executable = executable and all(e.get("before") and isinstance(e.get("after"),str)
                                             and not e["target"]["field"].startswith("reference_image_paths") for e in edits)
            if executable:
                try:
                    choices.prepare_text(seg,native,strategy)
                except (ValueError,KeyError,TypeError):
                    executable = False
            shared=next((r for r in boundary_rows if r["segment"]==dependency),None)
            boundary=dict(neighbor=shared,side=decision.get("boundary"),finding=verdict) if shared else None
            item = dict(boundary=boundary,dependency=dependency,plan=seq,strategy=strategy,target=t,eligible=bool(executable))
            store.record("film_proposal",cache,item,inputs=[review,seq])
        if mode != "off":
            from ..attribution.evidence import route
            decision = route(store,seg["segment_id"],record["version"],review,t,
                             item["plan"],item["strategy"],mode=mode,history=history)
            if mode == "on" and not decision["videos"]:
                item = dict(item, eligible=False)
        if not item["eligible"]:
            strategy=item["strategy"]
            store.record("film_action",action_key,dict(action="keep",suggested_change=strategy.get("change"),
                         reason=strategy.get("reason") or "No executable bounded intervention",
                         missing=strategy.get("missing",[])),inputs=[review,item["plan"]])
        if item["eligible"]:
            edits = steps(item["strategy"])
            patch = sorted((e["target"]["field"],e["before"],e["after"]) for e in edits)
            key = fingerprint(["film-patch-v1",record["version"],patch])
            items.append(dict(item,key=key,segment=seg,version=record["version"],review=review,dependency=dependency,
                              units=1,fields=len(patch),duration=float(clip.get("duration") or 0)))
    return items


def dispatch_films(memory, clips, data, requested=()):
    groups = defaultdict(list)
    for clip in clips:
        ep = int(clip.get("episode") or 1)
        if not requested or ep in requested:
            groups[ep].append(clip)
    for ep, group in groups.items():
        film = f"episode-{ep}"
        with (memory.store.path.parent/(film+".repair.lock")).open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            neighbors={}
            for i,clip in enumerate(group):
                neighbors[clip["id"]]={"previous":group[i-1] if i else None,
                                       "next":group[i+1] if i+1<len(group) else None}
            reviewed=[c for c in group if c.get("film_review")]
            if reviewed:
                select_film(memory,film,reviewed,data,neighbors=neighbors)


def assess_consequences(store, candidates):
    if not candidates:
        return {}, []
    cards = []
    for key,(item,clip) in sorted(candidates.items()):
        obs = store.get(item["review"])["data"]
        issue = next(r for r in obs["results"] if r["id"]==item["target"]["id"])
        strategy = item["strategy"]
        diagnosis=store.get(item["plan"])["data"].get("decision",{})
        cards.append(dict(key=key, requirement=item["target"]["requirement"], segment=clip["id"],
                          observation=issue["observation"], change=strategy["change"], keep=strategy["fixed"],
                          abandon_if=strategy.get("abandon_if"), prediction=strategy["prediction"], falsifier=strategy["falsifier"],
                          facts=diagnosis.get("facts",[]),alternative=diagnosis.get("alternative"),
                          boundary_finding=(item.get("boundary") or {}).get("finding"),
                          evidence={"review":item["review"],"frames":issue.get("frame_ids",[])},
                          seconds=item["duration"]))
    prompt = (read_prompt("repair", "film_assess_consequences_prompt"))
    # Per-card categories are absolute. All batches share the rubric and
    # participate in the same final sort and the same episode allowance.
    batches=[]
    pending=[]
    rows=[]
    def defer(card, reason):
        return dict(key=card["key"],consequence="marginal",risk="unknown",reason=reason,status="needs_evidence")
    for card in cards:
        if len(encode([card]))>9000:
            rows.append(defer(card,"Complete evidence card exceeds context allowance; inspect the source event"))
            continue
        if pending and (len(pending)>=6 or len(encode([*pending,card]))>9000):
            batches.append(pending)
            pending=[]
        pending.append(card)
    if pending:
        batches.append(pending)
    for batch in batches:
        cache=fingerprint(["film-context-v2",prompt,batch])
        seq=store.latest("film_assessment",cache)
        if seq:
            rows.extend(store.get(seq)["data"]["rows"])
            continue
        keys={card["key"] for card in batch}
        try:
            answer=choices.judge(prompt+"\n"+encode(batch),[])["rows"]
            if (not isinstance(answer,list) or sorted(r["key"] for r in answer)!=sorted(keys)
                    or any(r["consequence"] not in ("essential","visible","marginal")
                           or r["risk"] not in ("bounded","substantial","unknown")
                           or not isinstance(r["reason"],str) or not r["reason"].strip() for r in answer)):
                raise ValueError("Incomplete film assessment")
        except Exception as exc:
            rows.extend(defer(card,"Assessment unavailable: "+type(exc).__name__) for card in batch)
            continue
        projections=dict(cards=len(batch),payload_chars=len(encode(batch)),keys=sorted(keys))
        store.record("film_assessment",cache,dict(rows=answer,context=projections,cards=batch,rubric=prompt),
                     inputs=[candidates[c["key"]][0]["plan"] for c in batch])
        rows.extend(answer)
    priority = {r["key"]:int(r["consequence"]=="essential") for r in rows
                if r["consequence"]!="marginal" and r["risk"]=="bounded"}
    return priority, rows


def recover_reserved(memory,film,clip,version,limit,data):
    """Only observe or resume an existing reservation. Never replace an uncertain submission."""
    store=memory.store
    with store.connect() as db:
        row=db.execute("SELECT data,inputs FROM events WHERE kind='film_reservation' AND key=? "
                       "AND json_extract(inputs,'$[0]')=? ORDER BY seq LIMIT 1",(film,version)).fetchone()
    if row is None:
        return None
    import json
    reservation=json.loads(row["data"])
    _,review,plan=json.loads(row["inputs"])
    rid=reservation["round"]
    key=rid[:-2]
    clip["best3_video"]=dict(key=key,baseline=clip["selected"])
    command=store.latest("best3_video_render",rid)
    with store.connect() as db:
        proposal=db.execute("SELECT data FROM events WHERE kind='film_proposal' "
                                "AND json_extract(inputs,'$[1]')=? LIMIT 1",(plan,)).fetchone()
    item=json.loads(proposal[0]) if proposal else {}
    if command and not store.latest("best3_video_rank",key) and not store.latest("best3_assembly",key):
        if item:
            registration=store.get(clip["film_review"])["data"]
            approved=dict(item,key=key,review=review,film=film,units=reservation["units"],limit=limit)
            choices.schedule_video_choices(memory,registration["segment"],clip,version,None,
                dict(data,video_model=clip["records"][clip["selected"]]["params"]["model"]),approved=approved)
    rank=store.latest("best3_video_rank",key)
    status="reserved; original retained"
    if rank and store.get(rank)["data"]["winner"]!=clip["selected"]:
        status="adopted"
    return [key,clip["id"],status],item.get("dependency")


def select_film(memory, film, clips, data, *, neighbors=None):
    store = memory.store
    limit = data.get("film_repair_limit",5)
    if type(limit) is not int or not 0 <= limit <= 5:
        raise ValueError("film_repair_limit must be an integer between 0 and 5")
    # Restore a previously reserved decision before consulting another judge.
    # A newer original clip version must compete for its own admission.
    occupied = set()
    decisions = []
    with store.connect() as db:
        used = db.execute("SELECT coalesce(sum(json_extract(data,'$.units')),0) FROM events "
                          "WHERE kind='film_reservation' AND key=?", (film,)).fetchone()[0]
    remaining = []
    for clip in clips:
        version = store.get(clip["film_review"])["data"]["version"]
        saved = store.latest("film_clip_decision",str(version))
        if saved:
            previous = store.get(saved)["data"]
            clip["best3_video"] = dict(key=previous["key"],baseline=clip["selected"])
            decisions.append([previous["key"],clip["id"],previous["status"]])
            occupied.add(clip["id"])
            if previous.get("dependency") and previous["status"]=="adopted":
                occupied.add(previous["dependency"])
        else:
            try:
                recovered = recover_reserved(memory,film,clip,version,limit,data)
            except Exception as exc:
                recovered = [clip.get("best3_video",{}).get("key"),clip["id"],"recovery pending: "+type(exc).__name__],None
            if recovered:
                record,dependency=recovered
                decisions.append(record)
                if dependency:
                    occupied.add(dependency)
                occupied.add(clip["id"])
            else:
                remaining.append(clip)
    candidates = {}
    for clip in remaining:
        if clip["id"] in occupied:
            continue
        available={side:n for side,n in (neighbors or {}).get(clip["id"],{}).items()
                   if n and n["id"] not in occupied}
        try:
            for item in (proposals(memory,clip,data,available) if used < limit else ()):
                candidates.setdefault(item["key"],(item,clip))
        except Exception as exc:
            store.record("film_review_error",str(clip["film_review"]),{"error":type(exc).__name__},inputs=[clip["film_review"]])
    try:
        priority, assessments = assess_consequences(store,candidates)
    except Exception as exc:
        priority, assessments = {}, [{"status":"assessment unavailable", "error":type(exc).__name__}]
    for assessment in assessments:
        k=assessment.get("key")
        if k in candidates and k not in priority:
            proposal=candidates[k][0]
            store.record("film_action",k,dict(action="keep",reason=assessment["reason"],
                         possible_change=proposal["strategy"]["change"],abandon_if=proposal["strategy"].get("abandon_if")),
                         inputs=[proposal["plan"]])
    ordered = sorted((candidates[k] for k in priority),
                     key=lambda p:(-priority[p[0]["key"]],p[0]["fields"],p[0]["duration"],p[0]["key"]))
    for item,clip in ordered:
        key = item["key"]
        seg = item["segment"]["segment_id"]
        if item.get("dependency") in occupied:
            decisions.append([key,seg,"boundary version may have changed; keep original"])
            continue
        if seg in occupied:
            decisions.append([key,seg,"overlapping segment"])
            continue
        approved = dict(item,film=film,limit=limit)
        try:
            choices.schedule_video_choices(memory,item["segment"],clip,item["version"],None,
                dict(data,video_model=clip["records"][clip["selected"]]["params"]["model"]),approved=approved)
            ranked = store.latest("best3_video_rank",key)
            if ranked:
                result=store.get(ranked)["data"]
                status="adopted" if result["winner"]!=clip["selected"] else "original retained"
            else:
                status="no verified candidate"
        except Exception as exc:
            status="original retained: "+type(exc).__name__
        reserved=store.latest("best3_video_render",key+"-B") is not None
        if reserved:
            store.record("film_action",key,dict(action="try_repair",change=item["strategy"]["change"],
                         abandon_if=item["strategy"].get("abandon_if"),outcome=status),inputs=[item["plan"]])
            occupied.add(seg)
            if status=="adopted" and item.get("dependency"):
                occupied.add(item["dependency"])
        elif status=="no verified candidate":
            status="not admitted or frozen"
        outcome=store.record("film_outcome",key,dict(status=status,reserved=reserved,segment=seg),inputs=[item["plan"]])
        if reserved and (store.latest("best3_video_rank",key) or store.latest("best3_assembly",key)):
            store.record("film_clip_decision",str(item["version"]),dict(key=key,status=status,dependency=item.get("dependency")),inputs=[outcome])
        decisions.append([key,seg,status])
    store.record("film_selection",film,dict(limit=limit,assessments=assessments,decisions=decisions,
        skipped_for_budget=[c["id"] for c in remaining] if used>=limit else []),inputs=[c["film_review"] for c in clips])
    production_host().audit(store)
