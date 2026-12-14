"""Measure retrieval and exact submissions against the saved production, then perturb copies."""
from collections import Counter
from copy import deepcopy

from longvideoharness import StageBlocked
from longvideoharness.adapters.videoclaw import VideoClaw
from longvideoharness.adapters.shot_video import prepare as propose
from longvideoharness.dreaming import prepare


def evaluate(store, events, case, clips, references, media_root):
    adapter = VideoClaw(store, media_root, replay=True)
    checks, targets = [], []

    def check(name, actual, expected, *, controlled=False):
        checks.append(dict(name=name, observed=actual, expected=expected, passed=actual == expected,
                           source="controlled" if controlled else "saved"))

    def target(name, observed, expected):
        targets.append(dict(name=name, observed=observed, expected=expected, met=observed == expected))

    def group(kind):
        return {e["key"]: e for e in events if e["kind"] == kind}

    assets = group("asset")
    boards = group("storyboard_saved")
    shots = group("story_event")
    contexts = group("context_compiled")
    requests = group("submitted_request")
    check("complete_segment_coverage", [len(boards), len(requests), clips], [case["segments"]] * 3)
    check("complete_shot_coverage", [len(shots), len(contexts)], [case["shots"]] * 2)
    check("same_segment_ids", sorted(requests), sorted(boards))
    check("context_gaps", [k for k, c in contexts.items() if c["data"]["gaps"]], [])
    check("unresolved_parents", len({p for e in events for p in e["inputs"]} -
                                    {e["seq"] for e in events}), 0)

    cast_known = 0
    previous = []
    eligible, retrieved, leaks = [], [], []
    actual_refs = {}
    for key, shot in shots.items():
        ctx = contexts[key]["data"]
        actual_refs[key] = [i["key"] for i in ctx["items"] if i["kind"] == "asset"
                            and assets[i["key"]]["data"]["group"] == "characters"]
        history = [i for i in ctx["items"] if i["kind"] == "story_event"]
        if any(i["seq"] > shot["seq"] or i["position"] >= shot["position"] for i in history):
            leaks.append(key)
        # Unknown presence in a legacy board is not a negative example.
        visible = shot["data"]["visible_cast"]
        if visible is None:
            continue
        cast_known += 1
        nearest = next((e for e in reversed(previous)
                        if e["position"][0] == shot["position"][0]
                        and e["data"]["scene"] == shot["data"]["scene"]
                        and set(visible).intersection(e["data"]["visible_cast"])), None)
        if nearest:
            eligible.append(key)
            if any(i["seq"] == nearest["seq"] for i in history):
                retrieved.append(key)
        previous.append(shot)
    check("future_context_leaks", leaks, [])
    for key, expected in case.get("anchors", {}).items():
        check("character_refs/" + key, actual_refs[key], expected)

    for key, expected in case.get("segment_looks", {}).items():
        entity = assets[expected]["data"]["entity"]
        looks = [m["brief"]["look_id"] for m in requests[key]["data"]["materials"]]
        check("selected_look/" + key, [k for k in looks if assets[k]["data"]["entity"] == entity],
              [expected])

    # Compile from original inputs before reading the shot annotations. A valid text fallback
    # can convey the intended look, but never count it as a delivered reference image.
    proposals, legacy, channels, scopes = {}, {}, {}, {}
    for segment, request in requests.items():
        rec = request["data"]
        model = rec["params"].get("model") or ""
        _, _, proposals[segment] = propose(adapter, boards[segment]["data"], rec["materials"],
                                          media_slots=30 if model == "doubao-seedance-2-5-260628" else 10,
                                          model=model)
        ctx = proposals[segment]
        scopes[segment] = {item["look_id"]: dict(units=item["units"], channel=channel,
                           index=item.get("index"))
                           for channel, field in (("image", "role_slots"), ("text", "text_only"))
                           for item in ctx[field] if item["units"]}
    for key, expected in case.get("shot_looks", {}).items():
        entity = assets[expected]["data"]["entity"]
        legacy[key] = [k for k in actual_refs[key] if assets[k]["data"]["entity"] == entity]
        segment, unit = key.split("/")
        ctx = proposals[segment]
        look = ctx["shots"][unit].get(entity)
        channels[key] = next((label for label, group in (("image", "role_slots"), ("text", "text_only"))
                              for item in ctx[group] if item["look_id"] == look and unit in item["units"]
                              and any(look in line for line in ctx["constraints"])), "missing")
        target("look_at_shot/" + key, [look] if channels[key] != "missing" else [], [expected])
    if "known_cast" in case:
        check("cast_coverage", cast_known, case["known_cast"])
        check("history_denominator", len(eligible), case["eligible_history"])
    coverage = dict(shots=len(shots), requests=len(requests), known_cast=cast_known,
                    unknown_cast=len(shots) - cast_known, eligible_history=len(eligible),
                    nearest_history_hits=len(retrieved), history_misses=sorted(set(eligible) - set(retrieved)),
                    saved_gates=dict(Counter(
                        e["data"]["status"] for e in events if e["kind"] == "stage_gate")))
    if eligible:
        check("nearest_prior_shot", coverage["history_misses"], [])

    # The saved request has no original L1 text. Only its ordered images can be audited.
    # Track text coverage from today's compiler separately from that historical check.
    statuses, omitted, baseline, slots = {}, [], [], 0
    for key, request in requests.items():
        rec = request["data"]
        materials = rec["materials"]
        images = [m["selected"] for m in references if m["segment_id"] == key]
        if not images or not all(images) or images != [m["selected"] for m in materials]:
            raise ValueError(f"{key}: missing selected materials")
        lines, refs = adapter.video_context(boards[key]["data"], materials)
        keys = {store.get(seq)["key"] for line, seq in zip(lines, refs) if line.strip()}
        ctx = proposals[key]
        for i, m in enumerate(materials, 1):
            look = m["brief"].get("look_id")
            if look and assets[look]["data"]["group"] == "characters":
                slots += 1
                if look not in keys:
                    baseline.append([key, look])
                if not any(item["index"] == i and item["look_id"] == look for item in ctx["role_slots"]) or not any(
                        line.startswith((f"Image {i}:", f"@图片{i}:")) and f"({look})" in line
                        for line in ctx["constraints"]):
                    omitted.append([key, look])
        context = store.record("video_context", key, dict(media=images, text=[]), inputs=request["inputs"])
        statuses[key] = submission(adapter, context, rec["params"])[0]
    coverage.update(character_slots=slots, missing_role_text=omitted, legacy_missing_role_text=baseline,
                    legacy_shot_looks=legacy, shot_look_channel=channels, proposed_look_scopes=scopes,
                    memory_gaps={k: ctx["gaps"] for k, ctx in proposals.items() if ctx["gaps"]},
                    proposed_additions={k: [r["look_id"] for r in ctx["additions"]]
                                        for k, ctx in proposals.items() if ctx["additions"]})
    target("characters_missing_from_compiled_text", omitted, [])
    check("submitted_slot_mismatches", [k for k, v in statuses.items() if v != "passed"], [])

    key = next(iter(requests))
    request = requests[key]
    rec = request["data"]
    materials = rec["materials"]
    lines, refs = adapter.video_context(boards[key]["data"], materials)
    paths = [m["selected"] for m in materials]
    if not lines or len(paths) < 2:
        raise ValueError("Insufficient data for reference perturbations")
    context = store.record("video_context", key, dict(media=paths, text=lines), inputs=refs)
    params = dict(rec["params"], prompt="\n".join(lines), reference_image_paths=paths)

    def probe(label, params, expected):
        status, plans = submission(adapter, context, params)
        check(label, [status, [[p["action"], p["target"] == context] for p in plans]],
              expected, controlled=True)

    blocked = ["blocked", [["recompile_context", True]]]
    probe("intact_request", params, ["passed", []])
    probe("drop_image", dict(params, reference_image_paths=paths[:-1]), blocked)
    probe("swap_images", dict(params, reference_image_paths=[paths[1], paths[0], *paths[2:]]), blocked)
    probe("drop_text", dict(params, prompt=""), ["review", []])
    if case["id"] == "msv01":
        rabbit_probes(store, shots, boards[key], check)
    if case["id"] == "msv08":
        keyframe_probe(store, boards[key], request, check)
        costume_probe(shots["seg_01_01/U001"], check)
    return dict(coverage=coverage, checks=checks, targets=targets)


