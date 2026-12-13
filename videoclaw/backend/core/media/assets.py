"""Style, asset prompts and version selection shared across stages."""
import hashlib
import json
from pathlib import Path

from core.production import render


def project_style(data):
    script = data.get("_session_artifacts", {}).get("script_generation", {})
    planned = data.get("_session_artifacts", {}).get("character_design", {}).get("asset_plan", {})
    return data.get("_asset_style") or script.get("visual_style") or planned.get("visual_style") or data.get("style") or ""


def asset_drawing_prompt(category, template, style, brief, sources, variant):
    from prompts.loader import load_prompt
    # Select the variant instructions before interpolating any user text.
    template_text = load_prompt(category, template)
    if "<variant>" in template_text:
        before, rest = template_text.split("<variant>", 1)
        variant_text, after = rest.split("</variant>", 1)
        template_text = before + (variant_text if variant else "") + after
    return template_text.format(style=style, brief=brief if isinstance(brief, str) else json.dumps(brief, ensure_ascii=False),
                                sources=json.dumps(sources, ensure_ascii=False))


def generated_review_prompt(category, evaluator, brief, style, *, selection=False):
    checks = {
        "character": "Inspect the requested four views in order: frontal portrait, front full body, side full body and rear full body. Check visibility, anatomy, consistent scale and white background.",
        "setting": "Check the depicted setting, occupancy, scale, layout and visible overlays against the brief.",
        "prop": "Check the shape, parts, material and requested state of the depicted object.",
        "eval_frame": "Check the required instant, visible action, framing and contact relationships.",
        "eval_grid": "Read the panels in their specified order. Check each requested visible state and the transitions between panels."
    }
    output = ("Rank the attached candidates in attachment order, starting at 1. Return JSON with candidate "
              "(integer), usable (boolean), reason and remaining_issues (array). Choose the closest even if all have defects."
              if selection else
              "Return JSON with is_acceptable and blocking (booleans), issues (array) and suggested_fix (string). "
              "Set blocking only if the observed defect makes the asset unusable. Report an empty issues array when acceptable.")
    return render("reference", "eval_generated", kind=category if category != "reference" else evaluator,
                  brief=brief, style=style, checks=checks[category if category != "reference" else evaluator], output=output)


def image_limit(data):
    return 2 if data.get("production_gate") else 3


def source_bindings(catalog, previous):
    refs = {}
    for key, asset in catalog.items():
        items = list(asset.get("source_refs", []))
        if not items and asset.get("reference_file") and not asset["base"]:
            items = [dict(path=asset["reference_file"], sha256=asset["reference_sha256"], purpose="Use the location layout." if asset["group"] == "settings" else asset["name"])]
        if "source_refs" not in asset and not items:
            items = previous.get(key, {}).get("source_refs", [])
        for item in items:
            if hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest() != item["sha256"]:
                raise ValueError("用户参考图内容与记录不符")
        refs[key] = items
    return refs


def approved_asset_versions(row):
    selected = row.get("selected")
    if not selected:
        return []
    versions = [selected]
    records = row.get("records", {})
    selected_spec = records.get(selected, {}).get("signature")
    for path in row.get("versions", []):
        record = records.get(path, {})
        if (path != selected and record.get("signature") == selected_spec
                and record.get("review", {}).get("is_acceptable") is True):
            versions.append(path)
    return versions
