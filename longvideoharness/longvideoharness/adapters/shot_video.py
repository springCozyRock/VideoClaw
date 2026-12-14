"""Compile a proposal without mutating a storyboard or its prepared media."""
from hashlib import sha256
from pathlib import Path

from ..memory.l1_context.reference_selection import fingerprint


def index_designs(memory, designs):
    """Only explicitly verified camera metadata may introduce another scene reference."""
    selected = memory.assets(designs)
    for row in designs.get("settings", []):
        view = row.get("scene_view")
        if not isinstance(view, dict) or row["id"] not in selected or view.get("verified") is not True:
            continue
        source = selected[row["id"]]
        media = memory.media(row["selected"])
        try:
            memory.store.register_view(source=source, media=media, scene=view["scene_id"],
                viewpoint=view["viewpoint"], shot_scale=view["shot_scale"], verified=True,
                landmarks=view.get("landmarks", ()), crop=view.get("crop"))
        except (ValueError, KeyError, TypeError, OSError) as exc:
            memory.store.record("rejected_view", row["id"], dict(error=type(exc).__name__), inputs=[source])
    return selected


def validate_supplements(items):
    for item in items:
        path = Path(item["media"])
        if not path.is_file() or sha256(path.read_bytes()).hexdigest() != item["digest"]:
            raise ValueError("Pinned reference changed. Review before regenerating.")


def prepare(memory, segment, materials, *, media_slots, model="", checks=None, eligible=None,
            pin=False, regenerate=False, prior=(), variant=None):
    """Pin inputs on first dispatch. Late observations can inform an explicit new take."""
    store = memory.store
    rows = [dict(m, selected=memory.media(m.get("selected"))) for m in materials]
    context = None
    if pin:
        selections = [store.latest("clip_selection", k) for k in prior]
        with store.connect() as db:
            assets = [r[0] for r in db.execute(
                "SELECT max(seq) FROM events WHERE kind='asset' GROUP BY key ORDER BY key")]
        key = fingerprint([segment, rows, media_slots, model, selections, assets, variant])
        previous = store.latest("shot_memory_pin", key)
        if previous and not regenerate:
            seq = store.get(previous)["inputs"][0]
            context = dict(store.get(seq)["data"], seq=seq)
            validate_supplements(context["additions"])
    if not context:
        dependency = checks.await_previous(segment) if checks else None
        context = store.before_step(task="shot_video", segment=segment, materials=rows,
            dependency=dependency, media_slots=media_slots, eligible=eligible,
            image_label="@图片" if "seedance" in model else "Image ")
        if pin:
            store.record("shot_memory_pin", key, {}, inputs=[context["seq"]])
    if segment["generation_mode"] == "multiref2v":
        segment = dict(segment, _shot_looks=context["shots"])
    if not context["additions"]:
        return segment, materials, context

    sources = list(segment["visual_plan"]["sources"])
    augmented = list(materials)
    for item in context["additions"]:
        brief = dict(look_id=item["look_id"], purpose=item["purpose"])
        sources.append(brief)
        augmented.append(dict(id=f"{segment['segment_id']}_memory_{len(sources)}",
                              role="entity", mode="multiref2v", segment_id=segment["segment_id"],
                              brief=brief, selected=item["media"], versions=[item["media"]]))
    plan = dict(segment["visual_plan"], sources=sources)
    return dict(segment, visual_plan=plan), augmented, context
