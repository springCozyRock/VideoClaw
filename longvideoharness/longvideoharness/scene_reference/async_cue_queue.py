"""Run versioned checks at artifact readiness and join just the consumed version."""
from concurrent.futures import Future, ThreadPoolExecutor
import fcntl
from threading import Lock
from time import monotonic

from longvideoharness.scene_reference.adaptive_reference_policy import fingerprint

_workers = ThreadPoolExecutor(max_workers=3, thread_name_prefix="cue-ahead")
_guard = Lock()
_active = {}


def cue(store, kind, inputs, run):
    key = kind + "-" + fingerprint(inputs)
    token = (str(store.path.resolve()), key)
    ready = store.record("cue_artifact_ready", key, inputs)
    def check():
        directory = store.path.parent / "cue-locks"
        directory.mkdir(exist_ok=True)
        with (directory / key).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = store.latest("cue_finished", key)
            if result:
                return result
            start = store.record("cue_started", key, {}, inputs=[ready])
            try:
                value = run(key)
            except Exception as exc:
                store.record("cue_error", key, {"type":type(exc).__name__}, inputs=[start])
                raise
            return store.record("cue_finished", key, value, inputs=[start])

    with _guard:
        entry = _active.get(token)
        if entry is None:
            future = Future()
            claim = Lock()
            def execute():
                if not claim.acquire(blocking=False):
                    return
                try:
                    future.set_result(check())
                except BaseException as exc:
                    future.set_exception(exc)
                finally:
                    with _guard:
                        _active.pop(token,None)
            entry = (key,future,execute)
            _active[token] = entry
            _workers.submit(execute)
    return entry


def consume(store, ticket, segment):
    key, future, execute = ticket
    start = monotonic()
    # Claim a queued dependency immediately when its consumer becomes ready.
    execute()
    seq = future.result()
    elapsed = monotonic() - start
    store.record("cue_consumed", segment, {"cue":key, "wait_s":elapsed}, inputs=[seq])
    return store.get(seq)["data"]


def ready_version(store, ticket):
    """Return a committed verdict at the consumer's deadline, including an interim best."""
    if not ticket:
        return None
    key = ticket[0]
    seq = store.latest("cue_finished",key) or store.latest("cue_best",key)
    return store.get(seq) if seq else None


def ready_value(store, ticket, consumer):
    event = ready_version(store,ticket)
    store.record("cue_consumed",consumer,dict(cue=ticket[0],wait_s=0.0,
                 status="ready" if event else "baseline_at_deadline"),inputs=[event["seq"]] if event else [])
    return event["data"] if event else {}
