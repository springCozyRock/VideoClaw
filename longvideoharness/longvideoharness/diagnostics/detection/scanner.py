"""Artifact-neutral job construction and evidence-validated detection."""
from longvideoharness.diagnostics import read_prompt
from longvideoharness.diagnostics.detection.storyboard_text import media_evidence
from longvideoharness.diagnostics.detection.storyboard_text import storyboard_evidence, resolve_citations
from longvideoharness.diagnostics.detection.problems import check_finding, instances
import json

from longvideoharness.diagnostics.detection.native import contact_sheet, digest
from longvideoharness.diagnostics.detection.protocol import CARDS, GROUPS, MODEL, AUXILIARY, DETECTION_REFERENCE_SCOPE, TEMPLATES, allowed_tags, dimension_name, within_episode_scope
from longvideoharness.diagnostics.detection.media import evidence, render, digital_silence, window_end


VERSION = "diagnostic-episode-18"
BINDING_HEADER = "# Role & Task\nCheck the supplied production binding.\n# Input\n" + DETECTION_REFERENCE_SCOPE
FRAME_EVIDENCE = read_prompt("detection", "scanner_frame_evidence")


def unique(rows):
    return list({row["id"]:row for row in rows}.values())


def pick(rows, count):
    if len(rows) <= count:
        return list(rows)
    return [rows[round(i*(len(rows)-1)/(count-1))] for i in range(count)]


def groups_of(rows, size):
    for start in range(0,len(rows),size):
        yield rows[start:start+size]


def job(group, scope, rows, na=()):
    cards = AUXILIARY[group] if group in AUXILIARY else {code:CARDS[code] for code in GROUPS[group]}
    return dict(group=group,scope=scope,items=unique(rows),cards=cards,na=list(na))


def timed_job(group, sides, mode, start, end, context, na=()):
    rows, unavailable = evidence(sides, mode, start, end)
    scope = "-".join(s["id"] for s in sides) + f"-{start:g}-{end:g}"
    task = job(group,scope,[*context,*rows],na)
    if unavailable:
        task["unavailable"] = unavailable
        task["source_version"] = [(s.get("timeline") or {}).get("sha256") for s in sides]
    return task


def shot_comparison(group, sides, start, end, scope, *, cut=False):
    sound = group == "MV2" and bool((sides[0].get("timeline") or {}).get("has_audio"))
    task = timed_job(group, sides, "av" if sound else "video", start, end,
                     [s["board"] for s in sides])
    task["scope"] = scope
    if group == "MV2":
        # Play the full selected segment(s), while keeping citations local to the cut.
        context_start, context_end = sides[0]["start"], sides[-1]["end"]
        for row in task["items"]:
            if "window" not in row:
                continue
            window = row["window"]
            origin = window.get("episode_offset", 0)
            window.update(start=round(context_start-origin, 6),
                          end=round(min(context_end-origin, sides[0]["timeline"]["duration"]), 6))
            row["local_start"] = round(row["seconds"]-context_start, 6)
            row["local_end"] = round(row["end_seconds"]-context_start, 6)
    if group == "MV2" and not sound:
        task["missing"] = {"MV-E1": "No audible dialogue evidence at this cut."}
    for n, row in enumerate(r for r in task["items"] if "window" in r):
        row.update(side=f"{scope}/{n}", transition_id=scope)
        if cut:
            row["boundary"] = "observed_visual_change_candidate"
    return task


