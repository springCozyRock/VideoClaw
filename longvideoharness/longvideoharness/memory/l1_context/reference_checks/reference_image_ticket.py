"""Reference-image tickets, preflight selection, and submission checks."""
import json
import re
from pathlib import Path

from longvideoharness.adapters.production import production_host
from longvideoharness.memory.l1_context.reference_selection import applies_to_segment, assessment, candidate_version, fingerprint
from longvideoharness.background_jobs import cue, ready_value, ready_version
from longvideoharness.prompts import read_prompt
from longvideoharness.repair.detection.protocol import MODEL

IMAGE = read_prompt("reference_checks", "cues_image")
PAIR = read_prompt("reference_checks", "cues_pair")


def forecast(memory, segments, art, data):
    settings = sorted(a["id"] for a in art.get("character_design",{}).get("settings",[]))
    scope = [[s["segment_id"],s["scene_id"],s["generation_mode"],
              [b["look_id"] for b in s["visual_plan"]["sources"]],
              [[u["unit_id"],u.get("source_text",""),u.get("content","")] for u in s["shots"]]] for s in segments]
    def prepare(_):
        notes = production_host().anticipate(memory,segments,art,data)
        return dict(notes=[[scene,look,seq] for (scene,look),seq in notes.items()])
    return cue(memory.store,"forecast",["visual-scope-v2",MODEL,settings,scope,fingerprint(art["script_generation"])],prepare)


def scoped_notes(memory,ticket,episode):
    value = ready_value(memory.store,ticket,str(episode))
    return {(scene,look):seq for scene,look,seq in value.get("notes",[])}

def reference_tickets(memory, seg, rows, art, notes, data):
    from longvideoharness.memory.l1_context import reference_checks as cues_api
    if not memory or seg["generation_mode"] != "multiref2v":
        return {}
    settings = {a["id"]:a for a in art["character_design"].get("settings",[])}
    tickets = {}
    for row in rows:
        look = row["brief"]["look_id"]
        note = notes.get((seg["scene_id"],look))
        if not note or look not in settings:
            continue
        requirement = memory.store.get(note)["data"]
        quote = requirement["summary"]
        if not quote or not applies_to_segment(requirement,seg):
            continue
        asset = settings[look]
        paths = dict.fromkeys([row.get("selected"), *row.get("versions",[]),asset.get("selected"),*asset.get("versions",[])])
        candidates = [candidate_version(memory.store,memory.media_root,look,p) for p in paths
                      if p and Path(memory.media(p)).is_file()]
        if not candidates:
            continue
        def check(key, versions=tuple(candidates), note=note, look=look, quote=quote):
            store = memory.store
            versions=[v for v in versions if not data.get("non_graphic") or production_host().allowed_reference(store.get(v)["data"]["path"],data)]
            if not versions: return dict(status="unresolved",checks=[])
            checks = []
            def inspect(p,q):
                return cues_api.judge(IMAGE+q,[p])
            for version in versions:
                seq = assessment(store,version,note,inspect,MODEL,IMAGE)
                checks.append(seq)
                if store.get(seq)["data"]["status"]=="match":
                    return dict(status="match",path=store.get(version)["data"]["path"],checks=checks)
            if any(store.get(seq)["data"]["status"]!="conflict" for seq in checks) or not data.get("image_it2i_model"):
                return dict(status="unresolved",checks=checks)
            if data.get("_film_dispatch"):
                return dict(status="deferred_to_film",checks=checks)
            edit = dict(source=versions[0],requirement=quote,
                        prompt="Edit only the furnishing specified by this source: "+quote+
                        ". Reconstruct the functional body and contact surfaces of that object using the specified material. "
                        "Make the construction visible at normal viewing distance; changing trim or hue alone is insufficient. "
                        "Preserve room geometry, camera, lighting, and all other objects and people.")
            base = store.get(versions[0])["data"]["media"]
            paths = [base]
            variants = [dict(variant="A",status="unresolved",checks=checks)]
            best = variants[0]
            feedback = ""
            for label in ("B","C"):
                round_key = key+"-"+label
                proposal = dict(edit)
                if feedback:
                    proposal["prompt"] += "\nAddress the previous candidate's observed defect: "+feedback
                old = store.latest("cue_image_edit",round_key)
                command = store.record("cue_image_edit",round_key,proposal,inputs=checks)
                job = dict(key=round_key,data=dict(settings=data))
                path = production_host().reference_service(memory).generate_reference(job,proposal,resume=bool(old))
                if not path:
                    break
                if data.get("non_graphic") and not production_host().allowed_reference(path,data):
                    feedback = "Previous candidate did not meet the production content requirement."
                    continue
                version = candidate_version(store,memory.media_root,look,path)
                seq = assessment(store,version,note,inspect,MODEL,IMAGE)
                pair = cues_api.judge(PAIR+quote,[base,path])
                pair_seq = store.record("cue_edit_review",round_key,pair,inputs=[command,seq])
                ok = (store.get(seq)["data"]["status"]=="match" and pair.get("construction")=="match"
                      and pair.get("surrounding_layout")=="preserved")
                trial = dict(variant=label,status="repaired" if ok else "partial",path=path,
                             checks=checks+[seq],command=command,paired_review=pair_seq)
                paths.append(path)
                variants.append(trial)
                if ok:
                    best = trial
                else:
                    comparison = cues_api.judge(read_prompt("reference_checks", "cues_check_request_2", context=quote),paths)
                    winner = comparison.get("best")
                    if type(winner) is int and 1 <= winner <= len(variants):
                        best = variants[winner-1]
                    store.record("cue_ranking",round_key,dict(comparison,selected=best["variant"]),inputs=[pair_seq])
                store.record("cue_best",key,best,inputs=[pair_seq])
                if ok:
                    break
                feedback = str(pair.get("observation") or store.get(seq)["data"]["observation"])
            return best
        tickets[row["id"]] = cue(memory.store,"reference",[MODEL,IMAGE,note,look,candidates,
                data.get("image_it2i_model"),data.get("video_ratio"),bool(data.get("non_graphic")),PAIR,"film-deferred-v1" if data.get("_film_dispatch") else "best3-v1"],check)
    return tickets

