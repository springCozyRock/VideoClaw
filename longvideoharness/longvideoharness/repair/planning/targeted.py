"""Project a grounded diagnosis onto supported tools and bind each edit to its original version."""
from longvideoharness.prompts import read_prompt
from ..attribution.provider import ContextOverflow, measured_judge
from ..detection.native import digest
from ..detection.protocol import MODEL
from .plan import normalized_edits, strategy_from
from .planner import targets


def plan(store, finding, diagnosis, allowance, image_model, judge, *, signature=None):
    report = diagnosis["data"]
    if report["status"] != "proposed":
        raise ValueError("A grounded root-cause hypothesis is required")
    rows = report["items"]
    index = report["evidence_index"]
    facts = {f["label"]: f["fact"] for f in report["facts"]}
    origin_id = index[report["origin"]]["id"]
    options = {}
    fields = []
    for target in targets(rows).values():
        field = target["field"]
        labels = [name for name in facts if index[name]["id"] == target["id"] and
                  (not field.startswith("shots[") or field == f'shots[unit_id={index[name]["unit"]}].content')]
        if not labels or not (field == "prompt" or field.endswith("].content") or
                               (image_model and field.startswith("reference_image_paths["))):
            continue
        label = f"Field {len(fields)+1}"
        options[label] = target
        row = next(r for r in rows if r["id"] == target["id"])
        value = row.get("text")
        if field.endswith("].content"):
            value = next(s["content"] for s in value if s.get("unit_id") == index[labels[0]]["unit"])
        fields.append(f"{label} ({labels[0]}) — " + ("replace one exact substring\n" + value
                      if isinstance(value, str) else "edit this bound image while preserving unrelated features"))
    prompt = read_prompt("repair", "targeted_repair") + (
        f"\n# Diagnosis\nExpected: {finding['data']['finding'].get('expected','')}\n"
        f"Observed: {finding['data']['finding']['observation']}\nOrigin: {report['origin']}\n"
        f"Hypothesis: {report['hypothesis']}\nAlternative: {report['alternative']}\n" +
        "\n".join(f"{name}: {fact}" for name,fact in facts.items()) +
        f"\n# Constraints and tools\nAt most {allowance} affected segments. One render per edited segment.\n" +
        "\n".join(fields))
    from longvideoharness.memory.l2_notes import experience
    from longvideoharness.memory.l2_notes.notes import advice
    from longvideoharness.memory.l4_transcripts.store import encode
    if signature and experience.policy() != "off":
        history = experience.lookup(store, signature)
        if history:
            prompt += "\n# Past interventions (hints only; cite only current evidence)\n" + encode(advice(history))
    key = digest([MODEL, diagnosis["seq"], prompt, image_model])
    old = store.latest("diagnostic_hypothesis", key)
    if old:
        return store.get(old)
    strategy = dict(action="collect_evidence", reason="No supported editable field is grounded in the diagnosis.")
    call = measured_judge(store, diagnosis["seq"], "targeted_repair", judge)
    origin_supported = any(t["id"] == origin_id for t in options.values())
    if not origin_supported:
        strategy["reason"] = "No available tool directly edits the diagnosed source version."
    for _ in range(2 if origin_supported else 0):
        try:
            answer = call(prompt, [])
            if answer["status"] == "blocked" and answer.get("reason") and not answer.get("edits"):
                strategy["reason"] = answer["reason"]
                break
            if answer["status"] != "proposed" or not all(isinstance(answer["test"][k], str) and
                    answer["test"][k].strip() for k in ("fixed","prediction","falsifier")):
                raise ValueError("Give all observable acceptance criteria.")
            for edit in answer["edits"]:
                if not edit["evidence"] or any(name not in facts for name in edit["evidence"]):
                    raise ValueError("Cite facts from this diagnosis.")
                edit["evidence"] = [index[name]["id"] for name in edit["evidence"]]
                if options[edit["target"]]["id"] not in edit["evidence"]:
                    raise ValueError("Cite the specific field to change.")
            answer["facts"] = [dict(id=index[name]["id"], fact=fact) for name,fact in facts.items()]
            edits = normalized_edits(answer, options, rows)
            if not any(e["target"]["id"] == origin_id for e in edits):
                raise ValueError("One edit must address the source version identified in the diagnosis.")
            candidate = strategy_from(edits, answer["test"])
            if not 1 <= len(candidate["affected_segments"]) <= allowance:
                raise ValueError("Segment allowance exceeded.")
            strategy = candidate
            break
        except ContextOverflow as exc:
            strategy["reason"] = str(exc)
            break
        except (ValueError, KeyError, TypeError) as exc:
            strategy["reason"] = str(exc)
            prompt += "\nCorrect the complete JSON object: " + str(exc)
    result = dict(status=report["status"], review=dict(verdict="confirmed"), strategy=strategy,
                  hypothesis=report["hypothesis"])
    seq = store.record("diagnostic_hypothesis", key, dict(items=rows, result=result),
                       inputs=[finding["seq"], diagnosis["seq"]])
    return store.get(seq)