def jobs(episodes, *, include_auxiliary=False):
    seen_assets = set()
    for ep in episodes:
        if include_auxiliary:
            yield from ep[0].get("board_checks", [])
            for asset in ep[0].get("selected_assets", []):
                if asset["scope"] not in seen_assets:
                    seen_assets.add(asset["scope"])
                    yield asset

        episode = ep[0]["episode"]
        script = ep[0].get("script_inventory", [])
        sources = script or [row for segment in ep for row in segment["source"]]
        board = job("S1", f"episode-{episode}-storyboard", [*sources, *[s["board"] for s in ep]])
        if not script:
            board["missing"] = {"S-A1": "Full original episode script unavailable."}
        yield board

        keys = []
        for s in ep:
            sid = s["id"]
            images = s["images"]
            keyframes = [r for r in images if r["role"] in ("first_frame","last_frame","keyframe","grid")]
            if images and include_auxiliary:
                yield job("REF",sid,[*s["source"],s["board"],s["request"],*images])
            if include_auxiliary:
                yield from s.get("uses", [])
            for k in keyframes:
                keys.append((s,k))
                yield job("I1", k["id"], [k])
                prompt = s.get("image_prompts", {}).get(k["id"])
                task = job("I2", k["id"], [k,prompt] if prompt else [k])
                if not prompt:
                    task["unavailable"] = "Submitted prompt for this image version is missing."
                yield task
                refs = s.get("origins", {}).get(k["id"], [])
                grid = k["role"] == "grid"
                task = job("I3", k["id"], [k,*refs], () if grid else ("I-D1","I-D4"))
                if not refs:
                    required = ["I-C1","I-C2","I-C3","I-D3"]
                    if not grid:
                        required.append("I-D5")
                    task["missing"] = {c:"Bound image reference unavailable." for c in required}
                yield task

            # Native sessions retain the selected generation; manifests supply an episode interval.
            track = s.get("clip_timeline") or s.get("timeline")
            segment = dict(s, timeline=track)
            start, end = s["start"], s["end"]
            yield timed_job("V1", [segment], "video", start, end, [])
            task = timed_job("V2", [segment], "video", start, end, [s["request"], *images],
                             () if keyframes else ("V-B3",))
            if not s["request"].get("text"):
                task["missing"] = {c: "Submitted video prompt unavailable."
                                   for c in ("V-B1", "V-B2", "V-D2", "V-D4")}
            yield task
            mode = "av" if track and track["has_audio"] else "video"
            task = timed_job("V3", [segment], mode, start, end, [*s["source"], s["board"]])
            if track:
                task["segment_probe"] = {k: segment[k] for k in ("id","start","end","timeline","clip","episode")}
            yield task

            for cut in s.get("cuts", []):
                sides = [dict(s,end=cut),dict(s,start=cut)]
                for group in ("MV1","MV2"):
                    yield shot_comparison(group,sides,max(s["start"],cut-3),min(s["end"],cut+3),
                                          f"{sid}-cut-{cut:g}",cut=True)

        # Each comparison uses ordered evidence from distinct shot segments.
        collection = [(k["id"],k["seq"],k.get("sha256")) for _,k in keys]
        key_segments = {s["id"] for s,k in keys}
        if len(key_segments) > 1:
            yield dict(job("MI1", f"ep{episode}-keys",
                           [r for s,k in keys for r in (k,s["board"])]), keyframe_collection=collection)
        previous = {}
        for index, right in enumerate(ep):
            peers = {index-1} if index else set()
            anchors = [("character", str(x)) for x in right.get("entities",[])]
            if right.get("scene"):
                anchors.append(("scene", right["scene"]))
            peers.update(previous[a] for a in anchors if a in previous)
            for n in sorted(peers):
                left = ep[n]
                scope = f'{left["id"]}-to-{right["id"]}'
                start,end = max(left["start"],left["end"]-4), min(right["end"],right["start"]+4)
                if n == index-1:
                    yield shot_comparison("MV2",[left,right],start,end,scope)
                rows = []
                unavailable = None
                for side in (left,right):
                    rows.append(side["board"])
                    lo = side["start"]
                    while lo < side["end"]:
                        hi = window_end(lo, side["end"])
                        media, error = evidence([side],"video",lo,hi)
                        rows.extend(media)
                        unavailable = unavailable or error
                        lo = hi
                task = job("MV1",scope,rows)
                if unavailable:
                    task["unavailable"] = unavailable
                yield task
            previous.update((a,index) for a in anchors)


def present(rows):
    meta, paths = [], []
    for r in rows:
        d = {k:v for k,v in r.items() if k not in ("image","sha256","seq","request","clip","window")}
        if "image" in r:
            paths.append(r["image"])
            d["image_number"] = len(paths)
        if "window" in r:
            path = render(r["window"])
            if path not in paths:
                paths.append(path)
            d["media_number"] = paths.index(path)+1
        meta.append(d)
    return json.dumps(meta,ensure_ascii=False),paths


