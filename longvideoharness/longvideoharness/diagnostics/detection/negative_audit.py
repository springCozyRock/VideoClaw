"""An opt-in blinded second read of a deterministic mix of previously clear windows."""
import json
import random
from longvideoharness.diagnostics.detection.native import digest
from longvideoharness.diagnostics.detection.protocol import MODEL, within_episode_scope
from longvideoharness.diagnostics.detection.scanner import run_job


def sample(store,jobs,limit):
    available=[]
    for task,seq in jobs:
        scan=store.get(seq)["data"]
        clean={r["dimension"] for r in scan["results"] if r["status"]=="not_detected" and within_episode_scope(r["dimension"])}
        if not clean: continue
        available.append((task,seq,clean))
    random.Random(digest(sorted(n for _,n,_ in available))).shuffle(available)
    priority=[a for a in available if a[0]["group"] in ("MV1","MV2","V3")]
    picked=priority[:limit//2]
    used={n for _,n,_ in picked}
    return (picked+[a for a in available if a[1] not in used])[:limit]


def audit(store,tasks,limit,judge):
    from longvideoharness.diagnostics.detection.registry import register_findings
    out=[]
    for task,seq,cards in sample(store,tasks,limit):
        # No prior verdict, observed cause, case name or expected answer enters this prompt.
        fresh=dict(task,artifact_scope=task["scope"],scope=task["scope"]+"-independent-read",na=[],missing={},
                   cards={c:task["cards"][c] for c in cards})
        event=run_job(store,fresh,judge)
        ids=register_findings(store,event)
        key=digest([seq,event["seq"],MODEL])
        n=store.record("negative_window_audit",key,dict(original=seq,independent=event["seq"],candidate_findings=ids),
                       inputs=[seq,event["seq"],*ids])
        out.append(dict(event=n,original=seq,independent=event["seq"],candidate_findings=ids,
                        problem_instances=event["data"]["problem_instances"]))
    return out
