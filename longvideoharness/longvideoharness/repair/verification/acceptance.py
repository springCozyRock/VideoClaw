"""Apply the same target and preservation checks at every automatic hand-off."""


def accept(ranking, criteria, target, *, strict=True):
    if ranking.get("best") == "A":
        return ranking
    reason = None
    if ranking.get("resolved") is not True:
        reason = "Target or preservation criteria not satisfied"
    elif strict or ranking.get("comparison_status"):
        order = ranking.get("presentation_order", [])
        index = "ABC".find(ranking["best"])
        if (
            ranking.get("comparison_status") != "verified"
            or 0 not in order
            or index not in order
            or sorted(order) != list(range(len(order)))
            or len(order) not in (2, 3)
        ):
            reason = "Missing anonymous comparison evidence"
        else:
            a, b = ["ABC"[order.index(i)] for i in (0, index)]
            versions = ranking.get("versions", {})
            req = "R" + str(criteria.index(target) + 1)
            before = versions.get(a, {}).get(req, {}).get("verdict")
            after = versions.get(b, {})
            regression = ranking.get("comparisons", {}).get(a + ">" + b, {}).get("regression")
            if (
                before != "conflict"
                or regression != "none"
                or not all(after.get(f"R{i+1}", {}).get("verdict") == "match" for i in range(len(criteria)))
            ):
                reason = "No verified correction without regression"
    return dict(ranking, best="A", resolved=False, reason=reason) if reason else ranking
