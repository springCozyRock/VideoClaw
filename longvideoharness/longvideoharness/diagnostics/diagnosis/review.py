"""Independently verify a candidate, then ground a strategy in editable production artifacts."""
from longvideoharness.diagnostics import read_prompt
import json
from longvideoharness.diagnostics.detection.scanner import present, unique
from longvideoharness.diagnostics.repair.plan import intent_rows
from longvideoharness.diagnostics.detection.protocol import REFERENCE_SCOPE

RECHECK = read_prompt("diagnosis", "review_recheck")
RECHECK += "\n" + REFERENCE_SCOPE


def ask(judge,prompt,rows,validate,*,attempts=2):
    source_ids={row["text"]:row["id"] for row in rows if row["role"] in ("source","script_span")
                and isinstance(row.get("text"),str) and row["text"]}
    view=[]
    for row in rows:
        if row["role"]=="storyboard" and isinstance(row.get("text"),list):
            shots=[]
            for shot in row["text"]:
                if isinstance(shot,dict) and isinstance(shot.get("source_text"),str) and shot["source_text"] in source_ids:
                    shot=dict(shot)
                    shot["source_evidence_id"]=source_ids[shot.pop("source_text")]
                shots.append(shot)
            row=dict(row,text=shots)
        view.append(row)
    meta,paths=present(view)
    failure=""
    for _ in range(attempts):
        try:
            answer=judge(prompt+"\n证据："+meta+failure,paths)
            if isinstance(answer,dict) and validate(answer):
                return answer
        except (ValueError,KeyError,TypeError) as exc:
            failure="\n修正上次输出："+str(exc)
            continue
        failure="\nOnly use these evidence IDs: "+json.dumps([r["id"] for r in rows])+"; include every required key and select the requested enum values."
    return None


def valid_facts(values,ids):
    return isinstance(values,list) and all(isinstance(f,dict) and f.get("id") in ids and
        isinstance(f.get("fact"),str) and f["fact"].strip() for f in values)


RELATION = read_prompt("diagnosis", "review_relation")
RELATION += "\n" + REFERENCE_SCOPE
AUTHORITY = read_prompt("diagnosis", "review_authority")
AUTHORITY_CHALLENGE = read_prompt("diagnosis", "review_authority_challenge")

REFERENCE_DIMENSIONS = {"reference_alignment", "used_asset_alignment", "selected_asset_alignment", "storyboard_constraint_conflict"}
REFERENCE_ATTRIBUTES = {
    "character_identity": {"identity", "appearance", "anatomy", "style", "text"},
    "environment": {"environment", "lighting", "layout", "material", "prop", "style", "text"},
    "prop": {"appearance", "material", "shape", "scale", "style", "text"},
    "action_pose": {"pose", "motion", "anatomy", "appearance", "style", "text"},
}
REFERENCE_ATTRIBUTE_NAMES = set().union(*REFERENCE_ATTRIBUTES.values()) | {
    "expression", "character_presence", "composition", "other"}


def review_polarity(review, required=False):
    """Keep existence and requirement compliance independent of viewing impact."""
    observed = review.get("observation_status")
    requirement = review.get("requirement_status")
    if observed is None and requirement is None and not required:
        return review.get("verdict")  # Historical callers without a diagnostic dimension.
    if observed not in {"observed", "disproved", "unclear"} or requirement not in {
            "violated", "satisfied", "unspecified"}:
        raise ValueError("Specify observation_status and requirement_status independently of impact")
    if observed == "disproved":
        if requirement == "violated":
            raise ValueError("A disproved candidate cannot establish its requirement violation")
        return "false_positive"
    if observed == "unclear" or requirement == "unspecified":
        return "insufficient"
    return "confirmed" if requirement == "violated" else "false_positive"


def reference_scope_status(view, lookup):
    """A shot's requirements cannot silently expand an input reference's purpose."""
    attribute = view.get("checked_attribute")
    cited = view.get("scope_evidence_ids")
    if attribute not in REFERENCE_ATTRIBUTE_NAMES or attribute == "other" or not isinstance(cited, list) or not cited:
        return "unknown"
    if any(not isinstance(key, str) or key not in lookup for key in cited):
        return "unknown"
    scopes = [lookup[key].get("reference_scope", {}) for key in cited]
    if any(not isinstance(scope, dict) or scope.get("kind", "unknown") == "unknown" for scope in scopes):
        return "unknown"
    for key, scope in zip(cited, scopes):
        kind = scope.get("kind")
        if kind == "shot_composition" or attribute in REFERENCE_ATTRIBUTES.get(kind, set()):
            continue
        quote = view.get("scope_requirement_quote")
        brief = lookup[key].get("brief")
        purpose = scope.get("purpose")
        if isinstance(brief, dict):
            brief = brief.get("purpose")
        if not (isinstance(quote, str) and quote.strip() and any(
                isinstance(text, str) and quote in text for text in (purpose, brief))):
            return "outside_purpose"
    return "within_purpose"


