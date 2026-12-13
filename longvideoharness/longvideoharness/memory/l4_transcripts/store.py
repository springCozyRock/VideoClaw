"""One database per run. Sequence numbers identify immutable event versions."""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def unpack(row):
    result = dict(row)
    for key in ("data", "inputs", "entities", "position"):
        result[key] = json.loads(result[key])
    return result


class Transcripts:
    def __init__(self, directory):
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / "events.sqlite"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL,
                    time TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    data TEXT NOT NULL, inputs TEXT NOT NULL,
                    entities TEXT NOT NULL, position TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS versions ON events(kind,key,seq);
                CREATE TABLE IF NOT EXISTS prepared (
                    seq INTEGER PRIMARY KEY, note TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS progress (
                    id INTEGER PRIMARY KEY CHECK(id=1), cursor INTEGER NOT NULL);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def record(self, kind, key, data, *, inputs=(), entities=(), position=()):
        """Consecutive identical versions of a logical object are idempotent."""
        if not kind or not key:
            raise ValueError("kind and key are required")
        inputs = list(inputs)
        payload = tuple(map(encode, (data, inputs, sorted(set(entities)), list(position))))
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._insert(db, kind, key, payload, inputs)

    @staticmethod
    def _insert(db, kind, key, payload, inputs):
        row = db.execute("SELECT * FROM events WHERE kind=? AND key=? ORDER BY seq DESC LIMIT 1",
                         (kind, key)).fetchone()
        if row and tuple(row[k] for k in ("data", "inputs", "entities", "position")) == payload:
            return row["seq"]
        for seq in set(inputs):
            if not db.execute("SELECT 1 FROM events WHERE seq=?", (seq,)).fetchone():
                raise ValueError(f"Missing upstream event {seq}")
        return db.execute("INSERT INTO events(kind,key,data,inputs,entities,position) VALUES(?,?,?,?,?,?)",
                          (kind, key, *payload)).lastrowid

    def get(self, seq):
        with self.connect() as db:
            row = db.execute("SELECT * FROM events WHERE seq=?", (seq,)).fetchone()
            if row is None:
                raise KeyError(seq)
            return unpack(row)

    def latest(self, kind, key):
        with self.connect() as db:
            row = db.execute("SELECT max(seq) FROM events WHERE kind=? AND key=?", (kind, key)).fetchone()
            return row[0]