def submission(adapter, context, params):
    try:
        result = adapter.before_submit(context, params)
    except StageBlocked as exc:
        return exc.decision["status"], exc.decision.get("repairs", [])
    # A descriptive result alone cannot stop the host from paying for a video.
    return ("not_enforced" if result["status"] == "blocked" else result["status"]), []


def rabbit_probes(store, shots, board, check):
    first = shots["seg_01_01/U001"]
    joint = store.retrieve(task="story_events", entities=["char_1", "char_2"],
                           position=first["position"], as_of=first["seq"])
    check("joint_cast_at_opening", [i["seq"] for i in joint["items"]], [first["seq"]])
    # U002 has only the small rabbit. Swap actor while keeping all other evidence fixed.
    for actor, expected in (("char_1_00", ["passed", []]), ("char_2_00", ["blocked", ["patch_shot"]])):
        data = deepcopy(board["data"])
        shot = next(s for s in data["shots"] if s["unit_id"] == "U002")
        shot["performance_beats"] = [{"actor_look_id": actor}]
        seq = store.record("storyboard_input", board["key"], data, inputs=board["inputs"])
        result = store.after_artifact(seq)
        check("actor/" + actor, [result["status"], [p["action"] for p in result.get("repairs", [])
                                                   if p["target"] == seq and p["unit"] == "U002"]],
              expected, controlled=True)


def costume_probe(shot, check):
    # Controlled conflict and an intentional change share the same source asset.
    event = deepcopy(shot)
    binding, = event["data"]["character_bindings"]
    binding["description"] = "green robe"
    event["data"]["summary"] = "She wears a red robe."
    for source, expected in (("She waits.", ["costume"]), ("She changes into a red robe.", [])):
        event["data"]["source_text"] = source
        observed = [r["field"] for r in prepare(event)["checks"] if r["asset_seq"] == binding["seq"]]
        label = "unexplained_change" if expected else "intentional_change"
        check(label, observed, expected, controlled=True)


def keyframe_probe(store, board, request, check):
    """Attach a rejected frame to one branch and add a newer, unused version with the same key."""
    frame = request["data"]["materials"][0]["selected"]
    native = dict(role="keyframe", selected=frame, records={frame: {"review": {"is_acceptable": False}}})
    old = store.record("material", "probe/frame", dict(native=native), inputs=[board["seq"]])
    bad = store.record("clip_version", "probe/used", {}, inputs=[old])
    newer = store.record("material", "probe/frame", {}, inputs=[board["seq"]])
    other = store.record("clip_version", "probe/other", {}, inputs=[newer])
    cut = store.record("episode_video", "probe/episode", {}, inputs=[bad, other])
    gate = store.after_artifact(old)
    plans = gate.get("repairs", [])
    check("rejected_keyframe", [gate["status"], [p["action"] for p in plans if p["target"] == old]],
          ["blocked", ["replace_material"]], controlled=True)
    check("affected_versions", store.affected(old, within=cut), [bad, cut], controlled=True)
