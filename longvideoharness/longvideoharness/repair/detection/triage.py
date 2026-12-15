"""Prioritize follow-up, never rewrite the detection vocabulary or a recorded finding."""
from .protocol import AUXILIARY_NAMES, TAGS, allowed_tags, finding_in_scope

# Deliberately small, versioned proposals. Everything else is context-dependent.
POLICY = "daydreaming-v1"
PRIORITY = {
    "S-A1": {"key event omitted", "events do not join up"},
    "S-A2": {"wrong speaker", "key line omitted"},
    "S-B1": {"blocking not physically possible"},
    "S-C1": {"self-contradiction", "order reversed within a shot"},
    "I-B1": {"subject missing", "wrong subject count"},
    "I-B2": {"wrong interaction target", "wrong action"},
    "I-C1": {"identity drift", "face breakdown", "features do not match"},
    "I-C2": {"wrong garment style"},
    "I-C3": {"prop missing", "prop drawn as something else"},
    "I-D1": {"identity drift", "face breakdown"},
    "I-E1": {"limb missing", "limbs twisted or fused", "impossible pose"},
    "MI-D1": {"face swap across shots", "identity drift"},
    "V-B1": {"subject missing", "wrong subject count"},
    "V-B3": {"deviates from the given keyframe"},
    "V-C1": {"face breakdown or swap"},
    "V-C2": {"prop state jumps"},
    "V-C4": {"action contradicts itself"},
    "V-D1": {"teleporting"},
    "V-D3": {"clipping", "appears or vanishes from nowhere", "weightless floating"},
    "V-D4": {"action not performed", "action wrong or incomplete", "events out of order",
             "effect precedes cause", "cause and effect do not match"},
    "V-E1": {"wrong speaker"},
    "MV-C1": {"identity drift", "face breakdown or swap", "face differs across shots",
              "garment colour change", "garment style change"},
    "MV-C2": {"prop state jumps", "background layout change"},
    "MV-C4": {"action contradicts itself", "action discontinuity at the join"},
    "MV-D4": {"effect precedes cause across shots", "action never completed across shots",
              "events out of order across shots", "cause and effect do not match across shots"},
}
AUDIT = {
    "S-A1": {"minor beat omitted"},
    "S-B1": {"verbose padding"},
    "S-C1": {"redundant narration"},
    "I-A1": {"visible noise"},
    "I-D5": {"colour grade differs within a scene"},
    "MI-D5": {"inconsistent texture", "colour grade differs within a scene"},
    "V-A1": {"noise and artefacts", "waxy, plastic skin"},
    "V-C2": {"colour grade change"},
    "MV-C2": {"colour grade change"},
}
for code in PRIORITY.keys() | AUDIT.keys():
    high = PRIORITY.get(code, set())
    low = AUDIT.get(code, set())
    if high & low or (high | low) - set(TAGS[code]):
        raise ValueError(f"Check Daydreaming routes for {code}")


def lane(code, tag):
    """Static route for a dimension/tag pair. Auxiliary checks stay separate."""
    if tag not in allowed_tags(code):
        return "unsupported"
    if code in AUXILIARY_NAMES or tag in PRIORITY.get(code, ()):
        return "priority"
    return "audit" if tag in AUDIT.get(code, ()) else "conditional"


def triage(code, finding, *, required=False):
    """Route the whole observation, including mixed and legacy single tags."""
    if not isinstance(code, str) or not finding_in_scope(code, finding):
        return "unsupported"
    if required or finding.get("severity") in ("major", "critical"):
        return "priority"
    tags = finding.get("attribution_tags", [finding.get("tag")])
    routes = {lane(code, tag) for tag in tags}
    return next(r for r in ("priority", "conditional", "audit") if r in routes)
