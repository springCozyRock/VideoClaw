import json
import secrets
from pathlib import Path
from longvideoharness import Harness
from longvideoharness.diagnostics.detection.native import digest, frames, read_episode, filehash
from longvideoharness.diagnostics.detection.protocol import MODEL, require_episode_finding
from longvideoharness.diagnostics.detection.scanner import VERSION, present, unique

def inspect_finding(store, fid, episodes, judge):
    finding = store.get(fid)
    if finding["kind"]!="diagnostic_finding":
        raise ValueError("Expected a diagnostic finding")
    observed = require_episode_finding(finding["data"])
    cited = observed["evidence"]
    from longvideoharness.diagnostics.diagnosis.review import RECHECK, RELATION, AUTHORITY, AUTHORITY_CHALLENGE, decide, recheck
    from longvideoharness.diagnostics.repair.planner import ATTRIBUTE
    from longvideoharness.diagnostics.detection.media import evidence
    owned={r["id"] for r in cited}
    segids={r["segment"] for r in cited if r.get("segment")}
    rows=list(cited)
    review_rows=list(cited)
    from longvideoharness.diagnostics.detection.alignment import region_detail
    byid={r["id"]:r for r in cited}
    for entry in observed["finding"]["evidence"]:
        original=byid.get(entry["id"])
        if original and original.get("image") and entry.get("region"):
            crop=region_detail(original,entry["region"],store.path.parent/"diagnostic_detail")
            if crop: review_rows.append(crop)
    scan=store.get(finding["inputs"][0])
    if scan["kind"]=="diagnostic_scan" and observed["dimension"].startswith("S-"):
        review_rows.extend(r for r in scan["data"]["items"] if "text" in r)
    retry=False
    for ep in episodes:
        for s in ep:
            artifacts=[*s["source"],s["board"],s["request"],*s["images"],
                       *[r for group in s.get("origins",{}).values() for r in group]]
            if s["id"] not in segids and not any(r["id"] in owned for r in artifacts): continue
            rows.extend(artifacts)
            review_rows.extend([*s["source"],s["board"]])
            if observed["dimension"].startswith(("V-","MV-")):
                for r in cited:
                    if r.get("segment")==s["id"] and r["role"]=="output_frame":
                        start=max(s["start"],r["seconds"]-1)
                        end=min(s["end"],r["seconds"]+1.5)
                        extra,_=evidence([s],"video",start,end)
                        review_rows.extend(extra)
                retry=retry or s.get("randomized_request",False)
    rows,review_rows=unique([*rows,*cited]),unique(review_rows)
    if observed["dimension"] in ("storyboard_constraint_conflict","used_asset_alignment","selected_asset_alignment"):
        review_rows=scan["data"]["items"]
    # Historical scans retain their original bytes. Recover only metadata for the
    # exact immutable evidence version reconstructed by the current adapters.
    scoped = {}
    for ep in episodes:
        for segment in ep:
            available = list(segment.get("images", []))
            for name in ("selected_assets", "board_checks"):
                for task in segment.get(name, []):
                    available.extend(task["items"])
            for row in available:
                if row.get("reference_scope"):
                    scoped[(row["id"], row["seq"], row.get("sha256"))] = row
    def restore_scope(row):
        recorded_scope = row.get("reference_scope")
        if isinstance(recorded_scope, dict) and recorded_scope.get("kind") not in (None, "unknown"):
            return row
        current = scoped.get((row["id"], row["seq"], row.get("sha256")))
        if current and row.get("text") == current.get("text"):
            return dict(row, reference_scope=current["reference_scope"])
        return row
    rows = [restore_scope(row) for row in rows]
    review_rows = [restore_scope(row) for row in review_rows]
    question=dict(dimension=observed["dimension"],subject=observed["finding"]["subject"],
                  observation=observed["finding"]["observation"])
    key=digest(["scoped-intent-native-6",VERSION,RECHECK,RELATION,AUTHORITY,AUTHORITY_CHALLENGE,ATTRIBUTE,fid,rows,review_rows,MODEL])
    cached=store.latest("diagnostic_hypothesis",key)
    if cached: return store.get(cached)
    rrkey=digest(["event-polarity-3",RECHECK,RELATION,AUTHORITY,AUTHORITY_CHALLENGE,MODEL,question,review_rows])
    old=store.latest("diagnostic_recheck",rrkey)
    if old:
        review=store.get(old)["data"]["review"]
    else:
        review=recheck(judge,question,review_rows,observed["dimension"].startswith(("MV-","MI-")))
        old=store.record("diagnostic_recheck",rrkey,dict(review=review,items=review_rows,model=MODEL),
                         inputs=list(dict.fromkeys([fid,*[r["seq"] for r in review_rows]])))
    rows=unique([*rows,*review_rows])
    if observed["dimension"].startswith("MV-"):
        for ep in episodes:
            scenes={s.get("scene") for s in ep if s["id"] in segids and s.get("scene")}
            for s in ep:
                if s.get("scene") in scenes:
                    for r in s["source"]:
                        v=r.get("text","")
                        if isinstance(v,str) and "{" in v:
                            try:
                                raw,_=json.JSONDecoder().raw_decode(v[v.index("{"):])
                                v=raw["script"]["description"]
                            except (KeyError,TypeError,ValueError): pass
                        if isinstance(v,str):
                            rows.append(dict(r,id="scene-intent-"+r["id"],role="source",text=v))
        rows=unique(rows)

    if observed["dimension"]=="storyboard_constraint_conflict":
        available=[restore_scope(row) for row in scan["data"]["items"]]
        rows=unique([*available,*[r for r in rows if r["role"]=="submitted_prompt"]])

    from longvideoharness.diagnostics.diagnosis.provider import ContextOverflow, measured_judge
    try:
        d=decide(measured_judge(store,fid,"historical_attribution",judge),question,review,rows,
                 retry_eligible=retry and len(segids)==1)
    except ContextOverflow as exc:
        d=dict(review=review,status="unresolved",facts=review.get("facts",[]),earliest={"id":None},
               hypothesis=None,alternative=str(exc),test=None,intent=dict(state="ambiguous",reason=str(exc)),
               strategy=dict(action="collect_evidence",reason=str(exc),missing=["narrower_evidence_scope"]))
    if (observed["dimension"]=="storyboard_constraint_conflict" and review["verdict"]=="confirmed"
            and d["strategy"]["action"]=="collect_evidence" and not d.get("rejected_strategy")
            and (d.get("intent") or {}).get("state")!="ambiguous"):
        from longvideoharness.diagnostics.detection.storyboard_inputs import verified_binding_repair
        d=verified_binding_repair(store,observed["finding"],d,rows)
    seq = store.record("diagnostic_hypothesis",key,dict(result=d,items=rows,model=MODEL),
                       inputs=list(dict.fromkeys([fid,old,*[r["seq"] for r in rows]])))
    return store.get(seq)


