"""FIFO view of the single executor shared by workbench and library jobs."""

from concurrent.futures import ThreadPoolExecutor
from threading import RLock
from uuid import uuid4


class EvaluationQueue:
    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=1)
        self._lock = RLock()
        self._tasks = {}

    def submit(self, kind, job, fn, *args):
        key = (kind, job)
        with self._lock:
            previous = self._tasks.get(key)
            if previous and not previous[1].done():
                raise RuntimeError("Evaluation is already scheduled")
            task = self._pool.submit(fn, *args)
            self._tasks[key] = (uuid4().hex, task)

        def remove(done):
            with self._lock:
                entry = self._tasks.get(key)
                if entry and entry[1] is done:
                    del self._tasks[key]

        task.add_done_callback(remove)
        return task

    def snapshot(self):
        with self._lock:
            return [(kind, job, task.running(), ticket)
                    for (kind, job), (ticket, task) in self._tasks.items()
                    if not task.done()]

    def ticket(self, kind, job):
        with self._lock:
            entry = self._tasks.get((kind, job))
            return entry[0] if entry else None

    def cancel_waiting(self, kind, job, ticket=None):
        # A delayed request must never cancel a later resumption of the same run.
        with self._lock:
            entry = self._tasks.get((kind, job))
            if not entry or (ticket is not None and entry[0] != ticket):
                return False
            task = entry[1]
        # Future.cancel atomically refuses running work. Callbacks can acquire other locks.
        return task.cancel()

    def shutdown(self, wait=True):
        self._pool.shutdown(wait=wait)
