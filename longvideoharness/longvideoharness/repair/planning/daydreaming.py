"""Offline next-action policy. No judge, reservation, render or note writes."""
from dataclasses import asdict, dataclass

from ..attribution.review import review_polarity
from ..detection.triage import POLICY, triage


@dataclass(frozen=True)
class Budget:
    # Counts include originals and outstanding reservations across host paths.
    images: int
    videos: int
    pending: bool = False

    def __post_init__(self):
        if any(type(n) is not int or n < 0 for n in (self.images, self.videos)):
            raise ValueError("Invalid reservation count")


@dataclass(frozen=True)
class Intervention:
    """Upstream attribution is explicit. The detection dimension is not the cause."""
    problem_id: str
    version: str
    target_seq: int
    action: str
    hypothesis: str
    change: str
    preserve: str
    verify: str
    upstream_checked: bool = False
    retry_eligible: bool = False  # Host verified resampling can vary, e.g. no fixed seed.
    # Fingerprints of actual changes (not plan IDs); evidence after the prior attempt.
    fingerprint: str = ""
    previous: tuple[str, ...] = ()
    new_evidence: tuple[int, ...] = ()


def change_veto(fingerprint, previous, *, third_draw, new_evidence=(), verified_seqs=()):
    """A necessary condition even for a fully reviewed plan. None is not approval."""
    if not fingerprint.strip() or fingerprint in previous:
        return "missing_or_repeated_change"
    if third_draw and (not previous or not new_evidence or not set(new_evidence).issubset(verified_seqs or ())):
        return "third_draw_needs_new_evidence_and_prior_plan"
    return None


def decide(problem, *, selected_version, review=None, required=False, applicable=None,
           conflict=False, intervention=None, lineage=(), budget=None):
    """Advise on one version-bound problem. Never infer permission from severity alone.

    applicable is the host's scope check (shot intent, reference role, visible state).
    A review carries problem_id and artifact_version_id in the caller's envelope.
    """
    code = problem.get("dimension_id") or problem.get("check_id")
    tags = "attribution_tags" if problem.get("dimension_id") else "check_tags"
    finding = dict(attribution_tags=problem.get(tags), severity=problem.get("severity"))
    route = triage(code, finding, required=required) if code else "unsupported"
    if not code and problem.get("source") == "director" and problem.get("expected"):
        route = "priority"
    pid, version = problem.get("problem_id"), problem.get("artifact_version_id")
    plan = intervention

    def result(action, reason, target=None):
        return dict(policy=POLICY, problem_id=pid, artifact_version_id=version, route=route,
                    dimension=code, tags=problem.get(tags),
                    expected=problem.get("expected"), localization=problem.get("localization"),
                    evidence=problem.get("evidence"), budget=asdict(budget) if budget else None,
                    intervention=asdict(plan) if target is not None else None,
                    action=action, reason=reason, target_seq=target,
                    images=int(action == "repair_image"),
                    videos=int(action in ("repair_video", "retry_original_once")))

    if not pid or not version or version != selected_version:
        return result("stop", "stale_or_unbound")
    if budget and budget.pending:
        return result("reconcile", "pending_receipt")
    if route == "unsupported":
        return result("archive", "outside_current_protocol")
    if conflict or (applicable is False and required):
        return result("collect_evidence", "conflicting_sources")
    if applicable is False:
        return result("keep", "outside_intent_or_reference_role")
    if not review:
        if route == "priority" or (route == "conditional" and applicable is True):
            return result("recheck", "verify_observation_and_requirement")
        return result("audit" if route == "audit" else "check_scope", "no_independent_review")
    if review.get("problem_id") != pid or review.get("artifact_version_id") != version:
        return result("collect_evidence", "unbound_review")
    try:
        verdict = review_polarity(review)
    except ValueError:
        return result("collect_evidence", "inconsistent_review")
    if review.get("verdict", verdict) != verdict:
        return result("collect_evidence", "inconsistent_review")
    if verdict == "false_positive":
        return result("keep", "false_positive")
    if verdict != "confirmed" or not problem.get("evidence") or not problem.get("localization"):
        return result("collect_evidence", "unverified_finding")
    if review.get("impact") == "low" and not required:
        return result("keep", "low_impact")
    if not required and review.get("impact") not in ("medium", "high"):
        return result("collect_evidence", "unknown_impact")
    if applicable is not True:
        return result("check_scope", "requirement_scope_unknown")
    if not plan:
        return result("investigate", "cause_unresolved")
    if (plan.problem_id != pid or plan.version != version or type(plan.target_seq) is not int
            or plan.target_seq <= 0 or plan.target_seq not in lineage
            or not all(isinstance(s, str) and s.strip() for s in (plan.hypothesis, plan.change, plan.preserve, plan.verify))):
        return result("collect_evidence", "unbound_or_incomplete_plan")
    if plan.action in ("patch_shot", "reuse_material", "recompile_context", "rebind_material", "reassemble"):
        return result(plan.action, "verify_upstream_before_render", plan.target_seq)
    if plan.action not in ("repair_image", "repair_video", "retry_original_once"):
        return result("stop", "unknown_action")
    if not budget:
        return result("stop", "unknown_budget")
    if budget.videos >= 3:
        return result("stop", "segment_limit")
    if plan.action == "repair_image":
        if budget.images >= 5:
            return result("stop", "image_limit_review_alternatives")
    elif not plan.upstream_checked or not budget.videos:
        return result("collect_evidence", "verify_inputs_and_original")
    elif plan.action == "retry_original_once":
        if budget.videos != 1 or not plan.retry_eligible:
            return result("stop", "retry_not_eligible")
        return result(plan.action, "single_sampling_retry", plan.target_seq)
    veto = change_veto(plan.fingerprint, plan.previous,
                       third_draw=plan.action == "repair_video" and budget.videos == 2,
                       new_evidence=plan.new_evidence, verified_seqs=review.get("new_evidence_seqs", ()))
    if veto:
        return result("stop", veto)
    return result(plan.action, "compare_candidate_before_selection", plan.target_seq)
