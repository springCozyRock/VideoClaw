"""Durable handoff between a segment render and a paid provider task."""
import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from tempfile import NamedTemporaryFile

_active = ContextVar("video_submission", default=None)


class SubmissionUncertain(RuntimeError):
    """A task may already be running. Never submit a replacement automatically."""


def current():
    return _active.get()


def submit_once(submit, *, prompt):
    journal = current()
    if journal:
        journal.start(prompt)
    try:
        return submit()
    except Exception as exc:
        raise SubmissionUncertain("Video submission receipt unknown; check provider task history") from exc


def wait_for_accepted(client, task_id, save_path):
    from core.harness_hooks import receipt_listener
    if current():
        current().save(state="accepted", task_id=task_id)
    try:
        listener = receipt_listener()
        if listener:
            listener(task_id)
        return client.resume_video(task_id, save_path)
    except Exception as exc:
        raise SubmissionUncertain(f"Accepted video task {task_id} needs recovery") from exc


class Submission:
    def __init__(self, marker, destination):
        self.marker = marker
        self.trace = {}
        self.entry = dict(path=str(destination))
        if marker.exists():
            raw = marker.read_text()
            try:
                self.entry = json.loads(raw)
            except ValueError:
                self.entry = dict(path=raw.strip(), state="unknown")
            if not isinstance(self.entry, dict) or not self.entry.get("path"):
                raise SubmissionUncertain(f"Invalid video receipt: {marker}")

    def save(self, **fields):
        self.entry.update(fields)
        with NamedTemporaryFile("w", dir=self.marker.parent, delete=False) as tmp:
            json.dump(self.entry, tmp, ensure_ascii=False)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, self.marker)

    def start(self, prompt):
        if self.marker.exists():
            raise SubmissionUncertain(f"Unresolved video submission: {self.marker}")
        self.save(state="submitting", prompt=prompt, **self.trace)

    @contextmanager
    def active(self):
        token = _active.set(self)
        try:
            yield
        finally:
            _active.reset(token)

    def recover_legacy(self, store):
        if self.entry.get("state") != "unknown" or not store:
            return
        with store.connect() as db:
            row = db.execute("""SELECT a.seq, r.data, a.data FROM events a
                JOIN events r ON r.kind='video_accepted' AND r.key=a.key
                WHERE a.kind='video_attempt' AND json_extract(a.data,'$.save_path')=?
                ORDER BY r.seq DESC LIMIT 2""", (self.entry["path"],)).fetchall()
        if len(row) == 1:
            attempt, accepted, request = row[0]
            self.save(state="accepted", task_id=json.loads(accepted)["task_id"],
                      prompt=json.loads(request)["prompt"], attempt=attempt, store=str(store.path))

    def run(self, raw_client, generate, model):
        state = self.entry.get("state")
        path = self.entry["path"]
        if state == "rendered" and Path(path).is_file():
            return self.entry["prompt"], self.entry.get("rewrite")
        if self.entry.get("task_id"):
            if "seedance" in model.lower():
                provider = raw_client.seedance_client
            elif "kling" in model.lower():
                provider = raw_client.kling_client
            else:
                provider = raw_client.Dashscope_client
            try:
                provider.resume_video(self.entry["task_id"], path)
            except Exception as exc:
                raise SubmissionUncertain(f"Accepted video task {self.entry['task_id']} needs recovery") from exc
            used, rewrite = self.entry["prompt"], self.entry.get("rewrite")
        elif state:
            raise SubmissionUncertain(f"Video needs receipt reconciliation: {self.marker}")
        else:
            with self.active():
                used, _, rewrite = generate(path)
        self.save(state="rendered", prompt=used, rewrite=rewrite)
        return used, rewrite
