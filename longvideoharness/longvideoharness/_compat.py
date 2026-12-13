"""Pre-layout imports. New code imports the owning module directly."""
from importlib import import_module
import sys
from types import ModuleType


def alias(old, new):
    prefix = __package__ + "."
    name = prefix + old
    parent, _, leaf = name.rpartition(".")
    if parent not in sys.modules:
        namespace = ModuleType(parent)
        namespace.__path__ = []
        sys.modules[parent] = namespace
        setattr(sys.modules[__package__], parent.rsplit(".", 1)[1], namespace)
    target = import_module(prefix + new)
    sys.modules[name] = target
    setattr(sys.modules[parent], leaf, target)


def core_imports():
    alias("event_log.harness", "harness")
    alias("event_log.transcript_store", "memory.l4_transcripts.store")
    alias("event_log.event_subscription", "memory.l4_transcripts.subscriptions")
    alias("event_log.evidence_retrieve", "memory.l1_context.evidence")
    alias("event_log.dream_cursor", "dreaming.consolidation")
    alias("spatial_memory.segment_spatial_facts", "memory.l3_representations.spatial")
    alias("scene_reference.adaptive_reference_policy", "memory.l1_context.reference_selection")
    alias("scene_reference.async_cue_queue", "background_jobs")
    alias("cut_review.cut_observation", "repair.verification.cut_observation")
    alias("missing_reference.missing_reference_repair", "repair.planning.missing_reference")
    alias("adaptive", "memory.l1_context.reference_selection")
    alias("cue_ahead", "background_jobs")
    alias("learning", "repair.verification.cut_observation")
    alias("spatial", "memory.l3_representations.spatial")
    alias("subscriptions", "memory.l4_transcripts.subscriptions")
    alias("transcripts", "memory.l4_transcripts.store")
    alias("offline_replay", "replay")


def diagnostic_imports():
    alias("diagnostics.detection", "repair.detection")
    for name in ('alignment', 'manifest', 'media', 'native', 'negative_audit', 'problems', 'protocol', 'references', 'registry', 'scanner', 'storyboard_inputs', 'storyboard_text'):
        alias("diagnostics.detection." + name, "repair.detection." + name)
    alias("diagnostics.diagnosis", "repair.attribution")
    for name in ('audit', 'investigation', 'issues', 'provider', 'repair_context', 'review', 'root_cause'):
        alias("diagnostics.diagnosis." + name, "repair.attribution." + name)
    alias("diagnostics.repair", "repair.planning")
    for name in ('action', 'candidate', 'executor', 'film', 'missing_reference', 'plan', 'planner', 'source_evidence_index', 'targeted', 'trial', 'verified_binding_edits'):
        alias("diagnostics.repair." + name, "repair.planning." + name)
    alias("diagnostics.verification", "repair.verification")
    for name in ('comparison', 'cut_observation', 'history', 'output_review', 'ranking', 'redetect', 'render_review', 'report', 'trials'):
        alias("diagnostics.verification." + name, "repair.verification." + name)
    alias("diagnostics.learning", "memory.l2_notes")
    alias("diagnostics.learning.experience", "memory.l2_notes.experience")
    alias("diagnostics.repair.cues", "memory.l1_context.reference_checks")
    for name in ('reference_image_ticket', 'segment_submission_checks', 'storyboard_text_ticket'):
        alias("diagnostics.repair.cues." + name, "memory.l1_context.reference_checks." + name)
    alias("diagnostics.repair.video_choices", "repair.planning.video_candidates")
    for name in ('repair_strategy_prepare', 'round_reservation', 'video_choice_schedule'):
        alias("diagnostics.repair.video_choices." + name, "repair.planning.video_candidates." + name)
