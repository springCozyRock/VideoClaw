"""Evidence-backed review of a cut and a paired reference-only intervention."""
from longvideoharness.memory.l4_transcripts.store import encode


def observe_cut(store, key, clips, frames, note, judge, model):
    """Frames contain their source clip seq, clip-relative time, media path and digest."""
    if len(clips) != 2 or any(not any(f["clip"] == seq for f in frames) for seq in clips):
        raise ValueError("Both sides of the cut need visible evidence")
    quote = store.get(note)["data"]["summary"]
    evidence = store.record("cut_frames",key,frames,inputs=clips)
    review = judge(frames,quote)
    for side in ("left","right"):
        if review.get(side) not in ("match","conflict","unclear"):
            raise ValueError("Missing material verdict for "+side)
    if review.get("layout") not in ("consistent","changed","unclear") or not review.get("observation"):
        raise ValueError("Missing layout or visual observation")
    return store.record("cut_review",key,dict(review,model=model),inputs=[evidence,note])


def submitted_request(store, clip):
    """Follow immutable result/receipt ancestry for both live and replayed clips."""
    queue = [clip]
    seen = set()
    while queue:
        seq = queue.pop()
        if seq in seen:
            continue
        seen.add(seq)
        event = store.get(seq)
        if event["kind"] in ("submitted_request","video_attempt"):
            return seq
        queue.extend(event["inputs"])
    raise ValueError("No recorded request for the reviewed clip")


def attribute(store,key,review,requests,decision,look,note):
    """Locate a conflicting submitted attachment using its version-specific check."""
    if len(requests)!=2 or store.get(review)["kind"]!="cut_review":
        raise ValueError("Attribution requires two submitted requests and a cut review")
    checks = [store.get(seq) for seq in store.get(decision)["inputs"]
              if store.get(seq)["kind"] == "reference_check"]
    observation = store.get(review)
    cut_clips = store.get(observation["inputs"][0])["inputs"]
    if requests != [submitted_request(store,c) for c in cut_clips] or observation["inputs"][1:]!=[note]:
        raise ValueError("Submitted requests do not belong to the reviewed cut and source")
    conflicts = []
    for req in requests:
        event = store.get(req)
        if event["kind"] not in ("submitted_request","video_attempt"):
            raise ValueError("Expected an actual historical request")
        paths = event["data"].get("params",event["data"]).get("reference_image_paths",[])
        for check in checks:
            ref_id, source_note = check["inputs"]
            ref = store.get(ref_id)
            if (source_note == note and look in ref["entities"] and ref["data"]["path"] in paths
                    and check["data"]["status"] == "conflict"):
                conflicts.append(check["seq"])
    if not conflicts:
        raise ValueError("No conflict established for an attachment actually submitted")
    evidence = store.record("attribution",key,
        dict(look=look,stage="reference_generation",finding="Submitted reference conflicts with grounded source requirement",
             cut_status=store.get(review)["data"]),inputs=[review,*requests,decision,*dict.fromkeys(conflicts)])
    return store.record("hypothesis",key,dict(variable="reference_image_paths",look=look,
        prediction="Replacing the conflicting reference will make both sides match without a new layout change"),
        inputs=[evidence,note])


def validate_pair(store,key,hypothesis,control,treatment,control_review,treatment_review,old_path,new_path,*,scene,look,note,candidate,reference_check=None):
    """Reject multi-variable experiments before recording a validation outcome."""
    if len(control)!=2 or len(treatment)!=2 or old_path==new_path:
        raise ValueError("Two matched segments and distinct reference versions required")
    pairs = []
    for left,right in zip(control,treatment):
        a,b = store.get(left),store.get(right)
        if a["kind"]!="trial_clip" or b["kind"]!="trial_clip":
            raise ValueError("Expected actual trial clips")
        pa,pb = dict(a["data"]["params"]),dict(b["data"]["params"])
        ra,rb = pa.pop("reference_image_paths"),pb.pop("reference_image_paths")
        if (a["data"]["prompt"]!=b["data"]["prompt"] or pa!=pb or pa.get("seed") is None
                or ra.count(old_path)!=1 or [new_path if p==old_path else p for p in ra]!=rb):
            raise ValueError("Control and treatment differ beyond the reference intervention")
        pairs.append([left,right])
    def checked(seq,expected):
        event=store.get(seq)
        if event["kind"]!="cut_review" or store.get(event["inputs"][0])["inputs"]!=expected:
            raise ValueError("Review does not belong to the supplied clips")
        return event
    base, test = checked(control_review,control), checked(treatment_review,treatment)
    if base["inputs"][1:]!=test["inputs"][1:] or base["data"]["model"]!=test["data"]["model"]:
        raise ValueError("Reviews use different requirements or judges")
    a,b = base["data"],test["data"]
    sides = ("left","right")
    outcome = "inconclusive"
    if any(a[s]=="conflict" for s in sides) and all(b[s]=="match" for s in sides) and b["layout"]=="consistent":
        outcome = "supported"
    elif any(a[s]=="match" and b[s]=="conflict" for s in sides) or (a["layout"]=="consistent" and b["layout"]=="changed"):
        outcome = "contradicted"
    ref = store.get(candidate)
    anticipation = store.get(note)
    predicted = store.get(hypothesis)
    if (predicted["kind"] != "hypothesis" or note not in predicted["inputs"] or predicted["data"]["look"]!=look
            or ref["kind"]!="reference_version" or ref["data"]["path"]!=new_path or look not in ref["entities"]
            or anticipation["key"]!="anticipation/"+scene+"/"+look or base["inputs"][1:]!=[note]):
        raise ValueError("Experiment target disagrees with source or hypothesis")
    check_inputs = []
    if reference_check is not None:
        check = store.get(reference_check)
        if (check["kind"]!="reference_check" or check["inputs"]!=[candidate,note]
                or check["data"]["status"]!="match"):
            raise ValueError("Missing positive visual evidence for this input version")
        check_inputs.append(reference_check)
    return store.record("validation",key,dict(outcome=outcome,pairs=pairs,old=old_path,new=new_path,
        reference_check=reference_check,
        scene=scene,look=look,note=note,candidate=candidate,
        scope="one matched seed per segment"),inputs=[hypothesis,control_review,treatment_review,*control,*treatment,note,candidate,*check_inputs])


def consolidate(store, db, event):
    """Called in the Dreaming cursor transaction. Later verdicts revise the scoped note."""
    d = event["data"]
    if "candidate" not in d:
        return
    quote = store.get(d["note"])["data"]["summary"]
    summary = (f"Preserve the established physical construction across cuts when visible: {quote}."
               if d["outcome"] == "supported" else f"Reference-only repair for {quote}: {d['outcome']} in the matched trial.")
    note = dict(task="adaptive_reference", summary=summary, status=d["outcome"], note=d["note"],
                candidate=d["candidate"])
    inputs = [event["seq"],*event["inputs"]]
    payload = tuple(map(encode,(note,inputs,[d["look"]],[])))
    store._insert(db,"note","experience/"+d["scene"]+"/"+d["look"],payload,inputs)
    if d.get("reference_check"):
        check = store.get(d["reference_check"])
        # This finding describes only the tested input image. It cannot promote a video result.
        status = "supported" if d["outcome"] != "contradicted" else "needs_review"
        input_note = dict(task="adaptive_reference",scope="input_image",status=status,
                          summary=check["data"]["observation"],note=d["note"],candidate=d["candidate"])
        payload = tuple(map(encode,(input_note,inputs,[d["look"]],[])))
        store._insert(db,"note","input_experience/"+d["scene"]+"/"+d["look"],payload,inputs)
