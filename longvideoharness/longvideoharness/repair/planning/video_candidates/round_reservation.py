"""Reserve, accept, and assemble one Best-of-3 repair round."""
import json
from pathlib import Path

from longvideoharness.memory.l4_transcripts.store import encode


def reserve_round(store, key, rid, path, prompt, parents, *, action="repair", params=None, film=None, units=1, limit=5, segment=None):
    # Assembly and paid-round reservations serialize on the same database.
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM events WHERE kind='best3_assembly' AND key=?",(key,)).fetchone():
            return None,False
        prior=db.execute("SELECT seq FROM events WHERE kind='best3_video_render' AND key=?",(rid,)).fetchone()
        if prior: return prior[0],False
        if rid not in (key+"-B",key+"-C"):
            raise ValueError("Unknown Best-of-3 round")
        if action=="retry_original_once" and (rid!=key+"-B" or db.execute(
                "SELECT 1 FROM events WHERE kind='best3_video_render' AND key IN (?,?)",
                (key+"-B",key+"-C")).fetchone()):
            return None,False
        # One original plus at most two automatic alternatives. Replanning and
        # episode-level approval cannot replenish a segment's reservations.
        if segment is not None:
            used = db.execute("""
                SELECT count(*) FROM events r LEFT JOIN events base
                  ON base.seq=json_extract(r.inputs,'$[0]')
                WHERE r.kind='best3_video_render'
                AND coalesce(json_extract(r.data,'$.segment'),
                             json_extract(base.data,'$.native.segment_id'))=?
            """, (segment,)).fetchone()[0]
            if used >= 2:
                return None, False
        if film is not None:
            from longvideoharness.repair.planning.film import reserve_budget
            if not reserve_budget(store, db, film, rid, units, limit, parents):
                return None,False
        value=dict(path=path,prompt=prompt,action=action,params=params,segment=segment)
        seq=store._insert(db,"best3_video_render",rid,tuple(map(encode,(value,parents,[],[]))),parents)
        return seq,True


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
        row=db.execute("SELECT data FROM events WHERE kind='best3_assembly' AND key=? ORDER BY seq DESC LIMIT 1",(key,)).fetchone()
        if row:
            value=json.loads(row[0])
            return value["selected"],value["record"]
        rank=db.execute("SELECT seq,data FROM events WHERE kind='best3_video_rank' AND key=? ORDER BY seq DESC LIMIT 1",(key,)).fetchone()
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
