"""Connect the durable schedule to the two existing result stores."""

import hashlib
import json
import logging
import time
from statistics import median
from uuid import UUID, uuid4

from fastapi import HTTPException

import library_runs as runs
from docking import JOBS, state
from evaluation_worker import ProcessTree
from execution_settings import Usage, available
from runtime_paths import DATA

log = logging.getLogger(__name__)


def read_job(job, name="request"):
    return json.loads((JOBS / job / (name + ".json")).read_text())


def timing_key(req):
    return hashlib.sha256(json.dumps(req, sort_keys=True).encode()).hexdigest()


class ExecutionService:
    def __init__(self, queue):
        self.queue = queue
        self.tree = ProcessTree()
        self.usage = Usage()
        self.times = {}
        self.completed = 0
        self.last_tab_closed = None
        self.tabs = set()
        self.shutdown_requested = False
        self.checkpointed = None
        self.exit_callback = None
        self.generate_report = None
        self.reporting = None

    def connect_tab(self, tab, registering=False):
        with self.queue.lock:
            self.tabs.add(tab)
            if registering:
                # Do not auto-exit between targets while the next one is validated.
                self.queue.registrations.add(tab)
            self.last_tab_closed = None

    def disconnect_tab(self, tab):
        with self.queue.lock:
            self.tabs.discard(tab)
            self.queue.registrations.discard(tab)
            if not self.tabs:
                self.last_tab_closed = time.monotonic()

    def policy(self):
        q = self.queue
        if not q.snapshot():
            return
        if (
            not q.paused
            and q.preferences.mode == "normal"
            and not self.tabs
            and self.last_tab_closed is not None
            and time.monotonic() - self.last_tab_closed >= 30
        ):
            q.pause("마지막 탭을 닫아 일시 중단했습니다")
        if q.active and not q.preferences.allowed():
            ticket = q.ticket(*q.active)
            if self.checkpointed != ticket:
                q._checkpoint()
                self.checkpointed = ticket

    def exit_when_done(self):
        self.shutdown_requested = True
        self.exit_callback()

    def start(self, dispatch_job, dispatch_panel):
        q = self.queue
        entries = q.open(DATA / "queue.sqlite")
        q.tick = self.policy
        q.on_idle = self.exit_when_done if self.exit_callback else None
        q.checkpoint = self.checkpoint
        q.before = self.prepare
        q.after = self.finish
        self.tree = ProcessTree()
        with q.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS timings(job TEXT PRIMARY KEY, conditions TEXT, seconds REAL)"
            )
            for key, seconds in db.execute(
                "SELECT conditions,seconds FROM timings ORDER BY rowid"
            ):
                self.times.setdefault(key, []).append(seconds)
        with q.lock:
            for kind, job, _ in entries:
                try:
                    if UUID(job).hex != job:
                        raise ValueError("Invalid job ID")
                    if kind == "library":
                        data = runs.getjob(job)
                        if data["status"] != "paused" or data["stop"] == 1:
                            continue
                        self.requeue(job)
                        dispatch_panel(job, restore=True)
                    elif kind == "workbench":
                        folder = JOBS / job
                        status = read_job(job, "state")["status"]
                        if status not in ("queued", "running"):
                            continue
                        if (folder / "cancel").exists():
                            state(folder, "cancelled", "중단 요청으로 취소됨")
                            continue
                        if status == "running":
                            archive = folder / ("interrupted-" + uuid4().hex[:8])
                            archive.mkdir()
                            for file in folder.iterdir():
                                if file.name not in (
                                    "request.json",
                                    "state.json",
                                ) and not file.name.startswith("interrupted-"):
                                    file.rename(archive / file.name)
                            state(
                                folder, "queued", "복원됨 · 같은 입력으로 처음부터 계산"
                            )
                        dispatch_job(folder, read_job(job)["mode"], restore=True)
                except (KeyError, ValueError, FileNotFoundError):
                    log.exception("Cannot restore incomplete job record")
            for file in JOBS.glob("*/state.json"):
                if not q.ticket("workbench", file.parent.name):
                    try:
                        if json.loads(file.read_text())["status"] in (
                            "queued",
                            "running",
                        ):
                            state(
                                file.parent,
                                "failed",
                                "실행 중단",
                                error="서버가 중단되었습니다. 연구노트에서 다시 실행하세요.",
                            )
                    except (ValueError, KeyError):
                        log.warning("Unreadable state: %s", file.parent.name)
            q.finish_restore()

    def stop(self):
        self.queue.shutdown(wait=False, drain=False)
        self.tree.stop()
        self.queue.shutdown(drain=False)

    def report(self, kind, job):
        if (
            self.generate_report
            and self.queue.preferences.auto_report
            and not self.tree.stopped
        ):
            self.reporting = (kind, job)
            try:
                self.generate_report(kind, job)
            finally:
                self.reporting = None

    def workbench(self, folder, mode):
        self.tree.run(
            "workbench",
            folder.name,
            folder / "worker.log",
            timeout=1550 if mode == "manual" else None,
        )
        if read_job(folder.name, "state")["status"] == "complete":
            self.report("workbench", folder.name)

    def panel(self, job):
        self.tree.run("library", job, runs.RUNS / (job + ".log"))
        if runs.getjob(job)["status"] == "complete":
            self.report("library", job)

    def prepare(self, kind, job):
        """Freeze CPU at first dispatch. Never change an existing panel context."""
        cpu = self.queue.preferences.threads()
        if kind == "workbench":
            folder = JOBS / job
            req = read_job(job)
            if req.get("cpu") != cpu:
                temp = folder / "request.tmp"
                temp.write_text(json.dumps(dict(req, cpu=cpu)))
                temp.replace(folder / "request.json")
            return True
        record = runs.getjob(job)
        req = json.loads(record["request"])
        if req.get("cpu", 2) == cpu:
            return True
        if record["context"] or "cpu" not in req or runs.done_rows(job):
            if req.get("cpu", 2) > cpu:
                self.queue.pause(
                    f"기존 계산에 CPU {req.get('cpu', 2)}개가 필요합니다. 한도를 높이거나 대기를 취소하세요"
                )
                return False
            return True
        if req.get("engine") != runs.engine_signature(req.get("cpu")):
            raise ValueError("접수 후 계산 환경이 변경되었습니다.")
        req.update(cpu=cpu, engine=runs.engine_signature(cpu))
        if (
            req["strategy"] == "hierarchy"
            and len(runs.members(req)) > 500
            and not runs.validated(req)
        ):
            raise ValueError(
                "변경한 CPU 조건에서는 중규모 계층 탐색 검증이 필요합니다."
            )
        with runs.database() as db:
            db.execute(
                "UPDATE runs SET request=? WHERE id=?",
                (json.dumps(req, sort_keys=True), job),
            )
        return True

    @staticmethod
    def requeue(job):
        with runs.database() as db:
            db.execute(
                "UPDATE runs SET status='queued',stop=0,step='재개 대기' WHERE id=?",
                (job,),
            )

    @staticmethod
    def checkpoint(kind, job):
        # stop=1 is an individual pause, stop=2 retains this slot for the whole queue.
        if kind == "library":
            with runs.database() as db:
                db.execute(
                    "UPDATE runs SET stop=2 WHERE id=? AND stop=0 AND status IN ('running','queued')",
                    (job,),
                )

    def finish(self, kind, job, started, error):
        message = str(error or "작업이 예기치 않게 끝났습니다.")[:500]
        if kind == "library":
            row = runs.getjob(job)
            if row["status"] == "complete":
                self.completed += 1
            if row["status"] == "paused" and row["stop"] == 2:
                self.requeue(job)
                return True
            if row["status"] in ("queued", "running"):
                runs.transition(job, "failed", message)
        else:
            status = read_job(job, "state")["status"]
            if status in ("queued", "running"):
                state(JOBS / job, "failed", "실행 실패", error=message)
            elif status == "complete":
                self.completed += 1
                seconds = max(0, time.time() - started)
                key = timing_key(read_job(job))
                with self.queue.db() as db:
                    db.execute(
                        "INSERT OR REPLACE INTO timings VALUES(?,?,?)",
                        (job, key, seconds),
                    )
                self.times.setdefault(key, []).append(seconds)
        return False

    def estimate_job(self, req, started):
        samples = self.times.get(timing_key(req))
        if samples:
            left = median(samples[-20:]) - (time.time() - started if started else 0)
            if left > 0:
                return left

    def settings(self):
        prefs = self.queue.preferences
        count = available()
        return {
            "preferences": prefs.model_dump(),
            "available": count,
            "threads": prefs.threads(count),
        }

    def cancel(self, ticket):
        with self.queue.lock:
            for kind, job, active, current in self.queue.snapshot():
                if current != ticket or active:
                    continue
                self.cancel_one(kind, job, ticket)
                return True
        return False

    def cancel_one(self, kind, job, ticket):
        with self.queue.lock:
            if self.queue.ticket(kind, job) != ticket or self.queue.active == (
                kind,
                job,
            ):
                raise HTTPException(
                    409, "작업 상태가 바뀌어 대기 취소를 적용하지 않았습니다."
                )
            if kind == "library":
                runs.transition(job, "cancelled", "대기 취소됨 · 다시 등록 가능")
            else:
                state(JOBS / job, "cancelled", "대기 취소됨")
            self.queue.cancel_waiting(kind, job, ticket)
