"""Map visual plans and visible casts to ordered reference slots."""


def slots(seg):
    mode,p=seg["generation_mode"],seg["visual_plan"]
    visual_shots = [{k:v for k,v in shot.items() if k not in ("source_text","spoken_line","speech_separated","speech")}
                    if "spoken_line" in shot else shot for shot in seg["shots"]]
    if mode=="fflf2v":
        return [(r,dict(role=r,state=p[r],shot=visual_shots[i])) for r,i in (("first_frame",0),("last_frame",-1))]
    if mode=="keyframe2v":
        shots={s["unit_id"]:s for s in visual_shots}
        return [("keyframe",dict(k,shot=shots[k["unit_id"]])) for k in p["keyframes"]]
    if mode=="grid2v":
        return [("grid",dict(reading_order=p["reading_order"],panels=p["panels"],shots=visual_shots))]
    return [("entity",s) for s in p["sources"]]


def frame_sources(brief, sources):
    if "shot" in brief:
        shots = [brief["shot"]]
    elif "panels" in brief:
        units = {p["unit_id"] for p in brief["panels"]}
        shots = [s for s in brief["shots"] if s["unit_id"] in units]
    else:
        return sources
    if not shots or any("visible_cast" not in s for s in shots):
        return sources
    cast = {c["entity_id"] for s in shots for c in s["visible_cast"]}
    return [r for r in sources if not r.get("character_id") or r["character_id"] in cast]
