"""Connect the durable schedule to the two existing result stores."""

import hashlib
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from statistics import median
from uuid import UUID, uuid4

from fastapi import HTTPException

import library_runs as runs
import panel_parallel as parallel
from docking import JOBS, read_input, read_state, state
from evaluation_worker import ProcessTree, StartupTimeout
from execution_settings import Usage, available
from runtime_paths import DATA

log = logging.getLogger(__name__)


def read_job(job, name="request"):
    path = JOBS / job / (name + ".json")
    if name == "state":
        return read_state(path)
    result = path.parent / "result.json"
    if name == "request" and result.is_file():
        return read_input(path.parent, json.loads(result.read_text()))
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("워크벤치 작업 정보를 읽을 수 없습니다.")
    return data


def timing_key(req):
    # Older observations include synchronous report rendering. Leave those
    # records intact but never combine them with compute-only observations.
    payload = json.dumps(["compute-only-v1", req], sort_keys=True).encode()
    return hashlib.sha256(payload).hexdigest()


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
        self.report_tree = ProcessTree()
        self.report_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reports")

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
        if self.report_tree.stopped:
            self.report_tree = ProcessTree()
            self.report_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reports")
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
                        if data["status"] in ("complete", "cancelled", "failed"):
                            continue
                        if data["status"] not in ("paused", "running", "queued"):
                            raise RuntimeError(f"패널 상태를 확인할 수 없습니다. {job}")
                        with (runs.RUNS / (job + ".lock")).open("a") as handle:
                            try:
                                runs.acquire(handle, wait=False)
                            except BlockingIOError as exc:
                                # Never replace the journal while another worker owns the panel.
                                raise RuntimeError(
                                    f"다른 창에서 패널을 계산 중입니다. 종료 후 다시 열어 주세요. {job}"
                                ) from exc
                            if data["stop"] == 1:
                                runs.transition(job, "paused", "완료분에서 재개 가능")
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
                except (KeyError, ValueError, TypeError, FileNotFoundError):
                    log.exception("Cannot restore incomplete job record")
            for file in JOBS.glob("*/state.json"):
                if not q.ticket("workbench", file.parent.name):
                    try:
                        if read_state(file)["status"] in (
                            "queued",
                            "running",
                        ):
                            state(
                                file.parent,
                                "failed",
                                "실행 중단",
                                error="서버가 중단되었습니다. 연구노트에서 다시 실행하세요.",
                            )
                    except (ValueError, KeyError, TypeError):
                        log.warning("Unreadable state: %s", file.parent.name)
            q.finish_restore()

    def stop(self):
        self.queue.shutdown(wait=False, drain=False)
        self.tree.stop()
        self.report_tree.stop()
        self.report_pool.shutdown(wait=True, cancel_futures=True)
        self.queue.shutdown(drain=False)

    def report(self, kind, job):
        if (
            self.generate_report
            and self.queue.preferences.auto_report
            and not self.tree.stopped
        ):
            try:
                return self.generate_report(kind, job)
            except Exception:
                log.exception("Unable to schedule report for %s/%s", kind, job)

    def workbench(self, folder, mode):
        self.tree.run(
            "workbench",
            folder.name,
            folder / "worker.log",
            timeout=1550 if mode == "manual" else None,
        )

    def panel(self, job):
        self.tree.run("library", job, runs.RUNS / (job + ".log"))

    def prepare(self, kind, job):
        """Freeze CPU at first dispatch. Never change an existing panel context."""
        cpu = self.queue.preferences.threads()
        if kind == "workbench":
            folder = JOBS / job
            req = read_job(job)
            if read_job(job, "state")["status"] != "queued" or not req.get("accession"):
                raise ValueError("실행할 작업의 입력 또는 상태를 확인할 수 없습니다.")
            if req.get("cpu") != cpu:
                temp = folder / "request.tmp"
                temp.write_text(json.dumps(dict(req, cpu=cpu)))
                temp.replace(folder / "request.json")
            return True
        record = runs.getjob(job)
        req = json.loads(record["request"])
        if not isinstance(req, dict) or not req.get("accession"):
            raise ValueError("저장된 패널 입력을 확인할 수 없습니다.")
        parallel.check(req)
        if runs.cpu_frozen(record, req):
            if parallel.needed(req) > cpu:
                self.queue.pause(
                    f"기존 계산에 CPU {parallel.needed(req)}개가 필요합니다. 한도를 높이거나 대기를 취소하세요"
                )
                return False
            return True
        if req.get("engine") != runs.engine_signature(req.get("cpu")):
            raise ValueError("접수 후 계산 환경이 변경되었습니다.")
        if "execution" in req:
            count = len(runs.members(req))
            if req["strategy"] != "full":
                count = min(count, req["budget"])
            parallel.assign(req, self.queue.preferences, count)
        else:
            req["cpu"] = cpu
        req["engine"] = runs.engine_signature(req["cpu"])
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
        if isinstance(error, StartupTimeout) and len(self.queue.snapshot()) > 1:
            self.queue.pause("시작 지연으로 다음 작업을 보류했습니다")
        if kind == "library":
            try:
                row = runs.getjob(job)
            except KeyError:
                log.exception("Missing panel record %s", job)
                return False
            if row["status"] == "complete":
                self.completed += 1
                self.report(kind, job)
            if row["status"] == "paused" and row["stop"] == 2:
                self.requeue(job)
                return True
            if row["status"] in ("queued", "running"):
                runs.transition(job, "failed", message)
        else:
            try:
                status = read_job(job, "state")["status"]
            except (FileNotFoundError, ValueError, KeyError):
                # Preserve unreadable files for inspection and release only this slot.
                log.exception("Cannot finalize invalid workbench record %s", job)
                return False
            if status in ("queued", "running"):
                state(JOBS / job, "failed", "실행 실패", error=message)
            elif status == "complete":
                self.completed += 1
                seconds = max(0, time.time() - started)
                try:
                    key = timing_key(read_job(job))
                except (FileNotFoundError, ValueError):
                    log.exception("Cannot record timing for job %s", job)
                    return False
                with self.queue.db() as db:
                    db.execute(
                        "INSERT OR REPLACE INTO timings VALUES(?,?,?)",
                        (job, key, seconds),
                    )
                self.times.setdefault(key, []).append(seconds)
                self.report(kind, job)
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
                try:
                    read_job(job, "state")["status"]
                except (KeyError, ValueError, FileNotFoundError):
                    # An unreadable state has no valid status to update. Keep the
                    # source file untouched and cancel the journal entry by ticket.
                    log.warning("Cancelling entry with unreadable state %s", job)
                else:
                    state(JOBS / job, "cancelled", "대기 취소됨")
            self.queue.cancel_waiting(kind, job, ticket)
