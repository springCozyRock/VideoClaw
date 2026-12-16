"""One durable admission per generation, in the session's existing L4 transaction."""

import json
import os
from dataclasses import dataclass

from longvideoharness.memory.l4_transcripts.store import encode


class AdmissionDenied(ValueError):
    pass


@dataclass(frozen=True)
class Usage:
    used: int
    pending: tuple
    changes: tuple


def _read(db, kind, key):
    return db.execute(
        "SELECT seq,data,inputs FROM events WHERE kind=? AND key=? ORDER BY seq DESC LIMIT 1", (kind, key)
    ).fetchone()


def _write(store, db, kind, key, data, inputs):
    return store._insert(db, kind, key, tuple(map(encode, (data, inputs, [], []))), inputs)


def _scope(media, target):
    if media not in ("image", "video") or not isinstance(target, str) or not target.strip():
        raise AdmissionDenied("Missing logical generation target")
    return media + "/" + target


def usage(db, media, target, *, history=0):
    """The store is session-local. VideoClaw segment IDs include the episode.
    Import the old baseline once. Subsequent snapshots may already include our draws.
    """
    scope = _scope(media, target)
    rows = db.execute(
        "SELECT seq,data FROM events WHERE kind='draw_reserved' AND key=? ORDER BY seq", (scope,)
    ).fetchall()
    used, pending, changes = 0, [], []
    if rows:
        used = json.loads(rows[0]["data"])["baseline"]
    elif media == "video":
        # Older best3 reservations include failed and unselected candidates.
        count = db.execute(
            """
            SELECT count(*) FROM events r LEFT JOIN events v ON v.seq=json_extract(r.inputs,'$[0]')
            WHERE r.kind='best3_video_render'
              AND coalesce(json_extract(r.data,'$.segment'),json_extract(v.data,'$.native.segment_id'))=?
        """,
            (target,),
        ).fetchone()[0]
        versions = db.execute(
            """SELECT count(DISTINCT json_extract(data,'$.media'))
            FROM events WHERE kind='video_result' AND key=?""",
            (target,),
        ).fetchone()[0]
        used = max(versions, max(history, int(count > 0)) + count)
    for seq, payload in rows:
        data = json.loads(payload)
        status = _read(db, "draw_closed", str(seq))
        if status and json.loads(status["data"])["state"] == "not_submitted":
            continue
        if not status:
            pending.append(seq)
        if data.get("change"):
            changes.append(data["change"])
        used += 1
    return Usage(max(history, used), tuple(pending), tuple(changes))


def snapshot(store, media, target, *, history=0):
    with store.connect() as db:
        return usage(db, media, target, history=history)


def lookup(store, media, target, operation):
    """Recover a known operation and settlement without opening a new reservation."""
    with store.connect() as db:
        row = db.execute(
            """SELECT r.seq, r.data, c.data FROM events r
            LEFT JOIN events c ON c.kind='draw_closed' AND c.key=CAST(r.seq AS TEXT)
            WHERE r.kind='draw_reserved' AND r.key=? AND json_extract(r.data,'$.operation')=?
            ORDER BY r.seq DESC LIMIT 1""",
            (_scope(media, target), operation),
        ).fetchone()
    if row:
        return row[0], json.loads(row[1]), json.loads(row[2]) if row[2] else None


def active_version(db, segment, version):
    selected = _read(db, "clip_selection", segment)
    if not selected:
        return True
    return version in json.loads(selected["inputs"])


