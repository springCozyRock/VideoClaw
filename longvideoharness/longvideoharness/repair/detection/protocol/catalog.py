"""Each production check has one target, one context and one resource."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Target artefact -> prompt id -> (resource stem, input context)
ARTEFACTS = {
    "script": {
        "T1": ("intrinsic_coherence", "script only"),
        "T2": ("source_fidelity", "script + independent episode source"),
    },
    "storyboard": {
        "S1": ("script_fidelity", "storyboard + script"),
        "S2": ("state_consistency", "storyboard + same-scene shots + asset bindings"),
    },
    "intermediate_artefacts": {
        "A1": ("asset_fidelity", "selected design + specification + source images"),
        "A2": ("material_binding", "bound attachment + source versions + assigned role"),
        "A3": ("request_alignment", "request + ordered attachments + storyboard + source"),
    },
    "keyframe": {
        "I1": ("intrinsic_quality", "image only"),
        "I2": ("prompt_fidelity", "image + generation prompt"),
        "I3": ("reference_consistency", "image + reference images"),
    },
    "multiple_keyframes": {
        "MI1": ("cross_keyframe", "ordered keyframes + storyboards"),
    },
    "shot_video": {
        "V1": ("intrinsic_quality", "video only"),
        "V2": ("input_fidelity", "video + submitted prompt + attachments"),
        "V3": ("dialogue_performance", "video + audio when available + source + storyboard"),
    },
    "episode_video": {
        "MV1": ("cross_shot_consistency", "shot pair + visual context"),
        "MV2": ("cross_shot_continuity", "cut window + dialogue + board context"),
    },
}
TARGETS = {code: target for target, checks in ARTEFACTS.items() for code in checks}
ALIASES = {"SBound": "S2", "REF_ASSET": "A1", "REF_USE": "A2", "REF": "A3"}
EVENT_GROUP = {new: old for old, new in ALIASES.items()}


def canonical(group):
    code = ALIASES.get(group, group)
    if code not in TARGETS:
        raise ValueError(f"Unknown detection group {group!r}")
    return code


def prompt_path(group):
    code = canonical(group)
    target = TARGETS[code]
    return ROOT / target / f"{code}_{ARTEFACTS[target][code][0]}.txt"


def describe(group):
    code = canonical(group)
    target = TARGETS[code]
    return dict(prompt_id=code, artefact=target, input_context=ARTEFACTS[target][code][1])