def warm_references(memory, forecast_job, seg, rows, art, data):
    def schedule(_):
        result = ready_version(memory.store,forecast_job)
        if result:
            notes = {(s,l):n for s,l,n in result["data"]["notes"]}
            reference_tickets(memory,seg,rows,art,notes,data)
    forecast_job[1].add_done_callback(schedule)


def baseline_rows(memory, seg, rows, art, data):
    assets={a["id"]:a for group in ("characters","settings","props") for a in art["character_design"].get(group,[])}
    remaining=list(rows)
    ordered=[]
    for binding in seg["visual_plan"]["sources"]:
        row=next((r for r in remaining if r["brief"]==binding and r["role"]=="entity"),None)
        if row is None: raise ValueError("Missing Adaptive material slot for storyboard binding")
        remaining.remove(row)
        asset=assets.get(binding["look_id"],{})
        paths=dict.fromkeys([row.get("selected"),*row.get("versions",[]),asset.get("selected"),*asset.get("versions",[])])
        path=next((p for p in paths if p and Path(memory.media(p)).is_file()
                   and (not data.get("non_graphic") or production_host().allowed_reference(p,data))),None)
        if not path: raise ValueError("No usable reference for "+binding["look_id"])
        ordered.append(dict(row,selected=path))
    if remaining: raise ValueError("Unexpected Adaptive material slot")
    return ordered


