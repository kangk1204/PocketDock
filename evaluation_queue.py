"""FIFO view of the single executor shared by workbench and library jobs."""

from concurrent.futures import ThreadPoolExecutor
from threading import RLock


class EvaluationQueue:
    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=1)
        self._lock = RLock()
        self._tasks = {}

    def submit(self, kind, job, fn, *args):
        key = (kind, job)
        with self._lock:
            previous = self._tasks.get(key)
            if previous and not previous.done():
                raise RuntimeError("Evaluation is already scheduled")
            task = self._pool.submit(fn, *args)
            self._tasks[key] = task

        def remove(done):
            with self._lock:
                if self._tasks.get(key) is done:
                    del self._tasks[key]

        task.add_done_callback(remove)
        return task

    def snapshot(self):
        with self._lock:
            return [(kind, job, task.running()) for (kind, job), task in self._tasks.items()
                    if not task.done()]

    def cancel_waiting(self, kind, job):
        with self._lock:
            task = self._tasks.get((kind, job))
        return task is not None and task.cancel()

    def shutdown(self, wait=True):
        self._pool.shutdown(wait=wait)
