"""One shared protocol. Case labels, expected answers and review history never enter the cards."""

import json
from longvideoharness.prompts import read_prompt
from pathlib import Path
from .catalog import ALIASES, TARGETS, ROOT, prompt_path

# These use project check_ids. They never add labels to the benchmark taxonomy.
CHECKS = {
    "T1": (
        "script_coherence",
        "Script Coherence",
        ("state conflict", "causal conflict", "stalled progression"),
    ),
    "T2": (
        "script_fidelity",
        "Script Fidelity",
        ("event omitted", "source contradiction", "unsupported addition"),
    ),
    "S2": ("storyboard_constraint_conflict", "Storyboard Constraint Conflict", ("binding conflict",)),
    "A1": ("selected_asset_alignment", "Selected Asset Alignment", ("binding conflict",)),
    "A2": ("used_asset_alignment", "Bound Asset Alignment", ("binding conflict",)),
    "A3": ("reference_alignment", "Reference Alignment", ("binding conflict",)),
}
CHECK_NAMES = {code: title for code, title, _ in CHECKS.values()}
CHECK_TAGS = {code: tags for code, _, tags in CHECKS.values()}
CHECK_CARDS = {
    group: {code: prompt_path(group).read_text(encoding="utf-8").strip()}
    for group, (code, _, _) in CHECKS.items()
}

TAXONOMY = json.loads((Path(__file__).parent / "taxonomy.yaml").read_text())
TAGS = {code: entry["tags"] for code, entry in TAXONOMY.items()}
DIMENSION_NAMES = {code: entry["name"] for code, entry in TAXONOMY.items()}

MODEL = "qwen3.8-omni-flash"
DETECTION = ROOT
GROUPS = {}
CARDS = {}
TEMPLATES = {}
codes_by_name = {title: code for code, title in DIMENSION_NAMES.items()}
for group in TARGETS:
    if group in CHECKS:
        continue
    path = prompt_path(group)
    header, body = path.read_text().strip().split("\n# Evaluation Dimensions & Attribution Tags\n", 1)
    dimensions, footer = body.split("\n# Detection Rules\n", 1)
    TEMPLATES[group] = (header, footer)
    GROUPS[group] = []
    for section in dimensions.strip().removeprefix("## ").split("\n## "):
        title, checklist_and_tags = section.split("\n", 1)
        checklist, tags = checklist_and_tags.split("\nAllowed tags:\n", 1)
        code = codes_by_name[title]
        if tags.strip().splitlines() != ["- " + tag for tag in TAGS[code]]:
            raise ValueError(f"Template tags differ from the taxonomy: {title}")
        if code in CARDS:
            raise ValueError(f"Duplicate detection dimension: {title}")
        GROUPS[group].append(code)
        CARDS[code] = checklist.strip()

REFERENCE_SCOPE = read_prompt("detection", "protocol_reference_scope")

DETECTION_REFERENCE_SCOPE = read_prompt("detection", "protocol_detection_reference_scope")
EXCLUDED_AUDIO_DIMENSIONS = frozenset({"V-E2", "V-E3", "MV-E3"})
DISABLED = {}  # Kept for the scan report format.
# Read-only compatibility names for the original four production checks.
AUXILIARY = {old: CHECK_CARDS[new] for old, new in ALIASES.items()}
REFERENCE = AUXILIARY["REF"]
AUXILIARY_NAMES = {code: CHECK_NAMES[code] for group in AUXILIARY.values() for code in group}


def dimension_name(code):
    return DIMENSION_NAMES[code] if code in DIMENSION_NAMES else CHECK_NAMES[code]


assert CARDS.keys() == TAGS.keys()
assert set(AUXILIARY_NAMES) == {code for checks in AUXILIARY.values() for code in checks}
assert len(CARDS) == 51 and CARDS.keys().isdisjoint(EXCLUDED_AUDIO_DIMENSIONS)


def allowed_tags(dimension):
    if dimension in TAGS:
        return TAGS[dimension]
    return list(CHECK_TAGS.get(dimension, ()))


def within_episode_scope(dimension):
    """Check the current scope when replaying stored scans and findings."""
    return not dimension.startswith("O-") and dimension not in EXCLUDED_AUDIO_DIMENSIONS


def finding_in_scope(dimension, finding):
    if not within_episode_scope(dimension):
        return False
    # Older findings store a single primary tag. Mixed findings carry one
    # shared observation and cannot safely be split during historical replay.
    tags = finding.get("attribution_tags", [finding.get("tag")])
    allowed = allowed_tags(dimension)
    return (
        isinstance(tags, list)
        and bool(tags)
        and all(tag in allowed for tag in tags)
        and ("tag" not in finding or finding["tag"] in tags)
    )


def require_episode_finding(data):
    if not finding_in_scope(data["dimension"], data.get("finding", {})):
        raise ValueError(f"{data['dimension']} is outside the episode evaluation scope")
    return data
