"""Select and index evidence for one immutable clip review."""
import json
from longvideoharness.memory.l1_context.reference_selection import fingerprint


def source_context(chain, segment):
    sid=segment["segment_id"]
    versions={}
    for event in chain:
        if event["kind"]=="source":
            versions.setdefault(event["key"],[]).append(event)
    rows, missing=[],[]
    for shot in segment.get("shots",[]):
        uid=shot.get("unit_id")
        text=shot.get("source_text")
        if not isinstance(text,str) or not text.strip():
            missing.append("source/"+sid+"/"+str(uid))
            continue
        key=f"{sid}/{uid}"
        hits=[e for e in versions.get(key,[]) if e["data"].get("text")==text]
        if not hits:
            missing.append("source/"+key)
            continue
        event=max(hits,key=lambda e:e["seq"])
        rows.append(dict(id=f'source-{event["seq"]}',seq=event["seq"],role="source",text=text,segment=sid,unit_id=uid))
    if not rows and not missing:
        missing.append("source/"+sid)
    return rows,missing


def previous_attempts(store,review,sid,target):
    # Never join by character name or scene: the same symptom can have a different cause.
    with store.connect() as db:
        origin=db.execute("SELECT p.seq FROM events e,json_each(e.inputs) i "
            "JOIN events p ON p.seq=i.value WHERE e.seq=? AND p.kind='clip_version'",(review,)).fetchone()
        if not origin:
            return []
        records=db.execute("SELECT r.seq,r.data AS ranking,q.data AS request FROM events r "
            "JOIN events c ON c.seq=json_extract(r.inputs,'$[1]') AND c.kind='best3_video_candidate' "
            "JOIN events q ON q.key=c.key AND q.kind='best3_round_request' "
            "JOIN events cmd ON cmd.seq=json_extract(q.inputs,'$[0]') "
            "JOIN events plan ON plan.seq=json_extract(cmd.inputs,'$[2]') "
            "WHERE r.kind='best3_video_rank' AND json_extract(cmd.inputs,'$[0]')=? "
            "AND json_extract(plan.data,'$.target.requirement')=? "
            "AND json_extract(plan.data,'$.target.scope') IS ? "
            "ORDER BY r.seq DESC LIMIT 3",(origin[0],target["requirement"],target.get("scope"))).fetchall()
    result=[]
    for record in reversed(records):
        request=json.loads(record["request"])
        rank=json.loads(record["ranking"]).get("ranking",{})
        change=request.get("strategy",{}).get("change") or request.get("action","")
        result.append(dict(event=record["seq"],attempt=change if len(change)<=500 else "See versioned edit in event trace",
                           compare=rank.get("comparison_status","unverified"),selected=rank.get("best","unknown"),
                           result=str(rank.get("reason",""))[:350]))
    return result


def record_context(store, review, stage, rows, missing, history=()):
    index=[dict(id=r["id"],role=r["role"],version=r["seq"]) for r in rows]
    value=dict(stage=stage,evidence=index,missing=missing,prior_events=[h["event"] for h in history])
    store.record("repair_context",fingerprint([review,stage,index]),value,inputs=[review])


def output_windows(store, review, sid, interval):
    """Use only the clip version directly consumed by this review."""
    from pathlib import Path
    from math import isfinite
    from subprocess import SubprocessError
    from longvideoharness.repair.detection.media import timeline, evidence, window_end
    parents=[store.get(seq) for seq in store.get(review)["inputs"]]
    clips=[p for p in parents if p["kind"]=="clip_version"]
    if len(clips)!=1:
        return [],["selected_clip_version"]
    clip=clips[0]
    try:
        path=Path(clip["data"]["media"])
        t=timeline(path,store.path.parent/"cue-video",clip["seq"])
        duration=t["duration"]
        start,end=(0,duration) if interval is None else map(float,interval)
        if not (isfinite(duration) and 0<=start<end<=duration+.1):
            return [],["valid_target_interval"]
        end=min(end,duration)
        if end-start>32 or start>=end:
            return [],["narrower_target_interval"]
        segment=dict(id=sid,start=0,end=duration,timeline=t)
        rows=[]
        while start<end:
            stop=window_end(start,end)
            parts,reason=evidence([segment],"av" if t["has_audio"] else "video",start,stop)
            if reason:
                return [],[reason]
            rows.extend(parts)
            start=stop
        return rows,[]
    except (OSError,ValueError,TypeError,KeyError,SubprocessError):
        return [],["readable_selected_clip"]