def challenge_authorization(judge, attribute, original):
    """A source-only second read must substantiate a proposed cancellation."""
    texts = [dict(id=row["id"], role=row["role"], text=row["text"])
             for row in original if isinstance(row.get("text"), str)]
    lookup = {row["id"]: row["text"] for row in texts}

    def valid(answer):
        if (answer.get("decision") not in {"explicit_transition", "target_requirement", "unclear"}
                or answer.get("property") != attribute or not answer.get("reason")
                or not isinstance(answer.get("source_quotes"), list)):
            return False
        quotes = answer["source_quotes"]
        if not all(isinstance(quote, dict) and quote.get("id") in lookup
                   and isinstance(quote.get("quote"), str) and quote["quote"].strip()
                   and quote["quote"] in lookup[quote["id"]]
                   and quote.get("role") in {"change_event", "state_description"} for quote in quotes):
            return False
        return answer["decision"] != "explicit_transition" or any(
            quote["role"] == "change_event" for quote in quotes)

    result = ask(judge, AUTHORITY_CHALLENGE + "\nSpecified property: " + attribute,
                 texts, valid, attempts=1) if texts else None
    return result or dict(decision="unclear", property=attribute, source_quotes=[],
                          reason="独立原文复核未取得可核验的同属性转变证据")


def check_relation(judge,question,rows,comparison):
    lookup={r["id"]:r for r in rows}
    strict = bool(question.get("dimension"))
    asset_check = question.get("dimension") in REFERENCE_DIMENSIONS
    def valid(d):
        sides=d.get("sides")
        if not (d.get("relation") in ("different","same","incomparable","unclear") and d.get("reason")
                and d.get("impact") in ("high","medium","low") and valid_facts(sides,lookup)): return False
        if d["relation"]=="unclear": return True
        if strict and not (isinstance(d.get("attribute"), str) and d["attribute"].strip()):
            raise ValueError("Name the exact property whose change is being assessed")
        if asset_check and (d.get("checked_attribute") not in REFERENCE_ATTRIBUTE_NAMES
                or not isinstance(d.get("scope_evidence_ids"), list)
                or not d["scope_evidence_ids"]
                or any(key not in lookup for key in d["scope_evidence_ids"])):
            raise ValueError("Identify the asset and the property checked against its purpose")
        if asset_check and any(not lookup[key].get("image") for key in d["scope_evidence_ids"]):
            allowed = [key for key, row in lookup.items() if row.get("image")]
            raise ValueError("scope_evidence_ids accepts only image-asset IDs: " + json.dumps(allowed)
                             + ". Put text-only storyboard/source/request/brief citations in sides instead.")
        evidence=[lookup[v["id"]] for v in sides]
        media=[r for r in evidence if "image" in r or "window" in r]
        if comparison:
            return len({r.get("side",r.get("segment",r["id"])) for r in media})>=2
        return bool(media and len({r["id"] for r in evidence})>=2)
    q=json.dumps(question,ensure_ascii=False)
    view=ask(judge,RELATION+"\n"+q,rows,valid)
    if not view or view["relation"]=="unclear":
        why=view["reason"] if view else "双方事实无法定位到有效证据编号"
        return dict(verdict="insufficient",facts=(view or {}).get("sides",[]),reason=why,missing=why,
                    impact=(view or {}).get("impact","unknown"),impact_reason=why)
    scope = reference_scope_status(view, lookup) if asset_check else None
    if scope in ("unknown", "outside_purpose"):
        outside = scope == "outside_purpose"
        reason = ("该候选用最终镜头的要求检查了参考图职责之外的属性，缺少该资产明确承担此要求的用途证据。"
                  if outside else "该资产的用途或所检查属性无法核实，需补充明确的参考用途记录。")
        observation = "observed" if view["relation"] == "different" else "disproved"
        if not outside and observation == "disproved":
            observation = "unclear"
        return dict(verdict="false_positive" if outside else "insufficient", facts=view["sides"],
                    reason=reason, missing="" if outside else reason, scope_relation=scope,
                    observation_status=observation,
                    requirement_status="satisfied" if outside else "unspecified",
                    impact=view["impact"], impact_reason=view["reason"], comparison=view)
    different=view["relation"]=="different"
    v=dict(verdict="confirmed" if different else "false_positive",facts=view["sides"],reason=view["reason"],
           missing="",impact=view["impact"],impact_reason=view["reason"],
           observation_status="observed" if different else "disproved",
           requirement_status="violated" if different else "satisfied")
    if scope:
        v["scope_relation"] = scope
    if different and comparison:
        original=[r for r in rows if r["role"] in ("source","script_span")]
        ids={r["id"]:r for r in original}
        def grounded(a):
            if a.get("authorization") in ("unspecified", "target_requirement"):
                return bool(a.get("reason"))
            r=ids.get(a.get("id"))
            if not (a.get("authorization")=="explicit" and r and isinstance(a.get("quote"),str)
                    and a["quote"].strip() and a["quote"] in r.get("text","") and a.get("reason")):
                return False
            if not strict:
                return True
            transition = a.get("transition")
            side_ids = {side["id"] for side in view["sides"]}
            if not isinstance(transition, dict):
                raise ValueError("An explicit transition needs its property, two states and the source event")
            if not (transition.get("property") == view["attribute"]
                    and transition.get("before_id") in side_ids and transition.get("after_id") in side_ids
                    and transition["before_id"] != transition["after_id"]
                    and all(isinstance(transition.get(key), str) and transition[key].strip()
                            for key in ("before_state", "after_state", "event_quote"))
                    and transition["before_state"] != transition["after_state"]
                    and transition["event_quote"] in a["quote"]):
                raise ValueError("The source event must explain the same property and both compared states")
            return True
        context = dict(question=question, attribute=view.get("attribute"), sides=view["sides"])
        a=ask(judge,AUTHORITY+"\n"+json.dumps(context,ensure_ascii=False),original,grounded) if original else None
        v["authorization"]=a
        if a and a["authorization"]=="explicit":
            audit = challenge_authorization(judge, view["attribute"], original) if strict else None
            if audit:
                v["authorization_challenge"] = audit
            if not audit or audit["decision"] == "explicit_transition":
                v.update(verdict="false_positive",reason=a["reason"],requirement_status="satisfied")
                v["facts"].append(dict(id=a["id"],fact=a["quote"]))
            else:
                v["authorization_proposal"] = a
                target_only = audit["decision"] == "target_requirement"
                v["authorization"] = dict(authorization="target_requirement" if target_only else "unspecified",
                                          reason=audit["reason"], source_quotes=audit["source_quotes"])
                if not target_only:
                    v.update(verdict="insufficient", requirement_status="unspecified",
                             missing=audit["reason"], reason="差异可见，剧情转变依据未通过独立原文复核")
        elif not a:
            v.update(verdict="insufficient", requirement_status="unspecified",
                     missing="缺少可核验的叙事意图证据",reason="差异可见，尚不能排除叙事允许的变化")
    return v


