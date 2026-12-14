"""Run from the repository root. Reports go to stdout, diagnostics to stderr."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from . import history, production, repair_loop


def run_case(root, media_root, case, kind, work):
    if kind == "productions":
        store, events, clips, references = history.production(root, case, work, media_root)
        return production.evaluate(store, events, case, clips, references, media_root)
    if kind == "interruption":
        observed = history.interruption(root, case)
        return dict(observed=observed, checks=[
            dict(name="recorded_duplicate", source="saved", observed=observed["actual"],
                 expected=["U001"] * 4, passed=observed["actual"] == ["U001"] * 4
                 and observed["expected"] == ["U001"])])
    result, rows = history.reviews(root, case)
    result["checks"] = [dict(name=k, observed=v, expected=True, passed=v, source="saved")
                        for k, v in result["request_facts"].items()]
    if case["id"] == "story08-costume":
        result["checks"].extend(repair_loop.run(work, rows[301]["data"]))
    return result


def evaluate(root, media_root, manifest):
    cases = []
    for kind in ("productions", "interruption", "reviews"):
        for case in ([manifest[kind]] if kind == "interruption" else manifest[kind]):
            row = dict(case, kind=kind)
            try:
                with TemporaryDirectory(prefix="harness-replay-") as tmp:
                    row.update(run_case(root, media_root, case, kind, Path(tmp)))
                row["status"] = "failed" if any(not c["passed"] for c in row["checks"]) else "ok"
            except (OSError, ValueError, KeyError, IndexError, TypeError, sqlite3.Error) as exc:
                row.update(status="error", error=f"{type(exc).__name__}: {exc}", checks=[])
            cases.append(row)
    summary = dict(errors=[c["id"] for c in cases if c["status"] == "error"],
                   failures=[f"{c['id']}/{t['name']}" for c in cases for t in c["checks"] if not t["passed"]])
    summary["unmet_targets"] = [f"{c['id']}/{t['name']}" for c in cases
                                for t in c.get("targets", []) if not t["met"]]
    for source in ("saved", "controlled"):
        selected = [t for row in cases for t in row["checks"] if t["source"] == source]
        summary[source] = dict(passed=sum(t["passed"] for t in selected), total=len(selected))
    return dict(protocol="harness-replay-v1", official_scores=False, summary=summary, cases=cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiments", type=Path, default=Path("experiments"))
    parser.add_argument("--media-root", type=Path, default=Path("videoclaw/backend"))
    parser.add_argument("--strict-targets", action="store_true",
                        help="Also fail on unmet shot look and role coverage targets.")
    args = parser.parse_args()
    manifest = json.loads(Path(__file__).with_name("cases.json").read_text(encoding="utf-8"))
    report = evaluate(args.experiments, args.media_root, manifest)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    summary = report["summary"]
    print(json.dumps(summary, ensure_ascii=False), file=sys.stderr)
    if summary["errors"]:
        return 2
    return int(bool(summary["failures"] or (args.strict_targets and summary["unmet_targets"])))


if __name__ == "__main__":
    sys.exit(main())
