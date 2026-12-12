"""Run each evaluation in a process tree owned by the local server."""

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from uuid import uuid4

from runtime_paths import DATA, ROOT, VERSION


def supervise():
    # Install containment before importing the engine or starting any children.
    if os.name == "nt":
        import win32api
        import win32job

        # The packaged pywin32 binding requires a string. Never share a job
        # between a calculation, a report and the startup check.
        handle = win32job.CreateJobObject(None, f"PocketDock-{uuid4().hex}")
        info = win32job.QueryInformationJobObject(
            handle, win32job.JobObjectExtendedLimitInformation
        )
        info["BasicLimitInformation"]["LimitFlags"] |= (
            win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        win32job.SetInformationJobObject(
            handle, win32job.JobObjectExtendedLimitInformation, info
        )
        win32job.AssignProcessToJobObject(handle, win32api.GetCurrentProcess())
    else:
        handle = None

    def watch_parent():
        # The pipe is held open by the server, including when its browser is closed.
        try:
            os.read(0, 1)
        except OSError:
            pass  # A broken server pipe is also a shutdown signal.
        if os.name == "nt":
            os._exit(1)
        os.killpg(os.getpgrp(), signal.SIGKILL)

    threading.Thread(target=watch_parent, daemon=True).start()
    return handle


def worker_error(log, code):
    location = log
    if os.name == "nt" and "LOCALAPPDATA" in os.environ:
        local = Path(os.environ["LOCALAPPDATA"])
        if log.is_relative_to(local):
            location = Path("%LOCALAPPDATA%") / log.relative_to(local)
    hint = "Windows 키 + R을 누르고 아래 경로를 붙여 넣으세요." if os.name == "nt" else "아래 로그 파일을 확인하세요."
    return f"계산 프로세스가 중단되었습니다(종료 코드 {code}). {hint}\n{location}"


class ProcessTree:
    def __init__(self):
        self.lock = threading.Lock()
        self.child = None
        self.stopped = False

    def run(self, kind, job, log, timeout=None):
        with self.lock:
            if self.stopped:
                return
            with log.open("w") as stream:
                child = subprocess.Popen(
                    [sys.executable, str(ROOT / "evaluation_worker.py"), kind, job],
                    cwd=ROOT,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.PIPE,
                    start_new_session=os.name != "nt",
                    env=dict(
                        os.environ,
                        OMP_NUM_THREADS="1",
                        OPENBLAS_NUM_THREADS="1",
                        MKL_NUM_THREADS="1",
                        VECLIB_MAXIMUM_THREADS="1",
                    ),
                )
            self.child = child
        try:
            code = child.wait(timeout=timeout)
            if code and not self.stopped:
                raise RuntimeError(worker_error(log, code))
        finally:
            with self.lock:
                self._terminate(child)
                self.child = None

    def _terminate(self, child):
        child.stdin.close()
        if child.poll() is None:
            try:
                if os.name == "nt":
                    child.kill()
                else:
                    os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()

    def stop(self):
        with self.lock:
            self.stopped = True
            if self.child:
                self._terminate(self.child)


def check_worker(folder=DATA):
    """Exercise the installed process and shutdown guard before accepting work."""
    log = folder / "worker-check.log"
    ProcessTree().run("check", VERSION, log, timeout=30)
    output = log.read_text(encoding="utf-8", errors="replace").splitlines()
    if f"PocketDock worker {VERSION}" not in output:
        raise RuntimeError(f"계산 프로세스의 시작을 확인하지 못했습니다. {log}")


if __name__ == "__main__":
    kind, job = sys.argv[1:]
    if os.name != "nt" and os.getpgrp() != os.getpid():
        raise SystemExit("Start via PocketDock")
    containment = supervise()
    if kind == "check":
        print(f"PocketDock worker {VERSION}", flush=True)
    elif kind in ("report-library", "report-workbench"):
        import psutil

        try:
            psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 10)
        except (OSError, psutil.Error, NotImplementedError):
            pass
        import app
        import analysis_reports

        analysis_reports.render(kind.removeprefix("report-"), job, app.saved_view)
    elif kind == "library":
        import library_runs

        library_runs.run(job)
    else:
        import docking

        folder = docking.JOBS / job
        try:
            docking.run(folder)
        except Exception as exc:
            docking.state(folder, "failed", "도킹 실패", error=str(exc)[:1300])
            raise
