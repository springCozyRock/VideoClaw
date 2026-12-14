"""Read only frozen evidence. No Harness initialization on historical databases."""
from contextlib import closing
import hashlib
import json
import re
import sqlite3

from longvideoharness import Harness
from longvideoharness.memory.l4_transcripts.store import unpack
from longvideoharness.replay.videoclaw import replay

STAGES = ("character_design", "script_generation", "storyboard", "reference_generation", "video_generation")


def verify(data, case):
    if hashlib.sha256(data).hexdigest() != case["sha256"]:
        raise ValueError(f"{case['id']}: evidence changed, review the case before updating its digest")


def production(root, case, work, media_root):
    folder = work / "snapshot"
    folder.mkdir(parents=True)
    files = {s: (root / case["path"] / f"{s}.json").read_bytes() for s in STAGES}
    verify(b"".join(files.values()), case)
    # Deliberately omit the external assembly manifest and any live backend settings.
    for stage, data in files.items():
        (folder / f"{stage}.json").write_bytes(data)
    result = replay(folder, work / "events", media_root)
    store = Harness(work / "events")
    with store.connect() as db:
        events = [unpack(row) for row in db.execute("SELECT * FROM events ORDER BY seq")]
    references = json.loads(files["reference_generation"])["scenes"]
    return store, events, result["clips"], references


def interruption(root, case):
    data = (root / case["path"]).read_bytes()
    verify(data, case)
    status = json.loads(data)
    parts = re.search(r"one shot for each of \[(.*?)\].*?got \[(.*?)\]", status["error"])
    if status["state"] != "blocked" or not parts:
        raise ValueError("Missing the original storyboard rejection")
    expected, actual = (re.findall(r"U\d+", group) for group in parts.groups())
    return dict(stage="storyboard", state="blocked", expected=expected, actual=actual,
                duplicate_units=sorted({unit for unit in actual if actual.count(unit) > 1}))


def archived_rows(path, case):
    # Immutable only for quiescent snapshots. Never disregard uncheckpointed evidence.
    path = path.resolve(strict=True)
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError("Live database or pending journal. Use a closed snapshot")
    ids = sorted({v for pair in case["pairs"] for v in pair} | set(case["requests"]))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        rows = [db.execute("SELECT seq,kind,key,data,inputs FROM events WHERE seq=?", (i,)).fetchone()
                for i in ids]
    if None in rows:
        raise ValueError("Missing a pinned event")
    verify(json.dumps(rows, ensure_ascii=False).encode(), case)
    return {i: dict(kind=kind, key=key, data=json.loads(data), inputs=json.loads(inputs))
            for i, kind, key, data, inputs in rows}


def ordered_looks(request):
    """An attachment claim needs the submitted order, independently of the review text."""
    if request["kind"] != "submitted_request":
        raise ValueError("Expected a submitted request")
    data = request["data"]
    materials = data["materials"]
    actual = data["params"]["reference_image_paths"]
    if not actual or [m["selected"] for m in materials] != actual:
        raise ValueError("Cannot establish the submitted attachment order")
    return [(m["brief"]["look_id"], m["selected"]) for m in materials]


def reviews(root, case):
    rows = archived_rows(root / case["path"], case)
    findings = []
    for fid, rid in case["pairs"]:
        finding, review = rows[fid], rows[rid]
        if (finding["kind"] != "diagnostic_finding" or review["kind"] != "diagnostic_recheck"
                or review["inputs"][:1] != [fid]):
            raise ValueError("Review is not linked to the pinned finding")
        data = finding["data"]
        findings.append(dict(finding=fid, recheck=rid, dimension=data["dimension"],
                             observation=data["finding"]["observation"],
                             segments=sorted({e["segment"] for e in data["evidence"] if e.get("segment")}),
                             historical_verdict=review["data"]["review"]["verdict"]))
    facts = {}
    # Independent, case-specific annotations. These never enter generation or retrieval.
    if case["id"] == "story01-position":
        looks = ordered_looks(rows[72])
        prompt = rows[72]["data"]["prompt"]
        facts["request_72_roles_match"] = (
            [key for key, _ in looks[:2]] == ["char_1_00", "char_2_00"]
            and "图1：固定小兔子" in prompt and "图2：固定大兔子" in prompt
            and 72 in rows[765]["inputs"])
        if facts["request_72_roles_match"]:
            next(row for row in findings if row["finding"] == 332)["triage"] = (
                "Prompt roles agree with attachment metadata. Review pixels before attributing a swap.")
    if case["id"] == "story08-costume":
        a, b = (dict(ordered_looks(rows[i])) for i in (150, 156))
        facts["same_costume_reference_13_14"] = bool(a.get("char_1_00")) and (
            a["char_1_00"] == b.get("char_1_00"))
        if facts["same_costume_reference_13_14"]:
            next(row for row in findings if row["finding"] == 301)["triage"] = (
                "Same selected look file. Check rendered continuity before changing the asset.")
    # A historical model verdict is never a licence to repair or a label for Dreaming.
    return dict(observations=findings, request_facts=facts), rows
