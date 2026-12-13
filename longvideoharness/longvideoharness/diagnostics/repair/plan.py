"""Version-bound active edits, their downstream products, and the limits of acceptance evidence."""
import re


def steps(strategy):
    if "edits" in strategy:
        return strategy["edits"]
    if strategy.get("target"):  # Historical proposals.
        return [dict(target=strategy["target"],change=strategy["change"])]
    return []


def normalized_edits(proposal,options,rows):
    edits=proposal.get("edits")
    if not isinstance(edits,list) or not edits:
        raise ValueError("List each necessary active edit")
    byid={r["id"]:r for r in rows}
    facts={f["id"] for f in proposal["facts"]}
    result=[]
    seen=set()
    for edit in edits:
        if not isinstance(edit,dict) or not isinstance(edit.get("target"),str) or edit["target"] not in options:
            raise ValueError("Unknown target")
        target=options[edit["target"]]
        if edit["target"] in seen: raise ValueError("Repeated target")
        seen.add(edit["target"])
        basis=edit.get("evidence")
        if (not isinstance(basis,list) or not basis or
            any(not isinstance(e,str) or e not in byid for e in basis)):
            raise ValueError("Each active edit must cite its artifact and grounded facts")
        if not all(isinstance(edit.get(k),str) and edit[k].strip() for k in ("change","necessary_because")):
            raise ValueError("Missing necessity or actionable change")
        row=byid[target["id"]]
        field=target["field"]
        if field=="prompt" or field.endswith("].content"):
            original=row.get("text")
            if field!="prompt":
                original=next((s["content"] for s in original if f'shots[unit_id={s.get("unit_id")}].content'==field),None)
            before,after=edit.get("before"),edit.get("after")
            if not (isinstance(original,str) and isinstance(before,str) and before and original.count(before)==1
                    and isinstance(after,str) and before!=after):
                raise ValueError("Text patch needs a unique literal from the chosen version")
        elif target["id"] not in facts|set(basis):
            raise ValueError("Image edit must cite the selected reference")
        result.append(dict(edit,target=target,evidence=list(dict.fromkeys([target["id"],*basis]))))
    for a in result:
        for b in result:
            x,y=a["target"],b["target"]
            if x["id"]==y["id"] and x["field"]=="shots" and y["field"].startswith("shots["):
                raise ValueError("Overlapping storyboard targets")
            if (x.get("segment")==y.get("segment") and x["field"].endswith("].content") and y["field"]=="prompt"
                    and a["before"] in b["before"]):
                raise ValueError("Recompiling the same storyboard change is downstream work")
    return result


def strategy_from(edits,test):
    segments=list(dict.fromkeys(x["target"]["segment"] for x in edits if x["target"].get("segment")))
    products=[]
    for step in edits:
        target=step["target"]
        stage=target["field"]
        chain=["submitted_request","segment_video"]
        if stage.startswith("shots") or stage in ("brief","selected"):
            chain=["bound_materials_if_affected",*chain]
        for role in chain:
            entry=dict(segment=target.get("segment"),product=role)
            if entry not in products: products.append(entry)
    mode=edits[0]["target"]["variable"] if len(edits)==1 else "joint"
    strategy=dict(action="repair",edits=edits,affected_segments=segments,downstream=products,
        fixed=test["fixed"],prediction=test["prediction"],falsifier=test["falsifier"],
        variable=mode,change="；".join(e["change"] for e in edits))
    if len(edits)==1: strategy["target"]=edits[0]["target"]
    return strategy


def acceptance(strategy,selected,resolved):
    count=len(steps(strategy))
    return dict(delivery="criterion_met" if resolved else "criterion_not_met",selected=selected,
                causal_scope="joint_change_only" if count>1 else "uncontrolled_comparison",
                individual_effects="not_identified",active_edits=count)


def intent_rows(rows):
    import json
    result=[]
    for row in rows:
        role=row["role"]
        if role in ("source","script_span","planned_binding","bound_design"):
            text=row.get("text")
        elif role=="reference_image" and row.get("brief"):
            text=row["brief"]
        else: continue
        if isinstance(text,dict): text=text.get("purpose",json.dumps(text,ensure_ascii=False))
        # A benchmark shot may specify action, camera, or dialogue outside
        # script.description. The source event owns the entire original string.
        if isinstance(text,str) and text.strip():
            value = dict(id=row["id"],role=role,seq=row["seq"],text=text,segment=row.get("segment"),
                         authority="original" if role in ("source", "script_span") else "derived_binding")
            if row.get("reference_scope"):
                value["reference_scope"] = row["reference_scope"]
            result.append(value)
    return result
