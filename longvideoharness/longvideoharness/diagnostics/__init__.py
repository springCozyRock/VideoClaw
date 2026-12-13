"""Five-stage VideoClaw detection, diagnosis, repair, verification and learning."""
from pathlib import Path
from string import Template


def read_prompt(stage, name, **values):
    text = (Path(__file__).with_name(stage) / "prompts" / (name + ".txt")).read_text()
    return Template(text).substitute(values) if values else text


# Preserve imports used by earlier notebooks and immutable experiment scripts.
import importlib
import sys

_LEGACY_MODULES = {
    "scanner": "longvideoharness.diagnostics.detection.scanner",
    "alignment": "longvideoharness.diagnostics.detection.alignment",
    "native": "longvideoharness.diagnostics.detection.native",
    "media": "longvideoharness.diagnostics.detection.media",
    "manifest": "longvideoharness.diagnostics.detection.manifest",
    "references": "longvideoharness.diagnostics.detection.references",
    "storyboard_inputs": "longvideoharness.diagnostics.detection.storyboard_inputs",
    "problems": "longvideoharness.diagnostics.detection.problems",
    "protocol": "longvideoharness.diagnostics.detection.protocol",
    "tags": "longvideoharness.diagnostics.detection.protocol",
    "negative_audit": "longvideoharness.diagnostics.detection.negative_audit",
    "provider": "longvideoharness.diagnostics.diagnosis.provider",
    "context_inputs": "longvideoharness.diagnostics.diagnosis.provider",
    "issue_history": "longvideoharness.diagnostics.verification.history",
    "issue_review": "longvideoharness.diagnostics.verification.output_review",
    "batch_report": "longvideoharness.diagnostics.verification.report",
    "issues": "longvideoharness.diagnostics.diagnosis.issues",
    "adjudication": "longvideoharness.diagnostics.diagnosis.review",
    "repair_plan": "longvideoharness.diagnostics.repair.plan",
    "investigation": "longvideoharness.diagnostics.diagnosis.investigation",
}

_MERGED_MODULES = {'detection.tags': 'detection.protocol', 'diagnosis.context_inputs': 'diagnosis.provider', 'diagnosis.intent': 'repair.plan', 'detection.media_text': 'detection.storyboard_text'}
for _old, _new in _MERGED_MODULES.items():
    _module = importlib.import_module("." + _new, __name__)
    sys.modules[__name__ + "." + _old] = _module
    _stage, _leaf = _old.split(".")
    setattr(importlib.import_module("." + _stage, __name__), _leaf, _module)

for _name, _path in _LEGACY_MODULES.items():
    _module = importlib.import_module(_path)
    sys.modules[__name__ + "." + _name] = _module
    globals()[_name] = _module


# Resolve the historical batch API only when it is used, so the pipeline can
# also run directly with python -m without importing itself during startup.
from types import ModuleType


def _batch_attribute(name):
    module = importlib.import_module(__name__ + ".pipeline")
    return getattr(module, "batch_main" if name == "main" else name)


batch = ModuleType(__name__ + ".batch")
batch.__getattr__ = _batch_attribute
sys.modules[batch.__name__] = batch
