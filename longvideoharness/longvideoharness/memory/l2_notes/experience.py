"""Select interventions from versioned trials after current-case attribution."""
from longvideoharness.prompts import read_prompt
from .notes import advice
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import sqlite3

from longvideoharness.repair.attribution.review import ask
from longvideoharness.repair.attribution.provider import ContextOverflow, measured_judge
from longvideoharness.memory.l4_transcripts.store import encode

PROTOCOL = "repair-experience-v1"
log = logging.getLogger(__name__)


def policy():
    return "off" if os.environ.get("VIDEOCLAW_REPAIR_EXPERIENCE", "on").lower() == "off" else PROTOCOL


def signature(segment, native, target, diagnosis, rows):
    evidence = diagnosis.get("earliest") or {}
    stage = next((r["role"] for r in rows if r["id"] == evidence.get("id")), None)
    mode = segment.get("generation_mode") or native.get("mode")
    model = native.get("params", {}).get("model")
    if not stage or not mode or not model:
        return None
    return dict(stage=stage, mode=mode, model=model, dimension=target.get("dimension") or "render_requirement")


def trial(signature, diagnosis, strategy, ranking, criterion, candidate_index):
    """Describe the particular candidate, including corrected targets that lost another requirement."""
    if not signature or ranking.get("comparison_status") != "verified":
        return None
    if not (diagnosis.get("hypothesis") and isinstance(diagnosis.get("earliest"), dict)
            and strategy.get("change") and strategy.get("fixed")):
        return None
    order = ranking.get("presentation_order", [])
    if (len(order) not in (2, 3) or set(order) != set(range(len(order)))
            or not 0 < candidate_index < len(order)):
        return None
    original, candidate = ("ABC"[order.index(i)] for i in (0, candidate_index))
    versions = ranking.get("versions", {})
    before = versions.get(original, {}).get(criterion, {}).get("verdict")
    check = versions.get(candidate, {}).get(criterion, {})
    comparison = ranking.get("comparisons", {}).get(f"{original}>{candidate}", {})
    regression = comparison.get("regression")
    if before != "conflict" or check.get("verdict") not in ("match", "conflict") or regression not in ("major", "none"):
        return None
    if not set(versions[original]).issubset(versions[candidate]):
        return None
    others = versions[candidate].values()
    if any(item.get("verdict") not in ("match", "conflict") for item in others):
        return None
    supported = all(item["verdict"] == "match" for item in others) and regression == "none"
    return dict(signature=signature, outcome="supported" if supported else "counterexample",
                hypothesis=diagnosis["hypothesis"][:380], condition=str(diagnosis["earliest"].get("observation") or diagnosis["hypothesis"])[:380],
                method=strategy["change"][:500], preserve=strategy["fixed"][:350],
                target_verdict=check["verdict"], regression=regression, observation=check.get("reason","")[:300],
                consequence=comparison.get("reason","")[:350], scope="single candidate comparison")


def lookup(store, sig):
    root = os.getenv("LONGVIDEOHARNESS_ROOT")
    if not root or Path(root).resolve() != store.path.resolve().parent.parent:
        return []
    grouped = {"supported": [], "counterexample": []}
    for path in Path(root).glob("*/events.sqlite"):
        if path.is_symlink() or path.parent.is_symlink():
            continue
        try:
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
                for outcome in grouped:
                    records = db.execute("""
                      SELECT time,seq,json_extract(data,'$.experience'),kind FROM events e
                      WHERE ((kind='repair_note' AND seq=(
                        SELECT max(v.seq) FROM events v WHERE v.kind='repair_note' AND v.key=e.key))
                        OR (kind='best3_video_rank' AND json_type(data,'$.candidate') IS NULL))
                        AND json_extract(data,'$.experience.signature.stage')=?
                        AND json_extract(data,'$.experience.signature.model')=?
                        AND json_extract(data,'$.experience.signature.mode')=?
                        AND json_extract(data,'$.experience.signature.dimension')=?
                        AND json_extract(data,'$.experience.outcome')=?
                      ORDER BY seq DESC LIMIT 2""",
                      (sig['stage'], sig['model'], sig['mode'], sig['dimension'], outcome))
                    for time, seq, data, kind in records:
                        source = "note" if kind == "repair_note" else "rank"
                        grouped[outcome].append((time, dict(json.loads(data), id=f"{path.parent.name}/{source}/{seq}")))
        except (sqlite3.Error, OSError, ValueError) as exc:
            log.warning("Repair experience unavailable for %s: %s", path.parent.name, type(exc).__name__)
    hits = []
    for records in grouped.values():
        records.sort(key=lambda r:(r[0],r[1]['id']), reverse=True)
        hits.extend(record for _,record in records[:2])
    return hits


def consult(store, review, seg, native, target, diagnosis, rows, options, valid, judge):
    sig = signature(seg, native, target, diagnosis, rows)
    audit = dict(protocol=policy(), signature=sig, retrieved=[], used=[], decision="keep",
                 initial_edits=diagnosis["edits"], initial_test=diagnosis["test"])
    history = lookup(store, sig) if sig and policy() != "off" else []
    # The archived paired trial supplies a cold start for exactly this mechanism.
    terms = encode([target.get("requirement"), diagnosis.get("hypothesis"), diagnosis.get("earliest")]).lower()
    if (policy() != "off" and sig and sig["stage"] in ("storyboard","submitted_prompt")
            and sig["mode"] == "multiref2v" and sig["model"] == "wan3.0-video"
            and any(word in terms for word in ("服色","服装","衣","robe","garment","outfit","costume","clothing"))):
        history.extend(json.loads(Path(__file__).with_name("repair_experience_seed.json").read_text()))
    audit["retrieved"] = [item["id"] for item in history]
    if not history:
        return dict(diagnosis, experience=audit)
    evidence = {f["id"] for f in diagnosis["facts"]}
    def accept(answer):
        action=answer.get("decision")
        used=answer.get("used")
        cites=answer.get("current_facts")
        if not (action in ("keep","revise","collect_evidence") and isinstance(used,list)
                and all(isinstance(i,str) and i in audit["retrieved"] for i in used)
                and isinstance(cites,list) and all(isinstance(i,str) and i in evidence for i in cites)
                and isinstance(answer.get("reason"),str) and answer["reason"].strip()):
            return False
        if action == "keep":
            return True
        if not used or not cites:
            return False
        if action == "collect_evidence":
            return True
        revised=dict(diagnosis, edits=answer.get("edits"), test=answer.get("test"),
                     abandon_if=answer.get("abandon_if"))
        return valid(revised)
    prompt=(read_prompt("learning", "experience_consult_prompt"))
    payload=dict(target=target, diagnosis=diagnosis, targets=options, historical_trials=history, scoped_advice=advice(history))
    try:
        response=ask(measured_judge(store,review,"experience_selection",judge),prompt+encode(payload),rows,accept)
    except (ContextOverflow, RuntimeError, OSError, ValueError) as exc:
        response=None
        audit["error"]=type(exc).__name__
    if not response:
        return dict(diagnosis,experience=dict(audit,reason="Unavailable or invalid advice; retained independently grounded plan"))
    audit.update({k:response[k] for k in ("decision","used","current_facts","reason")})
    updated=dict(diagnosis,experience=audit)
    if response["decision"] == "revise":
        updated.update({k:response[k] for k in ("edits","test","abandon_if")})
    return updated
