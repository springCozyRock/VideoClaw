"""Prompt resources live with the code that owns them."""
from pathlib import Path
from string import Template

_ROOT = Path(__file__).parent
_OWNERS = {
    "detection": "repair/detection",
    "diagnosis": "repair/attribution",
    "repair": "repair/planning",
    "verification": "repair/verification",
    "reference_checks": "memory/l1_context/reference_checks",
    "learning": "memory/l2_notes",
}


def read_prompt(stage, name, **values):
    if stage == "repair" and name.startswith("cues_"):
        stage = "reference_checks"
    folder = "protocol" if stage == "detection" else "prompts"
    path = _ROOT / _OWNERS[stage] / folder / (name + ".txt")
    if stage == "detection" and name[:1].isupper():
        from .repair.detection.protocol.catalog import prompt_path
        path = prompt_path(name.split("_", 1)[0])
    text = path.read_text(encoding="utf-8")
    return Template(text).substitute(values) if values else text
