from longvideoharness.diagnostics import read_prompt
import json
from longvideoharness.diagnostics.diagnosis.review import ask, valid_facts, review_polarity, resolve_intent
from longvideoharness.diagnostics.repair.plan import normalized_edits, strategy_from

ATTRIBUTE = read_prompt("repair", "planner_attribute")
from longvideoharness.diagnostics.detection.protocol import REFERENCE_SCOPE

ATTRIBUTE += "\n" + REFERENCE_SCOPE

def targets(rows):
    result={}
    def add(row,field,variable):
        key=f'T{len(result)+1}'
        result[key]=dict(id=row["id"],seq=row["seq"],segment=row.get("segment"),field=field,variable=variable)
    for r in rows:
        if r["role"]=="submitted_prompt":
            add(r,"prompt","prompt")
        elif r["role"]=="storyboard" and isinstance(r.get("text"),list):
            add(r,"shots","other")
            for shot in r["text"]:
                if isinstance(shot,dict) and shot.get("unit_id") and "content" in shot:
                    add(r,f'shots[unit_id={shot["unit_id"]}].content',"other")
        elif r["role"] in ("keyframe","grid","first_frame","last_frame") and r.get("brief"):
            add(r,"brief","other")
        elif r.get("slot"):
            add(r,r["slot"],"reference_image_paths" if r["slot"].startswith("reference_image_paths[") else "other")
        elif r["role"]=="selected_asset":
            add(r,"selected","other")
    return result


def decide(judge,observation,review,rows,*,retry_eligible,select_strategy=None):
    if "observation_status" in review or "requirement_status" in review:
        review = dict(review, verdict=review_polarity(review, required=True))
    base=dict(review=review,status="unresolved",facts=review["facts"],earliest={"id":None},
              hypothesis=None,alternative=review["reason"],test=None)
    if review["verdict"]!="confirmed":
        action="close_false_positive" if review["verdict"]=="false_positive" else "collect_evidence"
        return dict(base,strategy=dict(action=action,reason=review.get("missing") or review["reason"]))
    editable_rows=rows
    dimension=observation.get("dimension","")
    if dimension.startswith("S-") or dimension=="storyboard_constraint_conflict":
        editable_rows=[r for r in rows if r["role"]=="storyboard"]
    elif dimension.startswith(("I-","MI-")):
        editable_rows=[r for r in rows if r["role"] in ("storyboard","keyframe","grid","first_frame","last_frame","selected_asset")]
    contract=resolve_intent(judge,observation,rows) if observation.get("dimension") else None
    if contract and contract["state"]=="ambiguous":
        return dict(base,intent=contract,strategy=dict(action="collect_evidence",reason=contract["reason"]))
    options=targets(editable_rows)
    for k,info in options.items():
        row=next(r for r in editable_rows if r["id"]==info["id"])
        if info["field"].endswith("].content"):
            info["original"]=next(shot["content"] for shot in row["text"] if f'shots[unit_id={shot.get("unit_id")}].content'==info["field"])

    ids={r["id"] for r in rows}
    def valid(d):
        if not valid_facts(d.get("facts"),ids): raise ValueError("facts.id must be an original evidence id")
        if not d.get("alternative"): d["alternative"]="竞争解释尚未确定"
        if d.get("status")=="unresolved": return not d.get("edits") and d.get("target") is None
        t=d.get("test")
        facts={f["id"] for f in d["facts"]}
        if not (d.get("status")=="proposed" and (d.get("earliest") or {}).get("id") in facts
                and d.get("hypothesis") and isinstance(t,dict)
                and all(isinstance(t.get(k),str) and t[k].strip() for k in ("fixed","prediction","falsifier"))):
            return False
        if observation.get("pre_repair_decision") and not (
                isinstance(d.get("abandon_if"),str) and d["abandon_if"].strip()):
            raise ValueError("Specify observable evidence on the original that would withdraw this edit")
        normalized_edits(d,options,editable_rows)
        return True
    # Original editable literals are already in the versioned rows. Retain full
    # options locally for patch validation; do not repeat entire shots in the prompt.
    option_index={k:{field:v for field,v in t.items() if field!="original"} for k,t in options.items()}
    decision_review={k:review[k] for k in ("verdict","observation_status","requirement_status","impact",
                     "impact_reason","reason","facts","missing","scope_relation","authorization","counter_kind","counter_id","quote") if k in review}
    if isinstance(review.get("comparison"),dict):
        decision_review["comparison"]={k:v for k,v in review["comparison"].items()
                                       if k!="sides" or v!=review.get("facts")}
    prompt=ATTRIBUTE+"\n"+json.dumps(dict(observation=observation,review=decision_review,
                    required_intent=contract,targets=option_index),ensure_ascii=False)
    if observation.get("pre_repair_decision"):
        prompt+=read_prompt("repair", "planner_decide_instruction")
    d=ask(judge,read_prompt("repair", "planner_decide_request", context=prompt),rows,valid)
    if not d:
        return dict(base,intent=contract,strategy=dict(action="collect_evidence",reason="归因输出缺少可核验依据；保留已确认问题"))
    if d["status"]=="proposed" and select_strategy is not None:
        d=select_strategy(d,option_index,valid)
        advice=d.get("experience",{})
        if advice.get("decision")=="collect_evidence":
            return dict(d,review=review,intent=contract,strategy=dict(action="collect_evidence",reason=advice["reason"]))
    if d["status"]=="proposed":
        edits=normalized_edits(d,options,editable_rows)
        strategy=strategy_from(edits,d["test"])
        if observation.get("pre_repair_decision"):
            strategy["abandon_if"]=d["abandon_if"]
        d["test"].update(variable=strategy["variable"],change=strategy["change"])
    else:
        reason=d.get("retry_reason")
        retry=bool(retry_eligible and reason and review["impact"] in ("medium","high"))
        strategy=dict(action="retry_original_once" if retry else "collect_evidence",
                      reason=reason if retry else d["alternative"])
        d.update(hypothesis=None,earliest=dict(id=None),test=None)
    if contract and d["status"]=="proposed":
        trial=ask(judge,read_prompt("repair", "planner_decide_request_2", context=json.dumps(dict(required=contract,edits=edits),ensure_ascii=False)),[],lambda r:type(r.get("satisfies")) is bool and bool(r.get("reason")))
        if not trial or not trial["satisfies"]:
            return dict(base,intent=contract,experience=d.get("experience"),rejected_strategy=strategy,strategy=dict(action="collect_evidence",
                        reason=(trial or {}).get("reason","未核实改动是否保留约束")))
    return dict(d,review=review,intent=contract,strategy=strategy)
