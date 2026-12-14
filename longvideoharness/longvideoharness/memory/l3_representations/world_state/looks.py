"""Resolve intended shot looks. Segment sources are candidates, never a cast list."""
from collections import defaultdict
import re


def _aliases(designs):
    # Historical catalogs often use "character · named variant". Consider only
    # unambiguous full names or a distinctive multi-word prefix of a longer name.
    aliases = defaultdict(set)
    for key, data in designs.items():
        native = data.get("native", {})
        name = native.get("name") or ""
        label = name.split("·")[-1].strip().casefold()
        for alias in [label, *(native.get("aliases") or [])]:
            if alias and isinstance(alias, str):
                aliases[alias.casefold()].add(key)
        words = label.split()
        if len(words) >= 3:
            aliases[" ".join(words[:2])].add(key)
    return {alias: next(iter(keys)) for alias, keys in aliases.items() if len(keys) == 1}


def _named(text, aliases):
    text = text.casefold()
    hits = set()
    for alias, look in aliases.items():
        if alias.isascii():
            if re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", text):
                hits.add(look)
        elif len(alias) >= 2 and alias in text:
            hits.add(look)
    return hits


def _described(text, candidates, catalog):
    """A legacy change cue can name a destination by two consecutive descriptive words."""
    def phrases(value):
        words = re.findall(r"[a-z]{3,}", value.casefold())
        return set(zip(words, words[1:]))

    # Shared descriptions (for example, a common colour scheme) cannot disambiguate roles.
    owners = defaultdict(set)
    for actor, look in candidates:
        for phrase in phrases(catalog[actor][look].get("summary") or ""):
            owners[phrase].add((actor, look))
    matches = {target for phrase in phrases(text) if len(owners[phrase]) == 1 for target in owners[phrase]}
    return next(iter(matches)) if len(matches) == 1 else None


def timeline(segment, assets, previous):
    catalog = defaultdict(dict)
    for key, row in assets.items():
        data = row["data"]
        if data.get("group") == "characters":
            catalog[data["entity"]][key] = data
    bound = defaultdict(list)
    for item in segment["visual_plan"].get("sources", []):
        key = item["look_id"]
        if key in assets and assets[key]["data"].get("group") == "characters":
            bound[assets[key]["data"]["entity"]].append(key)
    names = {actor: _aliases(designs) for actor, designs in catalog.items()}
    original = {}
    for actor, designs in catalog.items():
        for key, data in designs.items():
            native = data["native"]
            head, sep, tail = (native.get("name") or "").partition("·")
            if native.get("is_default") or (sep and head.strip() == tail.strip()):
                original[actor] = key
    active = {}
    result = {}
    for shot in segment["shots"]:
        cast = {p["entity_id"]: p.get("look_id") for p in shot.get("visible_cast", ())}
        explicit = {b.get("actor_look_id") for b in shot.get("performance_beats", [])}
        text = shot.get("source_text") or shot["content"]
        choices = {}
        # A visible transition still opens on the prior look. A uniquely matching
        # destination can take effect in the following shot, never before this cut.
        transition = re.search(
            r"\b(?:transform|chang|morph|dissolv)\w*(?: from [^.!?]{1,100})? into (.+)", text, re.I)
        returning = re.search(
            r"\b(reverts?|returns?|changes?) (back )?to (her |his |the )?original\b|恢复原[来本]|变回",
            text, re.I)
        candidates = [k for k in active if k in original and active[k] != original[k]
                      and ("visible_cast" not in shot or k in cast)]
        if returning and len(candidates) > 1:
            match = _described(text, [(k, original[k]) for k in candidates], catalog)
            if match:
                candidates = [match[0]]
        for actor, designs in catalog.items():
            if "visible_cast" in shot and actor not in cast:
                continue
            if actor not in bound and actor not in cast and not explicit.intersection(designs):
                continue
            direct = ({cast.get(actor)} | explicit).intersection(designs)
            named = _named(text, names[actor])
            # The identity name may also name the base design. Only a specific
            # variant or explicit return to the original changes an active look.
            if cast.get(actor) and cast[actor] not in designs:
                choices[actor] = None
                continue
            if direct:
                hits = direct
            elif returning and candidates == [actor]:
                hits = {original[actor]}
            elif returning and actor in candidates:
                choices[actor] = None
                active.pop(actor, None)
                continue
            elif len(named) == 1 and (not active.get(actor) or named != {original.get(actor)}):
                hits = named
            else:
                hits = set()
            if len(hits) == 1:
                active[actor] = next(iter(hits))
            elif len(hits) > 1:
                choices[actor] = None
                continue
            elif actor not in active and (actor in cast or actor in previous):
                if previous.get(actor) in designs:
                    active[actor] = previous[actor]
                elif len(bound[actor]) == 1:
                    active[actor] = bound[actor][0]
                else:
                    choices[actor] = None
            if actor in active:
                choices[actor] = active[actor]
        result[shot["unit_id"]] = choices
        if transition:
            targets = [(actor, look) for actor in choices for look in bound[actor] if look != choices[actor]]
            match = _described(transition[1], targets, catalog)
            if match:
                actor, look = match
                active[actor] = look
        for event in shot.get("world_events", ()):
            if event.get("phase") == "completed":
                for change in event.get("changes", ()):
                    if change.get("field") == "look_id" and change["value"] in catalog.get(change["entity"], {}):
                        active[change["entity"]] = change["value"]
    return result