def check(result,cards,items, *, cross_segment=False):
    rows = result["results"]
    if sorted(r["dimension"] for r in rows)!=sorted(cards):
        raise ValueError("Missing, unknown or repeated dimension")
    indexed = {r["id"]:r for r in items}
    for r in rows:
        detected = r["status"]=="detected"
        if r["status"] not in ("detected","not_detected","uncertain","not_applicable") :
            raise ValueError("Invalid status/reason")
        if detected is False:
            r.setdefault("findings",[])
        if not r.get("reason") and r["status"] in ("not_applicable","uncertain"):
            raise ValueError("Missing reason for absent evidence")
        if not isinstance(r["findings"],list) or detected!=bool(r["findings"]):
            raise ValueError("Inconsistent findings")
        for finding in r["findings"]:
            ev = finding["evidence"]
            if not ev or not all(isinstance(finding.get(k),str) and finding[k].strip() for k in ("observation","subject")):
                raise ValueError("Incomplete finding")
            if any(not isinstance(x,dict) or x.get("id") not in indexed or not isinstance(x.get("observed"),str) or not x["observed"].strip() for x in ev):
                raise ValueError("Invalid evidence citation")
            check_finding(r["dimension"], finding, indexed)
            if r["dimension"] == "S-B2":
                roles = {indexed[x["id"]]["role"] for x in ev if x.get("quote")}
                if "storyboard" not in roles or not roles.intersection({"source", "script_span"}):
                    raise ValueError("Quote the required detail in the script and the corresponding storyboard shot.")

            timed = [x for x in ev if "window" in indexed[x["id"]]]
            if any("window" in it for it in items) and not timed:
                raise ValueError("Temporal finding must cite the media")
            if r["dimension"]=="V-E1" and "line misread or words dropped" in finding["attribution_tags"]:
                source = indexed.get(finding.get("source_id"))
                quote = finding.get("expected_quote")
                def contains(text):
                    if isinstance(text,(dict,list)):
                        children = text.values() if isinstance(text,dict) else text
                        return any(contains(v) for v in children)
                    return isinstance(text,str) and quote in text
                if (not isinstance(quote,str) or not quote.strip() or not source
                        or source["role"] not in ("source","storyboard")
                        or source["id"] not in {e["id"] for e in ev} or not contains(source.get("text"))):
                    raise ValueError("For a misread or missing line, cite the source or storyboard by source_id and copy the line verbatim into expected_quote")
                if any(not (indexed[x["id"]]["covers_segment"] or indexed[x["id"]].get("covers_unit")) for x in timed):
                    raise ValueError("The audio window must cover the full unit or segment to establish an omitted line")
            for x in timed:
                row = indexed[x["id"]]
                lo, hi = x.get("start_s"), x.get("end_s")
                if (type(lo) not in (int,float) or type(hi) not in (int,float)
                        or not row["local_start"] <= lo < hi <= row["local_end"]):
                    raise ValueError(f"The cited clip requires numeric start_s and end_s within {row['local_start']} <= start_s < end_s <= {row['local_end']}. Use uncertain if the event cannot be located.")
                origin = row["window"]["start"] + row["window"].get("episode_offset", 0)
                x["episode_start_s"] = round(origin + lo,6)
                x["episode_end_s"] = round(origin + hi,6)
            if r["dimension"].startswith(("MV-","MI-")) and len({x["id"] for x in ev if ("image" in indexed[x["id"]] or "window" in indexed[x["id"]])})<2:
                raise ValueError("Cross-shot finding requires two media citations")
            if r["dimension"].startswith(("MV-", "MI-")):
                segments = {item.get("side",item["segment"]) for item in items if item.get("segment") and ("image" in item or "window" in item)}
                cited = {indexed[x["id"]].get("side",indexed[x["id"]].get("segment")) for x in ev if ("image" in indexed[x["id"]] or "window" in indexed[x["id"]])}
                cited.discard(None)
                if (cross_segment or len(segments) > 1) and len(cited) < 2:
                    raise ValueError("Cross-segment comparison must cite a frame from each side")
    return rows


