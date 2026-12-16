"""View order is a delivery constraint, independent of a subjective quality score."""

import hashlib
import json
from pathlib import Path


REQUIRED_VIEWS = ["portrait", "front", "profile", "back"]


def same_bytes(path, record):
    return Path(path).is_file() and record.get("sha256") == hashlib.sha256(Path(path).read_bytes()).hexdigest()


def check_views(review, compare_body=False, *, candidate=None):
    views = review.get("observed_views")
    if (not isinstance(views, list)
            or any(v not in (*REQUIRED_VIEWS, "other") for v in views)):
        raise ValueError("Missing or invalid observed_views in character review")
    issues_found = []
    corrections = []
    if views != REQUIRED_VIEWS:
        observed = ", ".join(views) or "none"
        issues_found.append("Observed character views from left to right: " + observed)
        corrections.append("Draw one row: large frontal head-and-shoulders portrait, full frontal body, "
                           "full body in true side profile, full body from behind. Correct the misplaced "
                           "or missing angles observed in this order: " + observed + ".")
    elif candidate:
        geometry = sheet_geometry(candidate)
        if geometry:
            issues_found.append(geometry)
            corrections.append(geometry)
    if compare_body:
        plans = review.get("body_plans")
        if (not isinstance(plans, list) or len(plans) != 2
                or any(p not in ("biped", "quadruped", "other", "unclear") for p in plans)):
            raise ValueError("Missing or invalid body_plans in character review")
        if "unclear" not in plans and plans[0] != plans[1]:
            issues_found.append(f"Body plan changed from {plans[0]} to {plans[1]}")
            corrections.append(f"Restore the reference's {plans[0]} anatomy and limb functions throughout.")
    if not issues_found:
        return review
    fix = " ".join(corrections)
    issues = review.get("issues") or []
    return dict(review, is_acceptable=False, blocking=True, sheet_conflict=True,
                issues=issues_found + (issues if isinstance(issues, list) else [str(issues)]),
                suggested_fix=(fix + " " + str(review.get("suggested_fix") or "")).strip())


def eligible_sheet(row, path):
    record = row.get("records", {}).get(path, {})
    review = record.get("review") or {}
    return (record.get("signature") == row.get("signature")
            and not review.get("review_error")
            and not review.get("sheet_conflict")
            and not review.get("blocking")
            and review.get("observed_views") == REQUIRED_VIEWS
            and same_bytes(path, record))


def verified_legacy_sheet(path):
    """Legacy sessions have no material.json. Bind the review to the actual saved bytes."""
    try:
        record = json.loads(Path(path + ".views.json").read_text())
        return (isinstance(record, dict) and record.get("observed_views") == REQUIRED_VIEWS
                and same_bytes(path, record))
    except (ValueError, OSError):
        return False


def record_legacy_sheet(path, review):
    if review.get("observed_views") != REQUIRED_VIEWS:
        raise ValueError("Unverified sheet")
    data = dict(observed_views=review["observed_views"], sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest())
    Path(path + ".views.json").write_text(json.dumps(data))


def sheet_geometry(path):
    """Flag only clear 2x2 sheets or near-copies of the first figure on plain white."""
    from PIL import Image, ImageOps, ImageChops
    with Image.open(path) as original:
        im = ImageOps.exif_transpose(original).convert("L")
        im.thumbnail((512, 320))
    ink = im.point(lambda v: 255 if v < 220 else 0)

    def bands(image, axis):
        proj = image.getprojection()[axis]
        edges = [i for i, (left, right) in enumerate(zip([0]+proj, proj+[0])) if left != right]
        return [(l, r) for l, r in zip(edges[::2], edges[1::2]) if r-l > len(proj)*0.06]

    w, h = im.size
    rows = bands(ink, 1)
    if len(rows) == 2 and all(y-x > h/4 for x, y in rows):
        if all(len(bands(ink.crop((0, x, w, y)), 0)) == 2 for x, y in rows):
            return "Two stacked rows detected. Use one horizontal row of four views."
    cols = bands(ink, 0)
    if len(cols) < 2:
        return ""
    a, b = (ink.crop((x, 0, y, h)) for x, y in cols[:2])
    if abs(a.width-b.width) > 0.1 * max(a.width, b.width):
        return ""
    b = b.resize(a.size, Image.Resampling.NEAREST)
    shared = ImageChops.darker(a, b).histogram()[255]
    union = ImageChops.lighter(a, b).histogram()[255]
    if union and shared / union >= 0.90:
        return "The first two silhouettes repeat at the same scale. Enlarge the first to a head-and-shoulders portrait."
    return ""
