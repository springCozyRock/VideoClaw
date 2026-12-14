"""Filter by identity, time and camera direction before ranking composition."""
from hashlib import sha256
from pathlib import Path

from ..world_state.events import point, snapshot


def register(store, *, source, media, scene, viewpoint, shot_scale, verified, position=None,
             seconds=None, landmarks=(), looks=(), crop=None, continuity_id=None):
    from math import isfinite
    parent = store.get(source)
    if store.latest(parent["kind"], parent["key"]) != source:
        raise ValueError("Superseded view source")
    if parent["kind"] == "clip_selection":
        point(position or ())
        if type(seconds) not in (int, float) or not isfinite(seconds) or seconds < 0:
            raise ValueError("A historical view needs a frame time")
    elif parent["kind"] == "asset":
        data = parent["data"]
        native = data.get("native", {})
        choice = native.get("records", {}).get(native.get("selected"), {}) or {}
        if verified and (native.get("selection_reason") == "best_available_with_issues" or
                         (choice.get("review") or {}).get("is_acceptable") is False):
            raise ValueError("Cannot verify a rejected scene design")
        if data.get("media") != str(Path(media).resolve()):
            raise ValueError("View does not match the selected asset")
    else:
        raise ValueError("A view requires a design asset or selected clip")
    if (not all(isinstance(s, str) and s.strip() for s in (scene, viewpoint, shot_scale))
            or type(verified) is not bool):
        raise ValueError("Specify scene, viewpoint, scale and verification")
    path = Path(media).resolve(strict=True)
    if crop is not None:
        x, y, right, bottom = crop
        if not (0 <= x < right <= 1 and 0 <= y < bottom <= 1):
            raise ValueError("Expected a normalized crop")
    data = dict(scene=scene, viewpoint=viewpoint, shot_scale=shot_scale, landmarks=list(landmarks),
                looks=list(looks), verified=verified, seconds=seconds, continuity_id=continuity_id,
                media=str(path), digest=sha256(path.read_bytes()).hexdigest(), crop=crop)
    return store.record("visual_view", f"{source}/{path}/{seconds}", data, inputs=[source],
                        position=position or ())


def candidates(rows, *, scene, position, viewpoint, shot_scale, landmarks=(), looks=(),
               continuity_id=None, exclude=()):
    start = point(position)
    scored = []
    for row in rows:
        if row["kind"] != "visual_view":
            continue
        d, p = row["data"], tuple(row["position"])
        if not d["verified"] or d["scene"] != scene or d["viewpoint"] != viewpoint:
            continue
        if p and (p >= start[:len(p)] or continuity_id != d.get("continuity_id")
                  or (not continuity_id and p[0] != start[0])):
            continue
        if not set(d["looks"]) <= set(looks) or not set(landmarks) <= set(d["landmarks"]):
            continue
        exact = d["shot_scale"] == shot_scale
        close = shot_scale in ("close-up", "close_up", "detail", "特写", "近景")
        if not exact and not (close and d.get("crop")):
            continue
        path = Path(d["media"])
        if str(path) in exclude or not path.is_file() or sha256(path.read_bytes()).hexdigest() != d["digest"]:
            continue
        ranked = dict(seq=row["seq"], media=str(path), digest=d["digest"],
                      crop=None if exact else d["crop"], viewpoint=viewpoint, shot_scale=shot_scale)
        scored.append(((exact, not p, p, row["seq"]), ranked))
    return [item for _, item in sorted(scored, key=lambda pair: pair[0], reverse=True)]


def retrieve(store, *, as_of=None, **query):
    cutoff, rows = snapshot(store, as_of)
    return dict(as_of=cutoff, items=candidates(rows, **query))


def materialize(view, directory):
    """Only crop a reviewed rectangle, never extrapolate an unseen camera direction."""
    path = Path(view["media"])
    if sha256(path.read_bytes()).hexdigest() != view["digest"]:
        raise ValueError("Scene reference changed")
    if not view.get("crop"):
        return str(path)
    from PIL import Image
    from tempfile import NamedTemporaryFile
    root = Path(directory) / "view_crops"
    root.mkdir(exist_ok=True)
    dest = root / (sha256(str((view["digest"], view["crop"])).encode()).hexdigest() + ".png")
    if not dest.exists():
        with Image.open(path) as image:
            box = tuple(round(n * size) for n, size in zip(view["crop"], image.size * 2))
            if min(box[2]-box[0], box[3]-box[1]) < 256:
                raise ValueError("Not enough detail for crop")
            with NamedTemporaryFile(dir=root, delete=False) as out:
                image.crop(box).save(out, format="PNG")
            Path(out.name).replace(dest)
    return str(dest)
