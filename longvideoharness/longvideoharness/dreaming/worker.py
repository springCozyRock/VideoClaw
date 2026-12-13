"""Single incremental worker. Requests arriving mid-batch cause another drain."""
from concurrent.futures import ThreadPoolExecutor
import logging
import threading

log = logging.getLogger(__name__)
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="longvideoharness")
_lock = threading.Lock()
_pending = {}


def schedule(store):
    # Coalesce receipts for the same run, including arrivals during a batch.
    with _lock:
        if store.path in _pending:
            _pending[store.path] = True
            return
        _pending[store.path] = False
    def run():
        try:
            while True:
                result = store.dream()
                with _lock:
                    if result["processed"] < 64 and not _pending[store.path]:
                        del _pending[store.path]
                        return
                    _pending[store.path] = False
        except Exception:
            with _lock:
                _pending.pop(store.path, None)
            log.exception("Background memory preparation failed")
    return _worker.submit(run)
