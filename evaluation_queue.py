"""One dispatcher. Only the selected job is started, never the entire backlog."""

import logging
import sqlite3
import time
from concurrent.futures import Future
from contextlib import closing, contextmanager
from dataclasses import dataclass
from threading import Condition, RLock, Thread
from uuid import uuid4

from execution_settings import Preferences
from evaluation_worker import STARTUP_LIMIT

log = logging.getLogger(__name__)


def startup_progress(started, now):
    """The dispatcher owns the slot, but the engine has not started the job."""
    elapsed = max(0, int(now - started)) if started else 0
    return dict(starting=True, startup_seconds=elapsed, startup_limit=STARTUP_LIMIT,
                step="계산 도구 불러오는 중" if elapsed < 20 else "계산 도구 시작 지연")


@dataclass
class Entry:
    ticket: str
    future: Future
    fn: object
    args: tuple
    started: float = 0


class EvaluationQueue:
    def __init__(self):
        self.lock = RLock()
        self._signal = Condition(self.lock)
        self._tasks = {}
        self._thread = None
        self._watcher = None
        self._path = None
        self._closing = False
        self._drain = False
        self.preferences = Preferences()
        self.paused = ""
        self.active = None
        self.revision = uuid4().hex
        self.before = self.checkpoint = self.after = self.on_idle = self.tick = None
        self._armed = False
        self.registrations = set()

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self._path, timeout=5)) as db, db:
            yield db

    def open(self, path):
        """The server holds the data-directory lock. Restore only journaled entries."""
        self._path = path
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS schedule(kind TEXT, job TEXT, ticket TEXT UNIQUE,
                    PRIMARY KEY(kind,job));
                CREATE TABLE IF NOT EXISTS templates(id TEXT PRIMARY KEY, name TEXT UNIQUE, kind TEXT, request TEXT);
                CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY, payload TEXT);
            """)
            row = db.execute("SELECT payload FROM settings WHERE id=1").fetchone()
            if row:
                self.preferences = Preferences.model_validate_json(row[0])
            entries = db.execute(
                "SELECT kind,job,ticket FROM schedule ORDER BY rowid"
            ).fetchall()
        self.paused = "복원된 대기열" if entries else ""
        return entries

    def _persist(self):
        if self._path:
            with self.db() as db:
                db.execute("DELETE FROM schedule")
                db.executemany(
                    "INSERT INTO schedule VALUES(?,?,?)",
                    [(k, j, e.ticket) for (k, j), e in self._tasks.items()],
                )
        self._changed()

    def _changed(self):
        self.revision = uuid4().hex
        self._signal.notify_all()

    def configure(self, prefs):
        with self.lock:
            if self._path:
                with self.db() as db:
                    db.execute(
                        "INSERT OR REPLACE INTO settings VALUES(1,?)",
                        (prefs.model_dump_json(),),
                    )
            self.preferences = prefs
            if not prefs.allowed():
                self._checkpoint()
            self._changed()

    def _checkpoint(self):
        if self.active and self.checkpoint:
            self.checkpoint(*self.active)

    def pause(self, reason="사용자 요청"):
        with self.lock:
            self.paused = reason
            self._checkpoint()
            self._changed()

    def resume(self):
        with self.lock:
            self.paused = ""
            self._changed()

    def start(self):
        with self.lock:
            if self.tick and not self._watcher:
                watcher = Thread(
                    target=self._monitor, name="execution-policy", daemon=True
                )
                watcher.start()
                self._watcher = watcher
            if not self._thread:
                thread = Thread(
                    target=self._loop, name="evaluation-dispatch", daemon=True
                )
                thread.start()
                self._thread = thread

    def _monitor(self):
        # The dispatcher is blocked while the child is calculating a panel.
        with self.lock:
            while not self._closing:
                self._apply_policy()
                self._signal.wait(timeout=1)

    def _apply_policy(self):
        try:
            self.tick()
        except Exception:
            log.exception("Unable to apply execution policy")
            self.paused = "실행 설정 적용 실패 · 저장 공간과 실행 로그를 확인하세요"
            self._changed()

    def submit(self, kind, job, fn, *args, restore=False):
        key = (kind, job)
        with self.lock:
            if self._closing or key in self._tasks:
                raise RuntimeError("Server closing or evaluation already scheduled")
            future = Future()
            self._tasks[key] = Entry(uuid4().hex, future, fn, args)

            def remove_cancelled(done):
                if done.cancelled():
                    with self.lock:
                        if key in self._tasks and self._tasks[key].future is done:
                            del self._tasks[key]
                            self._persist()

            future.add_done_callback(remove_cancelled)
            if not restore:
                try:
                    # Neither new thread can see this entry until we release the lock.
                    self.start()
                    self._persist()
                except Exception:
                    del self._tasks[key]
                    raise
            return future

    def finish_restore(self):
        with self.lock:
            if not self._tasks:
                self.paused = ""
            self.start()
            self._persist()

    def _loop(self):
        while True:
            with self.lock:
                if self._closing and not (self._drain and self._tasks):
                    return
                if self.tick and not self.paused:
                    self._apply_policy()
                if not self._tasks or self.paused or not self.preferences.allowed():
                    if self._closing:
                        return
                    if not self._tasks and self._armed and not self.registrations:
                        self._armed = False
                        if (
                            self.on_idle
                            and self.preferences.auto_exit
                            and not self.paused
                        ):
                            self._closing = True
                            self.on_idle()
                            return
                    self._signal.wait(timeout=1)
                    continue
                key = next(iter(self._tasks))
                entry = self._tasks[key]
                error = None
                try:
                    if self.before and not self.before(*key):
                        continue
                except Exception as exc:  # noqa: BLE001 - record validation failures per job
                    error = exc
                if (
                    not entry.future.running()
                    and not entry.future.set_running_or_notify_cancel()
                ):
                    del self._tasks[key]
                    self._persist()
                    continue
                self.active = key
                self._armed = True
                entry.started = time.time()
                self._changed()
            try:
                if not error:
                    entry.fn(*entry.args)
            except Exception as exc:
                error = exc
                log.exception("Worker failed")
            with self.lock:
                self.active = None
                if self._closing and not self._drain:
                    return  # retain the journal until terminal-state reconciliation
                try:
                    if self.after and self.after(*key, entry.started, error):
                        # Return a globally paused panel to the front with a fresh ticket.
                        entry.ticket = uuid4().hex
                        entry.started = 0
                    else:
                        del self._tasks[key]
                        if error:
                            entry.future.set_exception(error)
                        else:
                            entry.future.set_result(None)
                    self._persist()
                except Exception:
                    log.exception("Unable to finalize evaluation")
                    self.paused = "저장 오류 · 저장 공간 확인 후 앱을 다시 여세요"
                    self._closing = True
                    return

    def snapshot(self):
        with self.lock:
            return [
                (k, j, (k, j) == self.active, e.ticket)
                for (k, j), e in self._tasks.items()
                if not e.future.done()
            ]

    def started(self, key):
        with self.lock:
            entry = self._tasks.get(key)
            return entry.started if entry else 0

    def ticket(self, kind, job):
        with self.lock:
            entry = self._tasks.get((kind, job))
            return entry.ticket if entry else None

    def describe_dispatch(self, kind, job, data):
        """Only a waiting entry can offer its cancellation ticket to the UI."""
        if data["status"] != "queued":
            return
        with self.lock:
            if self.active == (kind, job):
                data.update(status="running", **startup_progress(self.started(self.active), time.time()))
            else:
                data["ticket"] = self.ticket(kind, job)

    def reorder(self, tickets, revision):
        with self.lock:
            mapping = {v.ticket: k for k, v in self._tasks.items() if k != self.active}
            if (
                revision != self.revision
                or len(mapping) != len(tickets)
                or set(tickets) != mapping.keys()
            ):
                return False
            previous = self._tasks
            order = ([self.active] if self.active else []) + [
                mapping[t] for t in tickets
            ]
            self._tasks = {key: previous[key] for key in order}
            try:
                self._persist()
            except Exception:
                self._tasks = previous
                raise
            return True

    def cancel_waiting(self, kind, job, ticket=None):
        with self.lock:
            key = (kind, job)
            entry = self._tasks.get(key)
            if (
                not entry
                or key == self.active
                or (ticket is not None and entry.ticket != ticket)
            ):
                return False
            del self._tasks[key]
            try:
                self._persist()
            finally:
                # One completion future owns the slot across all pause cycles.
                if entry.future.running():
                    entry.future.set_result(None)
                else:
                    entry.future.cancel()
            return True

    def shutdown(self, wait=True, *, drain=True):
        with self.lock:
            self._closing = True
            self._drain = drain and not self.paused and self.preferences.allowed()
            self._signal.notify_all()
        if wait and self._thread:
            self._thread.join()
        if wait and self._watcher:
            self._watcher.join()
