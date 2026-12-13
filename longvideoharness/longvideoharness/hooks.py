"""Synchronous stage boundaries. Durable event consumers use Harness.subscribe."""
from dataclasses import dataclass
from typing import Callable, Iterable


@dataclass(frozen=True)
class Hooks:
    # A checker observes a version, never submits work. Return zero or more
    # {status, reason, ...} findings. Uncertain observations are review hints.
    checks: tuple[Callable[[dict], Iterable[dict]], ...] = ()

    def inspect(self, event):
        results = []
        for check in self.checks:
            for finding in check(event):
                if finding.get("status") not in ("block", "review") or not finding.get("reason"):
                    raise ValueError("A check must return block/review with a reason")
                results.append(finding)
        return results


class StageBlocked(ValueError):
    def __init__(self, decision):
        self.decision = decision
        super().__init__("; ".join(f["reason"] for f in decision["findings"]
                                   if f["status"] == "block"))