def admit(
    store,
    db,
    media,
    target,
    operation,
    *,
    origin,
    limit,
    history=0,
    change=None,
    inputs=(),
    seconds=None,
    version=None,
    manual=False,
):
    """Inside BEGIN IMMEDIATE only. Never hold a transaction during provider I/O."""
    scope = _scope(media, target)
    if not operation or type(limit) is not int or not 1 <= limit <= (3 if media == "video" else 5):
        raise AdmissionDenied("Invalid generation reservation")
    prior = db.execute(
        """SELECT seq,data FROM events WHERE kind='draw_reserved' AND key=?
        AND json_extract(data,'$.operation')=? ORDER BY seq DESC LIMIT 1""",
        (scope, operation),
    ).fetchone()
    if prior:
        value = json.loads(prior["data"])
        if value.get("change") != change or value["origin"] != origin:
            raise AdmissionDenied("Operation already bound to a different request")
        closed = _read(db, "draw_closed", str(prior["seq"]))
        if not closed or json.loads(closed["data"])["state"] != "not_submitted":
            return prior["seq"], False
        inputs = [*inputs, closed["seq"]]
    if (
        os.getenv("LONGVIDEOHARNESS_REPAIR_PAUSE") == "1"
        and not manual
        and (origin not in ("production", "generate") or history > 0)
    ):
        raise AdmissionDenied("New automatic repairs paused")
    if version is not None and not active_version(db, target, version):
        raise AdmissionDenied("Selection changed before reservation")
    current = usage(db, media, target, history=history)
    if current.pending:
        raise AdmissionDenied("Pending receipt requires reconciliation")
    frozen = _read(db, "repair_policy", "daydreaming")
    if frozen and json.loads(frozen["data"])["mode"] == "on" and media == "video" and not manual:
        # C remains advisory during the first controlled rollout.
        limit = min(2, limit)
    if current.used >= limit:
        raise AdmissionDenied("Generation budget exhausted")
    if change and change in current.changes and not manual:
        raise AdmissionDenied("Repeated intervention")
    data = dict(
        operation=operation,
        origin=origin,
        baseline=current.used,
        limit=limit,
        manual=manual,
        number=current.used + 1,
        change=change,
        seconds=seconds,
        version=version,
    )
    return _write(store, db, "draw_reserved", scope, data, list(inputs)), True


def reserve(store, *args, **kwargs):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        return admit(store, db, *args, **kwargs)


def close(store, reservation, *, state="rendered", path=None):
    """A timeout is never terminal. Only a proven pre-submit failure refunds a slot."""
    if not reservation:
        return
    if state not in ("not_submitted", "rendered", "failed"):
        raise ValueError("Unknown reservation outcome")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT kind FROM events WHERE seq=?", (reservation,)).fetchone()
        if not row or row[0] != "draw_reserved":
            raise ValueError("Not a generation reservation")
        key = str(reservation)
        result = dict(state=state, path=str(path) if path else None)
        old = _read(db, "draw_closed", key)
        if old:
            if json.loads(old["data"]) != result:
                raise ValueError("Reservation already settled")
            return old["seq"]
        return _write(store, db, "draw_closed", key, result, [reservation])


def report(store):
    counts = {}
    with store.connect() as db:
        for (scope,) in db.execute("SELECT DISTINCT key FROM events WHERE kind='draw_reserved'"):
            media, target = scope.split("/", 1)
            current = usage(db, media, target)
            counts[scope] = dict(used=current.used, pending=list(current.pending))
    return counts


def accounting(store):
    """Summarize admitted and settled jobs, not an inferred provider invoice."""
    from collections import Counter

    states, seconds, verdicts = Counter(), Counter(), Counter()
    unknown_duration = 0
    with store.connect() as db:
        db.execute("BEGIN")
        for slot, scope, raw in db.execute("SELECT seq,key,data FROM events WHERE kind='draw_reserved'"):
            data = json.loads(raw)
            closed = _read(db, "draw_closed", str(slot))
            state = json.loads(closed["data"])["state"] if closed else "pending"
            media = scope.split("/", 1)[0]
            states[media + "/" + state] += 1
            if media == "video" and state != "not_submitted":
                duration = data.get("seconds")
                if type(duration) in (int, float) and duration > 0:
                    seconds[state] += duration
                else:
                    unknown_duration += 1
        for (data,) in db.execute("SELECT data FROM events WHERE kind='best3_video_rank'"):
            item = json.loads(data)
            verdicts[item.get("verification", {}).get("outcome", "legacy")] += 1
        calls = dict(
            db.execute(
                """SELECT json_extract(data,'$.stage'),count(*) FROM events
                                   WHERE kind='repair_model_call' GROUP BY 1"""
            ).fetchall()
        )
    return dict(
        targets=report(store),
        jobs=dict(states),
        requested_video_seconds=dict(seconds),
        missing_duration=unknown_duration,
        measured_review_calls=calls,
        comparisons=dict(verdicts),
        billed_cost=None,
    )


def policy(store):
    seq = store.latest("repair_policy", "daydreaming")
    return store.get(seq)["data"]["mode"] if seq else "off"