def select_available(memory, seg, rows, notes, data, tickets):
    """Snapshot exact, already usable attachments, retaining grounded context and evidence."""
    store = memory.store
    remaining = list(rows)
    choices, parents, constraints, outcomes = [],[],[],[]
    board = memory.video_inputs(seg,[])[0]
    for binding in seg["visual_plan"]["sources"]:
        row = next((r for r in remaining if r["brief"]==binding and r["role"]=="entity"),None)
        if row is None: raise ValueError("Missing Adaptive material slot for storyboard binding")
        remaining.remove(row)
        look = binding["look_id"]
        job = tickets.get(row["id"])
        event = ready_version(store,job)
        result = event["data"] if event else {}
        eligible = [p for p in dict.fromkeys([result.get("path"),row.get("selected"),*row.get("versions",[])])
                    if p and Path(memory.media(p)).is_file()]
        path = next((p for p in eligible if not data.get("non_graphic") or production_host().allowed_reference(p,data)),None)
        if not path: raise ValueError("No usable reference for "+look)
        version = candidate_version(store,memory.media_root,look,path)
        note = notes.get((seg["scene_id"],look))
        requirement = store.get(note)["data"] if note else {}
        quote = requirement.get("summary","") if note and applies_to_segment(requirement,seg) else ""
        if quote and result.get("status") not in ("repaired","match","partial"):
            for prefix in ("experience/","input_experience/"):
                old=store.latest("note",prefix+seg["scene_id"]+"/"+look)
                learned=store.get(old)["data"] if old else {}
                if learned.get("status")!="supported" or learned.get("note")!=note or not learned.get("candidate"):
                    continue
                ref=store.get(learned["candidate"])["data"]
                if ref["path"] in eligible and candidate_version(store,memory.media_root,look,ref["path"])==learned["candidate"]:
                    if not data.get("non_graphic") or production_host().allowed_reference(ref["path"],data):
                        version,path=learned["candidate"],ref["path"]
                        break
        inputs = [board,version]
        if quote:
            inputs.append(note)
            constraints.append(quote)
            for prefix in ("experience/","input_experience/"):
                lesson=store.latest("note",prefix+seg["scene_id"]+"/"+look)
                if lesson:
                    learned=store.get(lesson)["data"]
                    if learned.get("status")=="supported" and learned.get("note")==note and learned.get("candidate")==version:
                        inputs.append(lesson)
                        constraints.append(f"Image {len(choices)+1}: "+learned["summary"][:450])
                        break
        if event: inputs.append(event["seq"])
        view=store.record("representation",seg["segment_id"]+"/"+look,
            dict(scene=seg["scene_id"],look=look,candidates=[version],requirement=quote),inputs=inputs,entities=[look])
        parents.append(view)
        if quote:
            outcomes.append(dict(look=look,requirement=quote))
            if event: parents.append(event["seq"])
        choices.append(dict(slot=row["id"],look=look,candidate=version,path=path,
                            variant=result.get("variant","A") if path==result.get("path") else "A",
                            assessment=result.get("status","pending" if job else "not_assessed")))
    if remaining: raise ValueError("Unexpected Adaptive material slot")
    payload=dict(ready=True,choices=choices,missing=[],text=list(dict.fromkeys(constraints)),repairs=outcomes)
    return dict(payload,seq=store.record("injected_context",seg["segment_id"],payload,inputs=parents))


def resolve_references(memory, seg, rows, tickets):
    out = []
    for row in rows:
        if row["id"] in tickets:
            result = ready_value(memory.store,tickets[row["id"]],seg["segment_id"])
            if result.get("status") == "unresolved" and result.get("command"):
                checks = result["checks"]
                reason = memory.store.get(result.get("paired_review") or checks[-1])["data"]
                memory.store.record("note","cue_input/"+tickets[row["id"]][0],
                    dict(task="cue_input",scope="reference_edit",status="unresolved",
                         look=row["brief"]["look_id"],observation=reason.get("observation",""),
                         command=result["command"]),inputs=[tickets[row["id"]][1].result()])
            if result.get("path"):
                row = dict(row,selected=result["path"],versions=list(dict.fromkeys([result["path"],*row.get("versions",[])])))
        out.append(row)
    return out


def submission_guard(memory, decision, edits, segment):
    prior = memory.store.latest("cue_text_patch",fingerprint(segment))
    if prior and not edits:
        edits = memory.store.get(prior)["data"]["edits"]
    from hashlib import sha256
    versions = [memory.store.get(c["candidate"])["data"] for c in decision["choices"]]
    def validate(request):
        if edits:
            match = re.search(r"<timeline>(.*?)</timeline>", request["prompt"], re.S)
            timeline_text = match.group(1) if match else request["prompt"]
            blocks = dict(re.findall(r"(?ms)^Shot (\d+) \[[^\]\n]+\][ \t]*(.*?)(?=^Shot \d+ \[|\Z)", timeline_text))
            for shot in segment["shots"]:
                for edit in (e for e in edits if e["unit"] == shot["unit_id"]):
                    block = blocks.get(str(shot["shot_number"]))
                    if block is None and len(segment["shots"]) == 1:
                        block = timeline_text
                    if block is None:
                        if edit["before"] in timeline_text:
                            raise ValueError("Cannot localize the corrected shot in the submitted timeline")
                    elif edit["before"] in re.split(r"\n(?:Performance|Audio only):", block, maxsplit=1)[0].replace(edit["after"], "", 1):
                        raise ValueError("Submitted shot still contains a superseded storyboard phrase")
        paths = request.get("reference_image_paths") or []
        if len(paths)!=len(versions) or any(memory.media(p)!=v["media"] or
                sha256(Path(v["media"]).read_bytes()).hexdigest()!=v["sha256"] for p,v in zip(paths,versions)):
            raise ValueError("Submitted reference differs from the verified selection")
    return validate
