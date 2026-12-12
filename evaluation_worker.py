"""Run each evaluation in a process tree owned by the local server."""

import faulthandler
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from runtime_paths import DATA, ROOT, VERSION


STARTUP_LIMIT = 90


class StartupTimeout(RuntimeError):
    pass


def isolate_input():
    """Reserve the server pipe for the shutdown guard, including during imports."""
    pipe = os.dup(0)
    with open(os.devnull, "rb") as empty:
        os.dup2(empty.fileno(), 0)
    return pipe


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

    pipe = isolate_input()

    def watch_parent():
        # The pipe is held open by the server, including when its browser is closed.
        try:
            if os.name == "nt":
                # A blocking CRT read can hold a descriptor lock during DLL startup.
                import msvcrt
                import win32file

                win32file.ReadFile(msvcrt.get_osfhandle(pipe), 1)
            else:
                os.read(pipe, 1)
        finally:
            # EOF, a broken pipe or a failed guard must all end the process tree.
            if os.name == "nt":
                os._exit(1)
            os.killpg(os.getpgrp(), signal.SIGKILL)

    threading.Thread(target=watch_parent, daemon=True).start()
    return handle


def log_hint(log):
    location = log
    if os.name == "nt" and "LOCALAPPDATA" in os.environ:
        local = Path(os.environ["LOCALAPPDATA"])
        if log.is_relative_to(local):
            location = Path("%LOCALAPPDATA%") / log.relative_to(local)
    hint = "Windows 키 + R을 누르고 아래 경로를 붙여 넣으세요." if os.name == "nt" else "아래 로그 파일을 확인하세요."
    return f"{hint}\n{location}"


class ProcessTree:
    def __init__(self):
        self.lock = threading.Lock()
        self.child = None
        self.stopped = False

    def run(self, kind, job, log, timeout=None):
        with TemporaryDirectory() as directory:
            gate = Path(directory) / "starting"
            gate.touch()
            self._run(kind, job, log, timeout, gate)

    def _run(self, kind, job, log, timeout, gate):
        with self.lock:
            if self.stopped:
                return
            with log.open("w") as stream:
                child = subprocess.Popen(
                    [sys.executable, str(ROOT / "evaluation_worker.py"), kind, job, str(gate)],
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
            limit = STARTUP_LIMIT if timeout is None else min(STARTUP_LIMIT, timeout)
            try:
                code = child.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                # Exactly one process can remove this file. A slow import cannot
                # start work after expiry, and actual calculations keep their budget.
                try:
                    gate.unlink()
                except FileNotFoundError:
                    code = child.wait(timeout=None if timeout is None else timeout - limit)
                else:
                    raise StartupTimeout(
                        f"계산 도구를 {limit}초 안에 불러오지 못했습니다. "
                        f"{log_hint(log)}"
                    ) from None
            if code and not self.stopped:
                raise RuntimeError(f"계산 프로세스가 중단되었습니다(종료 코드 {code}). {log_hint(log)}")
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
    ProcessTree().run("check", VERSION, log)
    output = log.read_text(encoding="utf-8", errors="replace").splitlines()
    if f"PocketDock worker {VERSION}" not in output:
        raise RuntimeError(f"계산 프로세스의 시작을 확인하지 못했습니다. {log}")


if __name__ == "__main__":
    kind, job, gate = sys.argv[1:]
    if os.name != "nt" and os.getpgrp() != os.getpid():
        raise SystemExit("Start via PocketDock")
    print(f"PocketDock {VERSION} {kind} starting", flush=True)
    faulthandler.dump_traceback_later(30)
    containment = supervise()
    print("Shutdown guard ready. Loading calculation modules.", flush=True)
    if kind in ("report-library", "report-workbench"):
        import psutil

        try:
            psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 10)
        except (OSError, psutil.Error, NotImplementedError):
            pass
        import app
        import analysis_reports
    elif kind == "library":
        import library_runs
    else:
        import docking
        if kind == "check":
            import library_runs

    faulthandler.cancel_dump_traceback_later()
    Path(gate).unlink()
    print(f"PocketDock worker {VERSION}", flush=True)
    if kind == "check":
        raise SystemExit(0)
    if kind in ("report-library", "report-workbench"):
        analysis_reports.render(kind.removeprefix("report-"), job, app.saved_view)
    elif kind == "library":
        library_runs.run(job)
    else:
        folder = docking.JOBS / job
        try:
            docking.run(folder)
        except Exception as exc:
            docking.state(folder, "failed", "도킹 실패", error=str(exc)[:1300])
            raise
