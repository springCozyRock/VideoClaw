from longvideoharness.diagnostics import read_prompt
import json
import secrets
from pathlib import Path
from longvideoharness import Harness
from longvideoharness.diagnostics.detection.native import digest, frames, read_episode, filehash
from longvideoharness.diagnostics.detection.protocol import MODEL, require_episode_finding
from longvideoharness.diagnostics.detection.scanner import VERSION, present, unique

def verify_controls(pairs,variable,expected_fields=None):
    if variable not in ("reference_image_paths","prompt","joint") or not pairs:
        raise ValueError("Expected single intervention")
    for i,(left,right) in enumerate(pairs):
        a,b = dict(left["params"]),dict(right["params"])
        a["prompt"],b["prompt"] = left["prompt"],right["prompt"]
        if a.get("seed") in (None,-1) or a.get("seed")!=b.get("seed"):
            raise ValueError("Missing matched seed")
        if variable=="joint":
            if not expected_fields or len(expected_fields)!=len(pairs): raise ValueError("Missing registered bundle")
            old,new=a.pop("reference_image_paths",[]),b.pop("reference_image_paths",[])
            if len(old)!=len(new): raise ValueError("Reference slot count changed")
            delta={f"reference_image_paths[{n}]" for n,(x,y) in enumerate(zip(old,new)) if x!=y}
            if a.pop("prompt")!=b.pop("prompt"): delta.add("prompt")
            if a!=b or not delta or delta!=expected_fields[i]: raise ValueError("Unmatched joint controls")
            continue
        av,bv = a.pop(variable),b.pop(variable)
        if a!=b or av==bv:
            raise ValueError("Unmatched controls")
        if variable=="reference_image_paths" and (len(av)!=len(bv) or sum(x!=y for x,y in zip(av,bv))!=1):
            raise ValueError("Expected exactly one changed reference slot")


