"""Optional longvideoharness integration for the production workflow."""
import logging
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from uuid import uuid4

_receipt = ContextVar("longvideoharness_receipt", default=None)
log = logging.getLogger(__name__)


def adapter_for(data):
    root = os.getenv("LONGVIDEOHARNESS_ROOT")
    if not root:
        return None
    from longvideoharness import Harness
    from longvideoharness.adapters.videoclaw import VideoClaw
    sid = str(data["session_id"])
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}",sid):
        raise ValueError("Invalid harness session ID")
    return VideoClaw(Harness(Path(root).resolve()/sid), Path.cwd())


def receipt_listener():
    return _receipt.get()


class TracedClient:
    """One wrapper per segment. Doctor retries call generate_video a second time."""
    def __init__(self, client, adapter, segment_id, parents):
        self.client = client
        self.adapter = adapter
        self.segment_id = segment_id
        self.parents = parents
        self.success = None

    def generate_video(self, **kwargs):
        from longvideoharness.adapters.videoclaw import schedule
        store = self.adapter.store
        key = self.segment_id+"/"+uuid4().hex
        attempt = store.record("video_attempt",key,kwargs,inputs=self.parents)
        accepted = []
        def receipt(task_id):
            # Exceptions here must never trigger a second paid submission.
            try:
                accepted.append(store.record("video_accepted",key,dict(task_id=task_id),inputs=[attempt]))
                schedule(store)
            except Exception:
                log.exception("Could not trace accepted video task %s", task_id)
        token = _receipt.set(receipt)
        try:
            result = self.client.generate_video(**kwargs)
        except Exception as exc:
            store.record("video_error",key,dict(error_type=type(exc).__name__),inputs=accepted or [attempt])
            raise
        finally:
            _receipt.reset(token)
        self.success = accepted or [attempt]
        return result
