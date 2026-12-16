"""Version-bound checks for an in-progress native production, without memory retrieval."""
import json
from pathlib import Path

from core.production_media import save_record, signature
from longvideoharness import Harness
from longvideoharness.diagnostics.detection.native import item, filehash
from longvideoharness.diagnostics.detection.media import timeline
from longvideoharness.diagnostics.detection.scanner import job, jobs, run_job
from longvideoharness.diagnostics.diagnosis.provider import judge_object


def note(data, stage, artifact, payload):
    folder = Path(data["production_gate"]) / "checks" / stage
    folder.mkdir(parents=True, exist_ok=True)
    save_record(folder / (signature([artifact, payload]) + ".json"),
                dict(artifact=artifact, stage=stage, **payload))


def source(store, role, key, text, **meta):
    version = signature([role, key, text, meta])
    seq = store.latest("production_input", version)
    if seq is None:
        seq = store.record("production_input", version, dict(role=role, artifact=key, value=text))
    return item(f"{role}-{seq}", role, seq, text=text, **meta)


def inspect(data, store, task):
    event = run_job(store, task, judge_object)
    result = event["data"]
    issues = result["problem_instances"]
    note(data, task["group"], task["scope"], dict(scan=event["seq"], problems=issues,
         uncertain=[r for r in result["results"] if r["status"]=="uncertain"]))
    return issues


def board_rows(store, seg):
    sid = seg["segment_id"]
    shots = seg["shots"]
    board = source(store, "storyboard", sid, [{k:v for k,v in s.items() if k != "source_text"} for s in shots], segment=sid)
    passages = [source(store,"source",sid,s["source_text"],segment=sid) for s in shots if s.get("source_text")]
    return board, passages


def storyboard(data, segments):
    store = Harness(Path(data["production_gate"])/"evidence")
    rows = []
    for seg in segments:
        board, passages = board_rows(store, seg)
        rows.extend([board,*passages])
    return inspect(data,store,job("S1","episode-"+str(segments[0]["segment_id"]),rows))


def clip_checks(data, seg, path, record):
    folder = Path(data["production_gate"])
    store = Harness(folder/"evidence")
    sid = seg["segment_id"]
    board, passages = board_rows(store, seg)
    request = source(store,"submitted_prompt",sid,record["submitted_prompt"],segment=sid)
    selected = source(store,"render",sid,filehash(path),segment=sid)
    track = timeline(path,folder/"media",selected["seq"])
    images = []
    for n,m in enumerate(record["materials"],1):
        ref = source(store,"attachment",sid,[m["role"],filehash(m["selected"]),m["brief"]],segment=sid)
        images.append(item(ref["id"],m["role"],ref["seq"],image=m["selected"],segment=sid,
                           brief=m["brief"],request_image_number=n))
    row = dict(id=sid,episode=1,start=0,end=track["duration"],source=passages,board=board,
               request=request,images=images,clip=selected["seq"],timeline=track)
    issues = []
    for task in jobs([[row]]):
        if task["group"] in ("V1","V2","V3"):
            issues.extend(inspect(data,store,task))
    return issues


def ranked(issues):
    return tuple(sum(p["severity"]==level for p in issues) for level in ("critical","major","moderate"))


def review_clip(data, seg, clip, state, agent, *, memory=None, locked=False):
    from core.production_media import usable_video
    from core.video_submission import Submission
    from models.video_client import VideoClient
    first = clip["selected"]
    initial = clip["records"][first]
    audit = clip.get("production_check", {})
    if audit.get("finished") and first == audit.get("selected"):
        return
    issues = clip_checks(data, seg, first, initial)
    actionable = [p for p in issues if p["severity"] in ("major","critical")]
    audit = dict(original=first, problems=issues, selected=first)
    from integrations.longvideoharness.submission import mode
    policy = mode(data)
    if policy != "off":
        from integrations.longvideoharness.quality import triage, review
        store = memory.store if memory else Harness(Path(data["production_gate"])/"evidence")
        targets = triage(store, seg["segment_id"], issues, policy)
        if policy == "on":
            if locked:
                audit.update(reason="manual_selection")
            elif targets:
                review(memory, data, seg, clip, audit, agent, targets, clip_checks)
            actionable = []
    if actionable:
        # Frozen native baseline for off/shadow experiments only.
        fields = [dict(subject=p["subject"], expected=p["expected"], observed=p["observed"])
                  for p in actionable]
        prompt = initial["submitted_prompt"] + "\n<correction>Preserve the original script, casting and reference assignments. Address these observed discrepancies only where consistent with the instructions above.\n" + json.dumps(fields,ensure_ascii=False) + "\n</correction>"
        target = Path(first).with_name(Path(first).stem+"_checked.mp4")
        journal = Submission(target.with_suffix(".retry-receipt"),str(target))
        client = VideoClient()
        params = initial["params"]
        def generate(destination):
            agent._check_cancel()
            client.generate_video(prompt=prompt,save_path=destination,**params)
            return prompt,None,None
        submitted,_ = journal.run(client,generate,params["model"])
        if not usable_video(target):
            raise ValueError("Retry produced no decodable video")
        second = str(target)
        version = dict(initial,submitted_prompt=submitted,original_prompt=prompt)
        version.pop("observation",None)
        revised = clip_checks(data,seg,second,version)
        if second not in clip["versions"]:
            clip["versions"].append(second)
        clip["records"][second]=version
        if ranked(revised) < ranked(issues):
            clip["selected"]=second
        audit.update(candidate=second, candidate_problems=revised, selected=clip["selected"])
    clip["production_check"]=dict(audit,finished=True)
    save_record(state,clip)
    note(data,"clip_selection",seg["segment_id"],clip["production_check"])