def validate(store,hypothesis,trialstore,pairs,variable,criterion,judge):
    h = store.get(hypothesis)
    if h["kind"]!="diagnostic_hypothesis" or h["data"]["result"].get("status")!="proposed":
        raise ValueError("Expected a proposed hypothesis")
    finding = require_episode_finding(store.get(h["inputs"][0])["data"])
    if h["data"]["result"]["test"]["variable"]!=variable:
        raise ValueError("Experiment changes a different variable than proposed")
    trials = [[trialstore.get(i) for i in pair] for pair in pairs]
    if any(r["kind"]!="trial_clip" for pair in trials for r in pair):
        raise ValueError("Expected recorded trial clips")
    upstream = finding["evidence"]
    affected = list(dict.fromkeys(e["segment"] for e in sorted(
        [x for x in upstream if x.get("segment")],key=lambda x:x.get("seconds",0))))
    timed = [r for r in upstream if "window" in r]
    actual = [a["key"].rsplit("/",1)[-1] for a,b in trials]
    if actual!=affected or any(a["key"].rsplit("/",1)[-1]!=b["key"].rsplit("/",1)[-1] for a,b in trials):
        raise ValueError("Paired clips are not the observed segments in chronological order")
    actual_media = {Path(r["image"]).resolve() for r in h["data"]["items"] if r["role"]=="reference_image"}
    raw = [[r["data"] for r in pair] for pair in trials]
    if variable=="reference_image_paths":
        for a,b in raw:
            changes=[old for old,new in zip(a["params"][variable],b["params"][variable]) if old!=new]
            if len(changes)!=1 or Path(changes[0]).resolve() not in actual_media:
                raise ValueError("Replaced slot has no observed upstream version")
    expected=None
    if variable=="joint":
        edits=h["data"]["result"]["strategy"]["edits"]
        expected=[]
        for sid in actual:
            fields={e["target"]["field"] for e in edits if e["target"].get("segment")==sid}
            expected.append({"prompt" if f.startswith("shots[") and f.endswith("].content") else f for f in fields})
    verify_controls(raw,variable,expected)
    fingerprints = [[filehash(r["media"]) for r in pair] for pair in raw]
    criteria = [criterion] if isinstance(criterion,str) else criterion
    if not criteria or not all(isinstance(c,str) and c.strip() for c in criteria):
        raise ValueError("Provide at least one preset criterion")
    key = digest(["paired-checks-2",VERSION,hypothesis,criteria,variable,pairs,fingerprints,MODEL])
    previous = store.latest("diagnostic_validation",key)
    if previous:
        return store.get(previous)
    order = [0,1]
    secrets.SystemRandom().shuffle(order)
    arms = {}
    for index in order:
        sample = []
        for i,pair in enumerate(raw):
            if timed:
                # Independently generated clips cannot reproduce the final mix at a cut.
                if len(raw)>1:
                    break
                from longvideoharness.diagnostics.detection.media import timeline, evidence, render, digital_silence
                original = timed[0]
                source = timeline(pair[index]["media"],store.path.parent/"diagnostic_media",
                                  trials[i][index]["seq"],fingerprints[i][index])
                offset = original["segment_offset"]
                end = offset+original["end_seconds"]-original["seconds"]
                if end>source["duration"]+.05:
                    break
                target = dict(id="paired",timeline=source,start=0,end=source["duration"])
                rows,_ = evidence([target],original["window"]["mode"],offset,end)
                if rows and (original["window"]["mode"]=="video" or not digital_silence(rows[0])):
                    sample.append((f"clip{i+1}-window",render(rows[0]["window"])))
                continue
            clip = frames(pair[index]["media"],store.path.parent/"diagnostic_frames")
            # Compare the same boundary-relative sample in either arm.
            visible = clip[-3:] if len(raw)>1 and i==0 else clip[:3] if len(raw)>1 else clip
            sample.extend((f"clip{i+1}-{t:.3f}",str(path)) for t,path in visible)
        checks=[]
        for rule in criteria:
            if not sample:
                checks.append(dict(criterion=rule,verdict="unclear",evidence=[],
                                   reason="缺少对应时间窗的媒体或两个版本的实际成片切点"))
                continue
            prompt = (read_prompt("verification", "trials_validate_prompt", context=rule, context_2=str([s[0] for s in sample])))
            for attempt in range(2):
                try:
                    d=judge(prompt,[p for _,p in sample])
                    if (d.get("verdict") in ("match","conflict","unclear") and isinstance(d.get("evidence"),list)
                        and d["evidence"] and all(isinstance(e,dict) and e.get("id") in dict(sample)
                        and e.get("observed") for e in d["evidence"])):
                        break
                except json.JSONDecodeError:
                    pass
                prompt += '\n只返回合法JSON。evidence是对象数组，每个对象的id必须原样复制一个帧编号。'
            else:
                d=dict(verdict="unclear",evidence=[],reason="Model returned unverifiable evidence IDs")
            cited = {e["id"].split("-")[0] for e in d["evidence"]}
            if len(cited)<len(raw):
                d["verdict"]="unclear"
            checks.append(dict(criterion=rule,**d))
        verdicts=[d["verdict"] for d in checks]
        arms[index]=dict(checks=checks,verdict="unclear" if "unclear" in verdicts else
                         "conflict" if "conflict" in verdicts else "match")
    outcomes = (arms[0]["verdict"],arms[1]["verdict"])
    conclusion = {("conflict","match"):"supported",
                  ("match","conflict"):"contradicted"}.get(outcomes,"inconclusive")
    result = dict(outcome=conclusion,scope="joint intervention only" if variable=="joint" else "one matched trial per segment",
                  individual_effects="not_identified" if variable=="joint" else "matched_single_intervention",criterion=criterion,variable=variable,
                  paired_events=pairs,trial_database=str(trialstore.path),media_hashes=fingerprints,
                  control=arms[0],treatment=arms[1],model=MODEL)
    seq = store.record("diagnostic_validation",key,result,inputs=[hypothesis])
    return store.get(seq)
