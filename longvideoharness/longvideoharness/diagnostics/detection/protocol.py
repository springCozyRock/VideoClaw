"""One shared protocol. Case labels, expected answers and review history never enter the cards."""
import json
from longvideoharness.diagnostics import read_prompt
from pathlib import Path

TAXONOMY = json.loads((Path(__file__).parent / "taxonomy.yaml").read_text())
TAGS = {code: entry["tags"] for code, entry in TAXONOMY.items()}
DIMENSION_NAMES = {code: entry["name"] for code, entry in TAXONOMY.items()}

MODEL = "qwen3.8-omni-flash"
DETECTION = Path(__file__).parent
GROUPS = {}
CARDS = {}
TEMPLATES = {}
codes_by_name = {title: code for code, title in DIMENSION_NAMES.items()}
for path in sorted((DETECTION / "prompts").glob("*.txt")):
    if path.stem.split("_", 1)[0] not in {"S1","I1","I2","I3","MI1","V1","V2","V3","MV1","MV2"}:
        continue
    group = path.stem.split("_", 1)[0]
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
REFERENCE = {"reference_alignment": "Compare the source, storyboard, submitted request and bound attachments. Cite both sides of a conflict within the reference's assigned role."}
EXCLUDED_AUDIO_DIMENSIONS = frozenset({"V-E2", "V-E3", "MV-E3"})
DISABLED = {}  # Kept for the scan report format.
AUXILIARY = {
    "REF": REFERENCE,
    "SBound": {"storyboard_constraint_conflict": "Check the target storyboard against bound designs, same-scene source text and neighbouring boards. For an incompatible character, place or prop attribute, cite the target unit and the constraint it conflicts with. Identify the earliest conflicting unit. A later detail can clarify an earlier omission. Report the conflict even when the evidence cannot establish which side should change."},
    "REF_ASSET": {"selected_asset_alignment": "Compare the selected character, setting or prop image with the observable requirements in its brief. Use its recorded source image when available. Judge only the attributes assigned to this asset."},
    "REF_USE": {"used_asset_alignment": "Compare the actual bound image with its recorded source and its role in this request. Check whether a required attribute changed in use. Account for constraints supplied by the other attachments and cite the inputs that establish the discrepancy."},
}
AUXILIARY_NAMES = {
    "reference_alignment": "Reference Alignment",
    "storyboard_constraint_conflict": "Storyboard Constraint Conflict",
    "selected_asset_alignment": "Selected Asset Alignment",
    "used_asset_alignment": "Bound Asset Alignment",
}


def dimension_name(code):
    return DIMENSION_NAMES[code] if code in DIMENSION_NAMES else AUXILIARY_NAMES[code]


assert CARDS.keys() == TAGS.keys()
assert set(AUXILIARY_NAMES) == {code for checks in AUXILIARY.values() for code in checks}
assert len(CARDS) == 51 and CARDS.keys().isdisjoint(EXCLUDED_AUDIO_DIMENSIONS)


def allowed_tags(dimension):
    if dimension in TAGS:
        return TAGS[dimension]
    if any(dimension in checks for checks in AUXILIARY.values()):
        return ["binding conflict"]
    return []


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
    return (isinstance(tags, list) and bool(tags) and all(tag in allowed for tag in tags)
            and ("tag" not in finding or finding["tag"] in tags))


def require_episode_finding(data):
    if not finding_in_scope(data["dimension"], data.get("finding", {})):
        raise ValueError(f"{data['dimension']} is outside the episode evaluation scope")
    return data
