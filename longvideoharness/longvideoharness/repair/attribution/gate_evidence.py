"""Assign a local intervention only to evidence on this version's input path."""
ACTIONS = {
    "material": "replace_material",
    "asset": "replace_material",
    "storyboard_saved": "patch_shot",
    "storyboard_reviewed": "patch_shot",
    "storyboard_input": "patch_shot",
    "video_context": "recompile_context",
    "context_compiled": "recompile_context",
    "submission_check": "recompile_context",
}


def localize(store, event, gate, findings):
    chain = {row["seq"]: row for row in store.lineage(event["seq"])}
    proposals = []
    for finding in findings:
        if finding["status"] != "block":
            continue
        # A hook may identify an earlier artifact, but cannot redirect edits to a sibling.
        target = chain.get(finding.get("source", event["seq"]))
        if not target:
            raise ValueError("Repair evidence outside artifact lineage")
        action = ACTIONS.get(target["kind"], "collect_evidence")
        plan = dict(action=action, target=target["seq"], key=target["key"],
                    unit=finding.get("unit"), look=finding.get("look"), reason=finding["reason"])
        proposal = store.record("stage_repair_plan", f"{gate}/{len(proposals)}", plan,
                                inputs=[gate, target["seq"]])
        proposals.append(dict(plan, seq=proposal))
    return proposals