def missing_speech(task,rows,reason):
    seg=task.get("segment_probe")
    board=next((r for r in rows if r["role"]=="storyboard"),{})
    shots=board.get("text")
    if not seg or not isinstance(shots,list):
        return
    track=seg["timeline"]
    if track["has_audio"]:
        media,_=evidence([seg],"audio",seg["start"],seg["end"])
        if not media or not digital_silence(media[0]):
            return
    probe=dict(id=f'{seg["id"]}-audio-probe',role="audio_stream_probe",seq=track["seq"],segment=seg["id"],
                       episode=seg.get("episode"),clip=seg.get("clip", track["seq"]),segment_offset=0,
                       sha256=track["sha256"],seconds=seg["start"],end_seconds=seg["end"],text=reason)
    findings = []
    for shot in shots:
        if not isinstance(shot,dict): continue
        for voice in shot.get("speech") or []:
            if not isinstance(voice,dict) or voice.get("kind") not in ("dialogue","narration","voiceover"):
                continue
            quote=voice.get("text")
            if not isinstance(quote,str) or not quote.strip(): continue
            ref = dict(id=board["id"], observed=quote, quote=quote)
            if shot.get("unit_id") is not None:
                ref["unit_id"] = shot["unit_id"]
            findings.append(dict(tag="line misread or words dropped",attribution_tags=["line misread or words dropped"],
                expected=f"分镜要求可听到台词“{quote}”",severity="moderate",subject=voice.get("speaker") or "语音",
                expected_quote=quote,source_id=board["id"],observation="分镜明确要求可听台词，整个生成段无可听信号",
                evidence=[ref,dict(id=probe["id"],observed=reason)]))
    if findings:
        return probe, findings


