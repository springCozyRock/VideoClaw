from longvideoharness.prompts import read_prompt
import json
import secrets
from pathlib import Path
from longvideoharness.repair.detection.native import filehash
from longvideoharness.memory.l4_transcripts.store import encode

def rank_videos(paths, criteria, store, judge, *, boundary=None):
    from math import isfinite
    from longvideoharness.repair.detection.media import render, timeline, window_end
    if not 1 <= len(paths) <= 3:
        raise ValueError("Expected the original and at most two alternatives")
    order=list(range(len(paths)))
    secrets.SystemRandom().shuffle(order)
    labels=list("ABC"[:len(paths)])
    baseline=labels[order.index(0)]
    requirements={}
    for i,criterion in enumerate(criteria):
        requirement=dict(criterion) if isinstance(criterion,dict) else criterion
        if isinstance(requirement,dict):
            requirement.pop("id",None)
        requirements[f"R{i+1}"]=requirement
    fallback=dict(best="A",resolved=False,presentation_order=order,blind_label=baseline,
                  comparison_status="unverified")
    if not requirements or len(paths)==1:
        return dict(fallback,reason="No comparable alternative with explicit acceptance criteria")

    media,manifest=[],[]
    try:
        for label,index in zip(labels,order):
            source=timeline(Path(paths[index]),store.path.parent/"cue-video",index)
            if not isfinite(source["duration"]) or source["duration"] <= 0:
                raise ValueError("Comparison video has no valid duration")
            start=0.
            while start < source["duration"]:
                end=window_end(start,source["duration"])
                identifier=f"{label}-{len(manifest)+1}"
                window=dict(source=source["path"],cache=source["cache"],sha256=source["sha256"],
                            mode="av" if source["has_audio"] else "video",start=start,end=end)
                media.append(render(window))
                manifest.append(dict(id=identifier,version=label,start_s=start,end_s=end,
                                     local_duration_s=end-start,has_audio=source["has_audio"],
                                     source_sha256=source["sha256"]))
                start=end
        if boundary:
            neighbor=boundary["neighbor"]
            window=neighbor["window"]
            if filehash(Path(window["source"]))!=neighbor["sha256"]:
                raise ValueError("Adjacent source changed")
            media.append(render(window))
    except Exception as error:
        return dict(fallback,reason="Comparison media unavailable",error_type=type(error).__name__)

    available={row["id"]:row for row in manifest}
    pairs={f"{left}>{right}":dict(reference_version=left,candidate_version=right)
           for left in labels for right in labels if left!=right}

    def cited(values,versions):
        if not isinstance(values,list) or not values:
            return False
        seen=set()
        for value in values:
            if not isinstance(value,dict):
                return False
            identifier=value.get("id")
            if not isinstance(identifier,str):
                return False
            item=available.get(identifier)
            start,end=value.get("start_s"),value.get("end_s")
            if (not item or item["version"] not in versions
                    or not isinstance(value.get("observed"),str) or not value["observed"].strip()
                    or type(start) not in (int,float) or type(end) not in (int,float)
                    or not 0 <= start < end <= item["local_duration_s"]):
                return False
            seen.add(item["version"])
        return seen==versions

    def valid(result):
        if (not isinstance(result,dict) or result.get("best") not in [*labels,"tie"]
                or not isinstance(result.get("reason"),str) or not result["reason"].strip()):
            return False
        versions,comparisons=result.get("versions"),result.get("comparisons")
        if not isinstance(versions,dict) or set(versions)!=set(labels) or not isinstance(comparisons,dict) or set(comparisons)!=set(pairs):
            return False
        for label,checks in versions.items():
            if not isinstance(checks,dict) or set(checks)!=set(requirements):
                return False
            for check in checks.values():
                if (not isinstance(check,dict) or check.get("verdict") not in ("match","conflict","unclear")
                        or not isinstance(check.get("reason"),str) or not check["reason"].strip()
                        or not cited(check.get("evidence"),{label})):
                    return False
        for key,comparison in comparisons.items():
            if (not isinstance(comparison,dict) or comparison.get("regression") not in ("none","major","unclear")
                    or comparison.get("reference_version")!=pairs[key]["reference_version"]
                    or comparison.get("candidate_version")!=pairs[key]["candidate_version"]
                    or not isinstance(comparison.get("reason"),str) or not comparison["reason"].strip()
                    or not cited(comparison.get("evidence"),set(pairs[key].values()))):
                return False
        if boundary:
            checks=result.get("shared_evidence")
            if not isinstance(checks,dict) or set(checks)!=set(labels):
                return False
            for check in checks.values():
                if (not isinstance(check,dict) or type(check.get("second")) not in (int,float)
                        or not 0<=check["second"]<=boundary["neighbor"]["local_end"]
                        or not isinstance(check.get("fact"),str) or not check["fact"].strip()):
                    return False
        return True

    prompt=(read_prompt("verification", "ranking_rank_videos_prompt", context=encode(list(requirements)), context_2=encode(dict(requirements=requirements,attachments=[{k:v for k,v in row.items() if k!="source_sha256"} for row in manifest],ordered_pairs=pairs))))
    if boundary:
        prompt+=(read_prompt("verification", "ranking_rank_videos_instruction", context=boundary["side"]))
    attempts=[]
    for _ in range(2):
        try:
            result=judge(prompt,media)
        except Exception as error:
            attempts.append(dict(error_type=type(error).__name__))
            continue
        attempts.append(result)
        if valid(result):
            break
        prompt+=read_prompt("verification", "ranking_rank_videos_instruction_2")
    else:
        return dict(fallback,reason="Comparison did not yield complete verifiable acceptance evidence",
                    assessments=attempts,attachments=manifest)

    original_checks=result["versions"][baseline]
    original_conflict=any(check["verdict"]=="conflict" for check in original_checks.values())
    eligible=[]
    if original_conflict:
        for index in range(1,len(paths)):
            label=labels[order.index(index)]
            target_met=all(check["verdict"]=="match" for check in result["versions"][label].values())
            regression=result["comparisons"][f"{baseline}>{label}"]["regression"]
            if target_met and regression=="none":
                eligible.append(label)
    preferred=result["best"]
    selected=baseline
    decision="Original preferred or tied"
    if preferred in eligible:
        selected=preferred
        decision="Target improved with no observed major regression"
    elif preferred=="tie" and eligible:
        selected=eligible[0]
        decision="Equally preferred compliant candidate selected in stable input order"
    elif preferred not in (baseline,"tie"):
        decision="Original retained because target improvement or preservation was not established"
    winner=order[labels.index(selected)]
    resolved=all(check["verdict"]=="match" for check in result["versions"][selected].values())
    return dict(result,best="ABC"[winner],resolved=resolved,reason=decision,
                presentation_order=order,blind_label=selected,preferred_blind_label=preferred,
                preference_reason=result["reason"],eligible_blind_labels=eligible,
                comparison_status="verified",attachments=manifest)
