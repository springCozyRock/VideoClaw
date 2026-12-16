"""Reserve, accept, and assemble one Best-of-3 repair round."""
import json
from pathlib import Path

from longvideoharness.memory.l4_transcripts.store import encode


from longvideoharness.repair.planning.attempt_budget import AdmissionDenied, admit, close, active_version


def reserve_round(store, key, rid, path, prompt, parents, *, action="repair", params=None,
                  film=None, units=1, limit=5, segment=None, change=None, history=1, max_draws=3,
                  dependency=None):
    if not isinstance(segment, str) or not segment.strip():
        raise ValueError("A logical segment is required for every video round")
    if rid not in (key+"-B", key+"-C"):
        raise ValueError("Unknown Best-of-3 round")
    try:
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM events WHERE kind='best3_assembly' AND key=?", (key,)).fetchone():
                return None, False
            prior = db.execute("SELECT seq,data,inputs FROM events WHERE kind='best3_video_render' AND key=?",
                               (rid,)).fetchone()
            if prior:
                saved = json.loads(prior["data"])
                if (saved.get("segment", segment) != segment or saved["path"] != path
                        or json.loads(prior["inputs"])[:1] != list(parents)[:1]):
                    return None, False
                return prior["seq"], False
            if dependency and not active_version(db, *dependency):
                raise AdmissionDenied("Adjacent selection changed")
            if action == "retry_original_once":
                if rid != key+"-B":
                    return None, False
                max_draws = min(2, max_draws)
            version = parents[0] if parents else None
            slot, fresh = admit(store, db, "video", segment, "candidate/"+rid, origin=action,
                                history=history, change=change, limit=max_draws,
                                version=version, inputs=parents, seconds=(params or {}).get("duration"))
            if not fresh:
                raise AdmissionDenied("Existing reservation without a matching command")
            if film is not None:
                from longvideoharness.repair.planning.film import reserve_budget
                if not reserve_budget(store, db, film, rid, units, limit, parents):
                    raise AdmissionDenied("Episode repair budget exhausted")
            value = dict(path=path, prompt=prompt, action=action, params=params,
                         segment=segment, reservation=slot, dependency=dependency)
            seq = store._insert(db, "best3_video_render", rid,
                                tuple(map(encode, (value,parents,[],[]))), parents)
            return seq, True
    except AdmissionDenied:
        return None, False


def settle_round(store, command, path):
    close(store, store.get(command)["data"].get("reservation"), path=path)


def accepted_round(store, command):
    with store.connect() as db:
        return db.execute("SELECT seq,data FROM events WHERE kind='video_accepted' AND inputs IN "
            "(SELECT json_array(seq) FROM events WHERE kind='video_attempt' AND inputs=json_array(?)) "
            "ORDER BY seq DESC LIMIT 1",(command,)).fetchone()

def assembly_choice(store, clip):
    info=clip.get("best3_video") or {}
    original=clip.get("selected")
    native=clip.get("records",{}).get(original)
    if original!=info.get("baseline") or not info.get("key"):
        return original,native
    key=info["key"]
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        # A late result may not override a manual selection or an edited neighbor.
        command = db.execute("SELECT data,inputs FROM events WHERE kind='best3_video_render' AND key=?",
                                       (key+"-B",)).fetchone()
        if command:
            record = json.loads(command["data"])
            parents = json.loads(command["inputs"])
            dep = record.get("dependency")
            if ((parents and record.get("segment") and not active_version(db, record["segment"], parents[0]))
                    or (dep and not active_version(db, *dep))):
                return original,native
        row=db.execute("SELECT data FROM events WHERE kind='best3_assembly' AND key=? ORDER BY seq DESC LIMIT 1",(key,)).fetchone()
        if row:
            value=json.loads(row[0])
            return value["selected"],value["record"]
        rank=db.execute("SELECT seq,data FROM events WHERE kind='best3_video_rank' AND key=? ORDER BY seq DESC LIMIT 1",(key,)).fetchone()
        if command and not rank and record.get("reservation"):
            pending = not db.execute("SELECT 1 FROM events WHERE kind='draw_closed' AND key=?",
                                     (str(record["reservation"]),)).fetchone()
            if pending:
                # Do not freeze assembly before the existing task can be reconciled.
                raise AdmissionDenied("Pending candidate needs receipt reconciliation before assembly")
        selected=original
        if rank:
            result=json.loads(rank["data"])
            path=result["winner"]
            if path!=original and Path(path).is_file():
                rid=key+"-"+"ABC"[result["paths"].index(path)]
                candidate=db.execute("SELECT data FROM events WHERE kind='best3_video_candidate' AND key=? ORDER BY seq DESC LIMIT 1",(rid,)).fetchone()
                if candidate:
                    selected,native=path,json.loads(candidate[0])["record"]
        parents=[rank["seq"]] if rank else []
        store._insert(db,"best3_assembly",key,tuple(map(encode,(dict(selected=selected,record=native),parents,[],[]))),parents)
    return selected,native