def run_job(store,j,judge):
    if not all(within_episode_scope(code) for code in j["cards"]):
        raise ValueError("Scan contains a dimension outside the episode evaluation scope")
    rows = j["items"]
    header, footer = TEMPLATES.get(j["group"], (BINDING_HEADER, TEMPLATES["S1"][1].split("\n# JSON Example", 1)[0]))
    signature = [VERSION,MODEL,header,footer,j,
                 [(dimension_name(c), allowed_tags(c)) for c in j["cards"]]]
    sig = digest(signature)
    cached = store.latest("diagnostic_scan",sig)
    if cached:
        return store.get(cached)
    na = {code:j.get("na_reasons",{}).get(code,"所需产物或集数不适用")
          for code in j["na"] if code in j["cards"]}
    cards = {k:v for k,v in j["cards"].items() if k not in na}
    unavailable = j.get("unavailable")
    missing = dict(j.get("missing", {}))
    results_from_probe = []
    speech = {"V3":"V-E1", "MV2":"MV-E1"}.get(j["group"])
    probe_segment = j.get("segment_probe")
    if speech in cards and not unavailable and speech not in missing:
        media = [r for r in rows if "window" in r]
        no_track = probe_segment and not probe_segment["timeline"]["has_audio"]
        if no_track or (media and j["group"] != "MV2" and all(digital_silence(r) for r in media)):
            reason = "No audio track." if no_track else "The target interval is digitally silent."
            absence = missing_speech(j,rows,reason) if probe_segment else None
            if absence:
                probe,findings = absence
                rows = [*rows,probe]
                results_from_probe.append(dict(dimension=speech,status="detected",reason=reason,findings=findings))
            else:
                missing[speech] = reason
            cards.pop(speech)
    for code in missing:
        cards.pop(code,None)
    result = []
    if unavailable:
        result = [dict(dimension=c,status="uncertain",reason=unavailable,findings=[]) for c in cards]
    elif cards:
        if j["group"] == "S1":
            meta, citations = storyboard_evidence(rows)
            paths = []
        elif j["group"] in GROUPS:
            meta, paths, citations = media_evidence(j["group"], rows, render)
        else:
            citations = {}
            meta, paths = present(rows)
        dimensions = {dimension_name(code): code for code in cards}
        instructions = [header, "# Evaluation Dimensions & Attribution Tags"]
        for title, code in dimensions.items():
            checklist = cards[code]
            if not checklist.startswith("- "):
                checklist = "- " + checklist
            tags = "\n".join("- " + tag for tag in allowed_tags(code))
            instructions.extend(["## " + title, checklist, "Allowed tags:", tags])
        if any(r.get("role") == "output_frame" for r in rows):
            footer = footer.replace("\n# Severity", "\n- " + FRAME_EVIDENCE + "\n# Severity", 1)
        instructions.append("# Detection Rules\n" + footer)
        instructions.append("# Evidence")
        if j["group"] not in GROUPS:
            instructions.append("Review target: "+j.get("artifact_scope",j["scope"]))
        instructions.append(meta)
        prompt = "\n".join(instructions)
        for attempt in range(3):
            try:
                response = judge(prompt,paths)
            except json.JSONDecodeError:
                if attempt==2:
                    raise
                prompt+=read_prompt("detection", "scanner_run_job_instruction")
                continue
            except RuntimeError as exc:
                if "datainspectionfailed" not in str(exc).lower().replace("_",""):
                    raise
                result = [dict(dimension=c,status="uncertain",reason="provider_declined_input",
                               findings=[]) for c in cards]
                break
            try:
                named_rows = response["results"]
                if not isinstance(named_rows, list) or any(
                    not isinstance(row, dict) or not isinstance(row.get("dimension"), str)
                    or row["dimension"] not in dimensions for row in named_rows
                ):
                    raise ValueError("Copy the exact dimension heading for each row.")
                normalized = {"results": [dict(row, dimension=dimensions[row["dimension"]]) for row in named_rows]}
                if j["group"] in GROUPS:
                    resolve_citations(normalized["results"], citations)
                result = check(normalized,cards,rows,cross_segment=j["group"] in ("MV1","MV2"))
                break
            except (ValueError,KeyError,TypeError) as exc:
                if attempt>=2:
                    if any("window" in r for r in rows) and isinstance(exc,ValueError):
                        result = [dict(dimension=c,status="uncertain",
                            reason="连续媒体判读未通过证据校验："+str(exc),findings=[]) for c in cards]
                        break
                    if j["group"]=="MV1":
                        if len(cards)>1:
                            result=[row for c,v in cards.items() for row in run_job(store,dict(j,cards={c:v},na=[]),judge)["data"]["results"]]
                        else:
                            result=[dict(dimension=c,status="uncertain",reason="视觉证据引用校验失败："+str(exc),findings=[]) for c in cards]
                        break
                    if j["group"] == "S1":
                        if len(cards) == 1:
                            result = [dict(dimension=next(iter(cards)), status="uncertain",
                                           uncertainty_kind="validation_error", reason=str(exc), findings=[])]
                        else:
                            result = [row for code, card in cards.items()
                                      for row in run_job(store, dict(j, cards={code:card}, na=[], missing={}), judge)["data"]["results"]]
                        break
                    raise
                prompt += "\nCorrect the response and return the full JSON object. Validation error: "+str(exc)
    result.extend(results_from_probe)
    for k,reason in missing.items():
        result.append(dict(dimension=k,status="uncertain",reason=reason,findings=[]))
    for k,reason in na.items():
        result.append(dict(dimension=k,status="not_applicable",reason=reason,findings=[]))
    for row in result:
        if row["status"] == "uncertain":
            if row["reason"].startswith(("连续媒体判读未通过证据校验", "视觉证据引用校验失败")):
                row["uncertainty_kind"] = "validation_error"
            elif row["reason"] == "provider_declined_input":
                row["uncertainty_kind"] = "provider_error"
            else:
                row.setdefault("uncertainty_kind", "insufficient_evidence")
    problems = instances(str(store.path.resolve()), j, rows, result)
    seq = store.record("diagnostic_scan",sig,dict(protocol=VERSION,model=MODEL,group=j["group"],
                       scope=j["scope"],results=result,items=rows,problem_instances=problems),inputs=list(dict.fromkeys(r["seq"] for r in rows)))
    return store.get(seq)