def recheck(judge,question,rows,comparison=False):
    if comparison or question.get("dimension") in REFERENCE_DIMENSIONS:
        return check_relation(judge,question,rows,comparison)
    ids={r["id"]:r for r in rows}
    strict = bool(question.get("dimension"))
    def valid(d):
        if d.get("impact") not in ("low","medium","high") or not d.get("impact_reason") or not d.get("reason"):
            return False
        if not valid_facts(d.get("facts"),ids): return False
        verdict = review_polarity(d, required=strict)
        if verdict=="insufficient": return bool(d.get("missing"))
        if verdict not in ("confirmed","false_positive") or not d["facts"]: return False
        cited=[ids[f["id"]] for f in d["facts"]]
        media=[r for r in rows if "window" in r or "image" in r or r["role"]=="audio_stream_probe"]
        cited_media=[r for r in cited if r in media]
        if media and not cited_media: return False
        if comparison and len({r["id"] for r in cited_media})<2: return False
        return True
    result = ask(judge,RECHECK+"\n核查问题："+json.dumps(question,ensure_ascii=False),rows,valid)
    if result is None:
        return dict(verdict="insufficient", observation_status="unclear", requirement_status="unspecified",
                    impact="unknown",impact_reason="未取得可核验的影响判读",facts=[],
                    missing="复核没有返回可核验的证据",reason="复核输出校验失败")
    verdict = review_polarity(result, required=strict)
    if result.get("verdict") != verdict:
        result = dict(result, reported_verdict=result.get("verdict"))
    return dict(result, verdict=verdict)


INTENT = read_prompt("diagnosis", "review_intent")
INTENT += "\n" + REFERENCE_SCOPE


def resolve_intent(judge,observation,rows):
    allowed=intent_rows(rows)
    if not allowed: return None
    ids={r["id"]:r for r in allowed}
    def valid(d):
        return (d.get("state") in ("grounded","ambiguous") and bool(d.get("reason")) and bool(d.get("requirement"))
                and isinstance(d.get("quotes"),list) and (d["state"]=="ambiguous" or bool(d["quotes"]))
                and all(isinstance(v,dict) and v.get("id") in ids and isinstance(v.get("quote"),str)
                    and v["quote"].strip() and v["quote"] in ids[v["id"]]["text"] for v in d["quotes"]))
    return ask(judge,INTENT+"\nSubject: "+str(observation.get("subject")),allowed,valid) or dict(
        state="ambiguous", requirement="制作要求尚未核实", quotes=[], reason="意图复核未返回可核验的原文或绑定引文")




def targets(rows):
    from longvideoharness.diagnostics.repair.planner import targets as editable_targets
    return editable_targets(rows)


def decide(*args, **kwargs):
    from longvideoharness.diagnostics.repair.planner import decide as plan
    return plan(*args, **kwargs)


def __getattr__(name):
    if name == "ATTRIBUTE":
        from longvideoharness.diagnostics.repair.planner import ATTRIBUTE
        return ATTRIBUTE
    raise AttributeError(name)
