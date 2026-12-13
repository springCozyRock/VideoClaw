from longvideoharness.diagnostics import read_prompt
import json
import secrets
from pathlib import Path
from longvideoharness.diagnostics.detection.native import frames, filehash, contact_sheet
from longvideoharness.diagnostics.detection.scanner import pick

def review_sheets(media, groups, rules, judge):
    """Obtain one blind observation per segment when the combined response cannot be verified."""
    notes={}
    for sheet, ids in zip(media,groups):
        prompt=(read_prompt("verification", "comparison_review_sheets_prompt", context=json.dumps(dict(criterion=rules,available_ids=ids),ensure_ascii=False)))
        try:
            result=judge(prompt,[sheet])
        except (ValueError,RuntimeError):
            return None
        cited=result.get("ids") if isinstance(result,dict) else None
        if not (isinstance(cited,list) and cited and all(isinstance(i,str) and i in ids for i in cited)
                and isinstance(result.get("observation"),str) and result["observation"].strip()):
            return None
        notes.setdefault(ids[0].split("/")[0],[]).append(result)
    try:
        result=judge(read_prompt("verification", "comparison_review_sheets_request", context=json.dumps(dict(criterion=rules,observations=notes),ensure_ascii=False)),[])
    except (ValueError,RuntimeError):
        return None
    if not isinstance(result,dict) or result.get("best") not in ("X","Y","tie"): return None
    for label in "XY":
        side=result.get(label)
        if not isinstance(side,dict) or side.get("verdict") not in ("match","conflict","unclear") or not side.get("reason"):
            return None
        side["observations"]=notes[label]
        side["ids"]=[i for r in notes[label] for i in r["ids"]]
    return result


def compare(store, paths, affected, rules, judge):
    order=[0,1]
    secrets.SystemRandom().shuffle(order)
    media=[]
    labels=[]
    groups=[]
    for label,arm in zip("XY",order):
        for sid,pair in paths.items():
            sample=pick(frames(Path(pair[arm]),store.path.parent/"trial_frames"),8)
            rr=[dict(id=f"{label}/{sid}/{t:.2f}",image=str(p),sha256=filehash(p)) for t,p in sample]
            media.append(contact_sheet(rr))
            groups.append([r["id"] for r in rr])
            labels.extend(groups[-1])
    prompt=(read_prompt("verification", "comparison_compare_prompt", context=json.dumps(rules,ensure_ascii=False)))
    prompt+=read_prompt("verification", "comparison_compare_instruction", context=json.dumps(labels))
    failure="Unverifiable blind comparison"
    for _ in range(2):
        try:
            result=judge(prompt,media)
        except (ValueError,RuntimeError) as exc:
            failure=f"Blind comparison unavailable ({type(exc).__name__})"
            continue
        if not isinstance(result,dict) or result.get("best") not in ("X","Y","tie"): continue
        valid=True
        for label in "XY":
            side=result.get(label,{})
            ids=side.get("ids",[]) if isinstance(side,dict) else []
            valid &= (isinstance(side,dict) and side.get("verdict") in ("match","conflict","unclear") and bool(side.get("reason"))
                      and isinstance(ids,list) and all(isinstance(i,str) and i in labels and i.startswith(label+"/") for i in ids)
                      and (side.get("verdict")=="unclear" or {i.split("/")[1] for i in ids}==set(paths)))
        if valid: break
    else:
        result=review_sheets(media,groups,rules,judge)
        if result is None:
            return dict(delivery="unclear",selected="original",causal_scope="inconclusive",reason=failure)
    a,b=[result["XY"[order.index(i)]] for i in (0,1)]
    wins=result["best"]=="XY"[order.index(1)]
    improved=wins and b["verdict"]=="match" and a["verdict"]=="conflict"
    return dict(original=a,candidate=b,delivery=b["verdict"],selected="candidate" if wins and b["verdict"]=="match" else "original",
        changed_segments=sorted(affected),improvement_observed=improved,individual_effects="not_identified",
        causal_scope="bundle_improvement_observed" if improved else "inconclusive",presentation_order=order)
