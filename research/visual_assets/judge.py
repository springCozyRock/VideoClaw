"""Independent assessment. The only optional provider dependency is a VLM transport."""
import io
import json
import re
import tempfile
from pathlib import Path

from .bank import blinded, digest


def prompt(bank):
    text = Path(__file__).with_name("rubric.txt").read_text(encoding="utf8")
    return text + "\n" + json.dumps(blinded(bank), ensure_ascii=False, sort_keys=True)


def validate(answer, bank):
    required = {i["number"]: i["group"] for i in bank["assets"] if i["selected"]}
    seen = set()
    answer = dict(answer, items=[dict(item) for item in answer["items"]])
    ignored_layouts = {}
    for item in answer["items"]:
        n = item["number"]
        if type(n) is not int or n in seen or n not in required:
            raise ValueError("Duplicate or unknown design")
        seen.add(n)
        views = ("four", "single", "other", "unclear")
        choices = views if required[n] == "characters" else ("na",)
        # Layout is defined for character sheets only. Keep a trace of inapplicable labels.
        if required[n] != "characters" and item["layout"] in views:
            ignored_layouts[str(n)] = item["layout"]
            item["layout"] = "na"
        if (item["finish"] not in ("strong", "usable", "weak", "unclear")
                or item["layout"] not in choices
                or item["fit"] not in ("aligned", "conflict", "unclear")
                or not isinstance(item["evidence"], str) or not item["evidence"].strip()):
            raise ValueError(f"Invalid assessment for {n}")
    if seen != set(required):
        raise ValueError("Incomplete panel coverage")
    if ignored_layouts:
        answer["ignored_layouts"] = ignored_layouts
    invalid_axes = []
    for axis in ("style", "relations"):
        row = answer[axis]
        panels = row["panels"]
        if (row["level"] not in ("coherent", "mixed", "conflict", "unclear")
                or not isinstance(panels, list)
                or any(type(n) is not int or n not in required for n in panels)
                or not isinstance(row["evidence"], str)):
            raise ValueError(f"Invalid comparison: {axis}")
        if not row["evidence"].strip() or (row["level"] != "unclear" and len(set(panels)) < 2):
            invalid_axes.append(axis)
            answer[axis] = dict(level="unclear", panels=[], evidence="缺少可核对的比较依据")
    if invalid_axes:
        answer["invalid_axes"] = invalid_axes
    return answer


def parse_result(raw, bank):
    answer = json.loads(re.sub(r"^\s*\x60{3}(?:json)?|\x60{3}\s*$", "", raw.strip()))
    return validate(answer, bank)


def sheets(folder, pictures, refs):
    from PIL import Image, ImageDraw, ImageOps
    paths = []
    for group, images in (("DESIGN", pictures), ("REFERENCE ONLY", refs)):
        for start in range(0, len(images), 4):
            page = images[start:start+4]
            sheet = Image.new("RGB", (2*896, ((len(page)+1)//2)*552), "#d7dfe0")
            pen = ImageDraw.Draw(sheet)
            for slot, (number, data) in enumerate(page):
                x, y = (slot%2)*896, (slot//2)*552
                pen.rectangle((x, y, x+895, y+37), fill="#143438" if group=="DESIGN" else "#693a28")
                pen.text((x+14, y+6), f"{number}   {group}", fill="white", font_size=22)
                with Image.open(io.BytesIO(data)) as src:
                    thumb = ImageOps.exif_transpose(src).convert("RGB")
                    thumb.thumbnail((888, 506))
                    sheet.paste(thumb, (x+(896-thumb.width)//2, y+40+(506-thumb.height)//2))
            file = folder / f"panel_{len(paths)}.jpg"
            sheet.save(file, quality=95)
            paths.append(str(file))
    return paths


def assess(bank, pictures, refs, query, model):
    if not pictures:
        return {"status": "no_images"}
    text = prompt(bank)
    with tempfile.TemporaryDirectory() as tmp:
        paths = sheets(Path(tmp), pictures, refs)
        hashes = [digest(Path(p).read_bytes()) for p in paths]
        response = query(text, paths, model)
        raw = str(getattr(response, "content", response))
    record = dict(model=model, prompt_sha256=digest(text.encode()), page_sha256=hashes)
    try:
        result = parse_result(raw, bank)
        return dict(record, status="assessed", result=result, **({"raw": raw} if result.get("invalid_axes") or result.get("ignored_layouts") else {}))
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        return dict(record, status="invalid", detail=str(exc)[:200], raw=raw)
