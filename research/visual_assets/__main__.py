import argparse
import json
import re
import sys
from pathlib import Path

from .bank import coverage_gaps, digest, inside, inspect_bank, summarize, verified
from .judge import assess, prompt

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "videoclaw" / "backend"


def query(text, paths, model):
    sys.path.insert(0, str(BACKEND))
    from config import Config, project_dashscope_key, settings
    from models.vlm_client import VLM
    key = project_dashscope_key()
    if not key:
        raise RuntimeError("No project credentials")
    settings.DASHSCOPE_API_KEY = Config.DASHSCOPE_API_KEY = key
    return VLM().query(text, image_paths=paths, model=model, session_id="independent_asset_review")


def cases(args):
    if args.art:
        yield args.art.stem, args.art.read_bytes()
        return
    manifest = json.loads(args.manifest.read_text())
    root = Path(manifest["root"])
    for row in manifest["inputs"]:
        spec = row["art"]
        if not args.case or row["key"] in args.case:
            yield row["key"], verified(inside(root, spec["path"]), spec["sha256"])


def main():
    parser = argparse.ArgumentParser()
    inp = parser.add_mutually_exclusive_group(required=True)
    inp.add_argument("--manifest", type=Path)
    inp.add_argument("--art", type=Path)
    parser.add_argument("--case", action="append")
    parser.add_argument("--media-root", type=Path, default=BACKEND)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--judge-model", help="Opt in to one VLM call per nonempty bank")
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    seen = set()
    for key, raw in cases(args):
        if not re.fullmatch("[A-Za-z0-9_-]+", key) or key in seen:
            raise ValueError("Invalid or duplicate case ID")
        seen.add(key)
        target = args.out / (key + ".json")
        bank, images, refs = inspect_bank(json.loads(raw), args.media_root)
        request = dict(source_sha256=digest(raw), judge_model=args.judge_model,
                       prompt_sha256=digest(prompt(bank).encode()))
        if target.exists():
            if json.loads(target.read_text()).get("request") != request:
                raise ValueError(f"Different inputs already recorded for {key}. Use another output directory.")
            continue
        result = dict(request=request, case=key, bank=bank, counts=summarize(bank),
                      sole_missing_by_look=coverage_gaps(bank))
        if args.judge_model:
            result["assessment"] = assess(bank, images, refs, query, args.judge_model)
        with target.open("x", encoding="utf8") as file:
            json.dump(result, file, ensure_ascii=False, indent=2)
        print(key, result.get("assessment", {}).get("status", "inventory"), flush=True)
    if not seen or (args.case and set(args.case)-seen):
        raise ValueError("No matching input for one or more cases")


if __name__ == "__main__":
    main()