def historical_alternative(store, trace, trialstore, historic_seq):
    """Attach a previously registered competing hypothesis after blind discovery."""
    original = store.get(trace)
    if original["kind"]!="diagnostic_hypothesis":
        raise ValueError("An existing trace is required")
    require_episode_finding(store.get(original["inputs"][0])["data"])
    historic = trialstore.get(historic_seq)
    if historic["kind"]!="hypothesis":
        raise ValueError("Expected a registered historical hypothesis")
    d = historic["data"]
    if d.get("variable") not in ("prompt","reference_image_paths") or not d.get("prediction"):
        raise ValueError("Incomplete historical intervention")
    record = dict(status="proposed",hypothesis=d["prediction"],
                  test=dict(variable=d["variable"],prediction=d["prediction"]),
                  origin="previously_registered_competing_hypothesis",
                  historical_database=str(trialstore.path),historical_event=historic_seq)
    return store.record("diagnostic_hypothesis",digest([trace,str(trialstore.path),historic_seq]),
                        dict(result=record,items=original["data"]["items"],model=None),
                        inputs=[original["inputs"][0],trace])

from ..detection.registry import register_findings
from .audit import audit_trace
from ..verification.trials import verify_controls, validate



def cli():
    from ..pipeline import diagnosis_main
    return diagnosis_main()
