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
    # An entity name is a catalog key. In an image prompt a model often
    # prints it as a caption under the subject. Retain the visual description.
    if isinstance(brief, dict) and brief.get("description") and category in ("character", "prop"):
        name = brief.get("name")
        sources = ["Match the attached subject's identity, markings and proportions."
                   if name and purpose == name + "的身份与外观" else purpose for purpose in sources]
        brief = " ".join(str(brief[k]) for k in ("species", "description") if brief.get(k))
    if not isinstance(brief, str):
        brief = json.dumps(brief, ensure_ascii=False)
    references = "\n".join(f"Reference {i}. {purpose}" for i, purpose in enumerate(sources, 1))
    return template_text.format(style=style, brief=brief, sources=references).strip()


def generated_review_prompt(category, evaluator, brief, style, *, selection=False, links=()):
    if links:
        brief = dict(design=brief, physical_layout=links)
    checks = {
        "character": "Inspect the requested four views in order: frontal portrait, front full body, side full body and rear full body. Check visibility, anatomy, consistent scale and white background.",
        "setting": "Check the depicted setting, occupancy, scale, layout and visible overlays against the brief.",
        "prop": "Check the shape, parts, material and requested state of the depicted object.",
        "eval_frame": "Check the required instant, visible action, framing and contact relationships.",
        "eval_grid": "Read the panels in their specified order. Check each requested visible state and the transitions between panels."
    }
    if links:
        checks[category] += (" Inspect count and placement. The item specified by match appears once. "
                             "For reserve, leave the item and substitutes out of this design.")
    output = ("Rank the attached candidates in attachment order, starting at 1. Return JSON with candidate "
              "(integer), usable (boolean), reason and remaining_issues (array). Choose the closest even if all have defects."
              if selection else
              "Return JSON with is_acceptable and blocking (booleans), issues (array) and suggested_fix (string). "
              "Set blocking only if the observed defect makes the asset unusable. Report an empty issues array when acceptable.")
    return render("reference", "eval_generated", kind=category if category != "reference" else evaluator,
                  brief=brief, style=style, checks=checks[category if category != "reference" else evaluator], output=output)


def image_limit(data):
    if data.get("_keyframe_target") and "keyframe_limit" in data:
        count = data["keyframe_limit"]
        if type(count) is not int or not 1 <= count <= 5:
            raise ValueError("keyframe_limit must be 1 through 5")
        return count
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
    from core.media.turnaround import eligible_sheet
    for path in row.get("versions", []):
        if row.get("requires_four_views") and not eligible_sheet(row, path):
            continue
        record = records.get(path, {})
        if (path != selected and record.get("signature") == selected_spec
                and record.get("review", {}).get("is_acceptable") is True):
            versions.append(path)
    return versions


def correction_request(data, row, category, key, model, paths, hashes, prompt, feedback):
    """Edit a verified failed drawing when no authoritative image already conditions it."""
    original = (model, paths, hashes, prompt)
    editor = data.get("image_it2i_model")
    if (paths or not editor or category not in ("setting", "prop", "character") or not feedback
            or not row.get("versions")):
        return original
    previous = row["versions"][-1]
    record = row.get("records", {}).get(previous, {})
    review = record.get("review") or {}
    if (record.get("signature") != key or review.get("is_acceptable") is not False
            or review.get("review_error") or review.get("visual_constraint_failed")
            or not review.get("suggested_fix") or not Path(previous).is_file()):
        return original
    digest = hashlib.sha256(Path(previous).read_bytes()).hexdigest()
    if digest != record.get("sha256"):
        return original
    correction = render("character", "correct_design")
    return editor, [previous], {previous: digest}, prompt + "\n" + correction
