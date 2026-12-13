"""Durable ordered subscriptions to the committed transcript of one session."""
import hashlib
import inspect
import sqlite3
from contextlib import closing
from threading import Event

from longvideoharness.memory.l4_transcripts.store import encode, unpack


class Subscription:
    def __init__(self, store, name, handler, kinds, start):
        if not isinstance(name, str) or not name.strip() or not callable(handler) or inspect.iscoroutinefunction(handler):
            raise ValueError("A named subscription and a synchronous event handler are required")
        if start not in ("latest", "beginning"):
            raise ValueError("start must be latest or beginning")
        if isinstance(kinds, str):
            kinds = [kinds]
        self.kinds = tuple(sorted(set(kinds)))
        if any(not isinstance(k, str) or not k for k in self.kinds):
            raise ValueError("Expected event kind names")
        self.store = store
        self.handler = handler
        folder = store.path.parent / "subscriptions"
        folder.mkdir(exist_ok=True)
        self.path = folder / (hashlib.sha256(name.encode()).hexdigest() + ".sqlite")
        # An independent SQLite transaction serializes workers for this subscriber.
        # Handlers may read or append to the main transcript while it is held.
        with closing(sqlite3.connect(self.path, timeout=20)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS checkpoint (id INTEGER PRIMARY KEY, kinds TEXT, cursor INTEGER)")
            row = db.execute("SELECT kinds FROM checkpoint WHERE id=1").fetchone()
            if row is None:
                initial = self.watermark() if start == "latest" else 0
                db.execute("INSERT INTO checkpoint VALUES(1,?,?)", (encode(self.kinds),initial))
            elif row[0] != encode(self.kinds):
                raise ValueError("A different event filter needs a different subscription name")

    def watermark(self):
        with self.store.connect() as source:
            return source.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]

    def drain(self, limit=64):
        """Deliver at most limit matching events present at entry, acknowledging each success."""
        if limit < 1:
            raise ValueError("limit must be positive")
        end = self.watermark()
        condition = ""
        if self.kinds:
            condition = " AND kind IN (" + ",".join("?" for _ in self.kinds) + ")"
        delivered = 0
        with closing(sqlite3.connect(self.path, timeout=20)) as db:
            while delivered < limit:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    cursor = db.execute("SELECT cursor FROM checkpoint WHERE id=1").fetchone()[0]
                    if cursor >= end:
                        break
                    with self.store.connect() as source:
                        row = source.execute("SELECT * FROM events WHERE seq>? AND seq<=?" + condition +
                                             " ORDER BY seq LIMIT 1", (cursor,end,*self.kinds)).fetchone()
                    if row is None:
                        db.execute("UPDATE checkpoint SET cursor=? WHERE id=1",(end,))
                        break
                    result = self.handler(unpack(row))
                    if inspect.isawaitable(result):
                        if inspect.iscoroutine(result):
                            result.close()
                        raise TypeError("Subscription handlers must complete synchronously")
                    db.execute("UPDATE checkpoint SET cursor=? WHERE id=1",(row["seq"],))
                delivered += 1
        return delivered

    def run(self, stop=None, poll_interval=0.5):
        """Follow the transcript until stopped. Handler exceptions propagate for retry."""
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        stop = stop if stop is not None else Event()
        while not stop.is_set():
            if self.drain(limit=1) == 0:
                stop.wait(poll_interval)
