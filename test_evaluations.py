import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from pydantic import ValidationError

import app
import catalog
import execution_service
import library_runs as runs
import projects
from evaluation_queue import EvaluationQueue
from execution_service import ExecutionService
from execution_settings import Preferences


class QueueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "queue.sqlite"

    def new(self):
        q = EvaluationQueue()
        self.addCleanup(q.shutdown, drain=False)
        return q

    def test_mixed_queue_and_history_keep_kind_times_and_labels_after_reorder(self):
        q = self.new()
        q.open(self.path)
        service = ExecutionService(q)
        job = uuid4().hex  # Each kind has its own request ID namespace.
        folder = self.root / "jobs" / job
        folder.mkdir(parents=True)
        req = dict(accession="P00533", pocket=23, exhaustiveness=4, padding=4)
        ligand = dict(req, mode="manual", ligand="CCO", format="smiles")
        panel = dict(req, version="example", category="drug", profile="standard", strategy="full")
        (folder / "request.json").write_text(json.dumps(ligand))
        (folder / "state.json").write_text(json.dumps(dict(status="queued", step="wait", submitted_at=20)))
        with (
            patch.multiple(app, queue=q, service=service, JOBS=folder.parent),
            patch.object(execution_service, "JOBS", folder.parent),
            patch.object(catalog, "DB", self.root / "catalog.sqlite"),
            patch.multiple(projects, DATA=self.root, legacy=lambda version: False),
            patch.multiple(runs, RUNS=self.root / "runs", members=lambda req: [{}]),
        ):
            db = sqlite3.connect(catalog.DB)
            with db:
                db.execute("CREATE TABLE proteins(acc TEXT, genes TEXT)")
                db.execute("INSERT INTO proteins VALUES('P00533','EGFR ERBB')")
            db.close()
            runs.initialize()
            with runs.database() as db:
                db.execute("INSERT INTO runs(id,request,created,status,step) VALUES(?,?,10,'queued','wait')",
                           (job, json.dumps(panel)))
            for kind in ("library", "workbench"):
                q.submit(kind, job, lambda: None, restore=True)
            first, second = app.evaluations()["items"]
            self.assertEqual([first["kind"], second["kind"]], ["library", "workbench"])
            self.assertTrue(q.reorder([second["ticket"], first["ticket"]], q.revision))
            queue = app.evaluations()["items"]
            self.assertEqual([item["kind"] for item in queue], ["workbench", "library"])
            self.assertEqual([item["date"] for item in queue], [20000, 10000])
            history = projects.records(summary=True)["items"]
            for active, saved in zip(queue, history, strict=True):
                for field in ("kind", "id", "acc", "gene", "mode", "date", "pocket"):
                    self.assertEqual(active[field], saved[field])
                self.assertNotIn("memo", saved)
            self.assertEqual(history[0]["ligand_label"], queue[0]["detail"])
            self.assertEqual(history[1]["detail"], "Drug-like · 표준")
            self.assertEqual(history[1]["detail"], queue[1]["detail"])

    def test_persist_order_and_settings_without_autostart(self):
        q = self.new()
        q.open(self.path)
        q.pause()
        q.configure(Preferences(cpu_percent=25))
        executed = []
        for i in range(100):
            q.submit("library" if i % 2 else "workbench", str(i), executed.append, i)
        revision = q.revision
        tickets = [row[3] for row in reversed(q.snapshot())]
        self.assertTrue(q.reorder(tickets, revision))
        self.assertFalse(q.reorder(tickets[::-1], revision))
        self.assertFalse(q.reorder(tickets[:-1], q.revision))
        self.assertTrue(q.cancel_waiting("library", "99", tickets[0]))
        q.shutdown(drain=False)
        restored = self.new()
        for kind, job, ticket in restored.open(self.path):
            restored.submit(kind, job, executed.append, int(job), restore=True)
            self.assertFalse(restored.cancel_waiting(kind, job, ticket))
        restored.finish_restore()
        self.assertTrue(restored.paused)
        self.assertEqual(restored.preferences.cpu_percent, 25)
        self.assertEqual(executed, [])
        restored.resume()
        restored.shutdown()
        self.assertEqual(executed, list(range(98, -1, -1)))
        self.assertEqual(self.new().open(self.path), [])

    def test_pause_keeps_panel_ahead_of_queued_jobs_and_replaces_ticket(self):
        q = self.new()
        started, release = threading.Event(), threading.Event()
        done = []

        def panel():
            started.set()
            release.wait(2)
            done.append(1)

        def finished(kind, job, *args):
            return job == "a" and len(done) == 1

        q.after = finished
        original = q.submit("library", "a", panel)
        self.assertTrue(started.wait(2))
        old = q.ticket("library", "a")
        second = q.submit("workbench", "b", done.append, 2)
        q.pause()
        release.set()
        with q.lock:
            self.assertTrue(q._signal.wait_for(lambda: q.active is None, timeout=2))
        self.assertFalse(q.cancel_waiting("library", "a", old))
        self.assertFalse(second.done())
        q.resume()
        second.result(timeout=2)
        self.assertTrue(original.done())
        self.assertEqual(done, [1, 1, 2])

    def test_cpu_and_comparability(self):
        for n in (1, 3, 4, 8, 16, 32):
            self.assertEqual(Preferences().threads(n), max(1, n // 2))
        for n in (0, 9, 101, True):
            with self.assertRaises(ValidationError):
                Preferences(cpu_percent=n)
        with patch.object(runs, "base_signature", return_value={"pipeline": "legacy"}):
            self.assertEqual(runs.engine_signature(), {"pipeline": "legacy"})
            self.assertNotEqual(runs.engine_signature(2), runs.engine_signature(4))
        with patch.object(runs, "RUNS", self.root):
            runs.initialize()
            req = {"accession": "P00533", "pocket": 123, "exhaustiveness": 4}
            with runs.database() as db:
                db.execute(
                    "INSERT INTO runs(id,request) VALUES('old',?)", (json.dumps(req),)
                )
                db.execute(
                    "INSERT INTO outcomes(job,cid,status,stage,seconds) VALUES('old','a','accepted','sample',5)"
                )
                self.assertEqual(runs.comparable_times(db, req | {"cpu": 2}), [5])
                self.assertEqual(runs.comparable_times(db, req | {"cpu": 4}), [])

    def test_thread_creation_failure_does_not_persist_or_consume_a_slot(self):
        q = self.new()
        q.open(self.path)
        q.tick = lambda: None
        q.pause()
        from evaluation_queue import Thread
        start = Thread.start

        def broken(thread):
            if thread.name == "evaluation-dispatch":
                raise RuntimeError("dispatcher unavailable")
            start(thread)

        with patch.object(Thread, "start", broken), self.assertRaises(RuntimeError):
            q.submit("workbench", "bad", lambda: None)
        self.assertFalse(q.snapshot())
        self.assertFalse(q._thread)
        with q.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM schedule").fetchone()[0], 0)
        q.resume()
        q.submit("workbench", "ok", lambda: None).result(timeout=2)

    def test_legacy_timings_including_report_rendering_are_ignored(self):
        import hashlib

        req = {"accession": "P00533", "cpu": 2}
        old = hashlib.sha256(json.dumps(req, sort_keys=True).encode()).hexdigest()
        service = ExecutionService(self.new())
        service.times[old] = [900.0]
        self.assertIsNone(service.estimate_job(req, 0))
        service.times[execution_service.timing_key(req)] = [10.0]
        self.assertEqual(service.estimate_job(req, 0), 10.0)

    def test_affinity_unsupported_uses_machine_cpu_count(self):
        import execution_settings as settings
        with patch("execution_settings.psutil.Process") as process, patch("execution_settings.os.cpu_count", return_value=6):
            process.return_value.cpu_affinity.side_effect = NotImplementedError
            self.assertEqual(settings.available(), 6)
            self.assertEqual(Preferences().threads(), 3)

    def test_locked_panel_does_not_lose_schedule_on_restart(self):
        ids = [uuid4().hex for _ in range(4)]
        with patch.multiple(execution_service, DATA=self.root, JOBS=self.root / "jobs"), patch.object(
            runs, "RUNS", self.root / "panels"
        ):
            runs.initialize()
            q = self.new()
            q.open(self.path)
            q.pause()
            for i, job in enumerate(ids):
                with runs.database() as db:
                    db.execute("INSERT INTO runs(id,request,status,stop) VALUES(?, '{}', ?, ?)",
                               (job, ["running", "queued", "paused", "running"][i], int(i == 3)))
                q.submit("library", job, lambda: None)
            q.shutdown(drain=False)
            with (runs.RUNS / (ids[0] + ".lock")).open("a") as handle:
                runs.acquire(handle)
                with self.assertRaisesRegex(RuntimeError, "다른 창"):
                    ExecutionService(self.new()).start(None, None)
            reopened = self.new()
            with q.db() as db:
                self.assertEqual([r[0] for r in db.execute("SELECT job FROM schedule ORDER BY rowid")], ids)
            def dispatch(job, restore):
                reopened.submit("library", job, lambda: None, restore=restore)
            ExecutionService(reopened).start(None, dispatch)
            self.assertEqual([r[1] for r in reopened.snapshot()], ids[:3])
            self.assertTrue(reopened.paused)
            self.assertEqual(runs.getjob(ids[3])["status"], "paused")

    def test_orphan_recovery_preserves_terminal_and_cancelled_jobs(self):
        q = self.new()
        ids = [uuid4().hex for _ in range(3)]
        with patch.multiple(execution_service, DATA=self.root, JOBS=self.root / "jobs"):
            q.open(self.path)
            q.pause()
            for job, status in zip(ids, ["complete", "running", "queued"]):
                folder = self.root / "jobs" / job
                folder.mkdir(parents=True)
                (folder / "request.json").write_text('{"mode":"manual"}')
                app.state(folder, status, "step")
                (folder / "poses.pdbqt").write_text("original")
                q.submit("workbench", job, lambda: None)
            (folder / "cancel").touch()
            q.shutdown(drain=False)
            reopened = self.new()

            def dispatch(folder, mode, restore):
                reopened.submit("workbench", folder.name, lambda: None, restore=restore)

            ExecutionService(reopened).start(dispatch, None)
            self.assertEqual([r[1] for r in reopened.snapshot()], [ids[1]])
            self.assertEqual(
                execution_service.read_job(ids[0], "state")["status"], "complete"
            )
            self.assertEqual(
                execution_service.read_job(ids[2], "state")["status"], "cancelled"
            )
            self.assertEqual(
                len(
                    list(
                        (self.root / "jobs" / ids[1]).glob("interrupted-*/poses.pdbqt")
                    )
                ),
                1,
            )

    def test_night_boundaries_and_finish_estimate(self):
        from datetime import datetime

        prefs = Preferences(mode="night")
        for hour, minute, allowed in [
            (21, 59, False),
            (22, 0, True),
            (0, 0, True),
            (6, 59, True),
            (7, 0, False),
        ]:
            self.assertEqual(
                prefs.allowed(datetime(2026, 12, 1, hour, minute)), allowed
            )
        start = datetime(2026, 12, 1, 6, 30)
        end = datetime(2026, 12, 1, 22, 30)
        self.assertEqual(prefs.finish_time(start.timestamp(), 3600), end.timestamp())
        day = Preferences(mode="night", start="13:00", end="16:00")
        self.assertFalse(day.allowed(start))
        self.assertTrue(day.allowed(start.replace(hour=13)))
        self.assertEqual(
            day.finish_time(start.timestamp(), 3600),
            start.replace(hour=14, minute=0).timestamp(),
        )
        with self.assertRaises(ValidationError):
            Preferences(start="07:00")

    def test_tab_grace_and_reconnect(self):
        q = self.new()
        service = ExecutionService(q)
        q.submit("workbench", "a", lambda: None, restore=True)
        with q.lock, patch.object(execution_service.time, "monotonic") as clock:
            clock.return_value = 1
            service.connect_tab(1)
            service.connect_tab(2)
            service.disconnect_tab(2)
            clock.return_value = 40
            service.policy()
            self.assertFalse(q.paused)
            service.disconnect_tab(1)
            clock.return_value = 69
            service.policy()
            self.assertFalse(q.paused)
            service.connect_tab(3)
            service.disconnect_tab(3)
            clock.return_value = 98
            service.policy()
            self.assertFalse(q.paused)
            clock.return_value = 99
            q.configure(Preferences(mode="continuous"))
            service.policy()
            self.assertFalse(q.paused)
            q.configure(Preferences())
            service.policy()
            self.assertTrue(q.paused)

    def test_exit_only_after_last_completion_and_no_new_submission(self):
        q = self.new()
        q.configure(Preferences(auto_exit=True))
        finished = threading.Event()
        q.on_idle = finished.set
        q.pause()
        order = []
        for i in range(2):
            q.submit("workbench", str(i), order.append, i)
        self.assertFalse(finished.is_set())
        q.resume()
        self.assertTrue(finished.wait(3))
        self.assertEqual(order, [0, 1])
        with self.assertRaises(RuntimeError):
            q.submit("workbench", "late", order.append, 3)

    def test_auto_exit_waits_for_multi_target_registration(self):
        q = self.new()
        q.configure(Preferences(auto_exit=True))
        service = ExecutionService(q)
        finished = threading.Event()
        q.on_idle = finished.set
        service.connect_tab(1)
        service.connect_tab(2, registering=True)
        q.submit("workbench", "first", lambda: None).result(timeout=2)
        self.assertFalse(finished.wait(0.1))
        q.submit("workbench", "second", lambda: None).result(timeout=2)
        service.disconnect_tab(2)
        self.assertTrue(finished.wait(3))
        self.assertEqual(service.tabs, {1})

    def test_interrupted_comparison_is_labeled_in_both_reports(self):
        from io import BytesIO
        from zipfile import ZipFile

        from openpyxl import load_workbook

        import analysis_reports as reports

        job = uuid4().hex
        folder = self.root / job
        folder.mkdir()
        req = {"accession": "P00533", "ligand": "CCO"}
        info = {
            "pocket": {"id": 12, "sid": "abcd", "method": "test", "label": "site"},
            "energies": [-5.68],
            "vina": {"exhaustiveness": 1},
            "comparison": {"stopped": True},
        }
        view = {"job": job, "accession": req["accession"], "pocket_id": 12, "sid": "abcd"}
        (folder / "request.json").write_text(json.dumps(req))
        (folder / "result.json").write_text(json.dumps(info))
        with patch.object(reports, "JOBS", self.root):
            with self.assertRaises(ValueError):
                reports.workbench_bundle(job, dict(view, sid="other"))
            blob = reports.workbench_bundle(job, view)
        with ZipFile(BytesIO(blob)) as archive:
            base = f"PocketDock-P00533-{job}"
            book = load_workbook(BytesIO(archive.read(base + ".xlsx")))
            summary = dict(list(book["실행 정보"].values)[1:])
            self.assertIn("비교 중단", summary["실행 상태"])
            self.assertEqual(summary["탐색 방식"], "자동 비교")
            self.assertIn("품질 기준", summary["대표 포즈 선정"])
            self.assertIn(summary["실행 상태"], archive.read(base + ".html").decode())
            self.assertEqual(summary["대표 Vina 점수 (kcal/mol)"], -5.68)
        del info["vina"]
        del info["comparison"]
        (folder / "result.json").write_text(json.dumps(info))
        with patch.object(reports, "JOBS", self.root):
            blob = reports.workbench_bundle(job, view)
        with ZipFile(BytesIO(blob)) as archive:
            book = load_workbook(BytesIO(archive.read(base + ".xlsx")))
            summary = dict(list(book["실행 정보"].values)[1:])
            self.assertEqual(summary["탐색 방식"], "포켓 지정")
            self.assertIn("적용하지 않았습니다", summary["대표 포즈 선정"])
            for key in ("탐색 강도", "CPU 수", "난수 시드"):
                self.assertEqual(summary[key], "미기록")
            self.assertIn("미기록", archive.read(base + ".html").decode())

    def test_panel_cancellation_after_checkpoint_releases_exactly_one_slot(self):
        q = self.new()
        calls = []

        def pause(*args):
            q.pause()
            return True

        q.after = pause
        future = q.submit("library", "saved", lambda: None)
        future.add_done_callback(lambda f: calls.append(1))
        with q.lock:
            self.assertTrue(
                q._signal.wait_for(lambda: q.active is None and q.paused, 2)
            )
            ticket = q.ticket("library", "saved")
            self.assertTrue(q.cancel_waiting("library", "saved", ticket))
            self.assertFalse(q.cancel_waiting("library", "saved", ticket))
        self.assertEqual(calls, [1])

    def test_24_hour_simulated_clock(self):
        from datetime import datetime, timedelta

        start = datetime(2026, 12, 1, 12)
        for prefs, minutes in [
            (Preferences(), 1440),
            (Preferences(mode="continuous"), 1440),
            (Preferences(mode="night"), 540),
        ]:
            self.assertEqual(
                sum(prefs.allowed(start + timedelta(minutes=n)) for n in range(1440)),
                minutes,
            )

    def test_template_target_follows_new_protein_only(self):
        from unittest.mock import Mock

        from repeat_api import retarget

        src = {"accession": "P00533", "pocket": 123, "mode": "manual", "ligand": "CCO"}
        rec = Mock(return_value={"pocket": 456})
        self.assertEqual(retarget("workbench", src, "P00533", rec), src)
        result = retarget("workbench", src, "O60885", rec)
        self.assertEqual(
            (result["mode"], result["ligand"], result["pocket"]), ("auto", "CCO", None)
        )
        rec.assert_not_called()
        panel = retarget(
            "library", {"accession": "P00533", "pocket": 123}, "O60885", rec
        )
        self.assertEqual(panel, {"accession": "O60885", "pocket": 456, "smart": True})
        rec.assert_called_once_with("O60885")
        self.assertEqual(src["pocket"], 123)

    def test_report_waits_outside_compute_slot_and_holds_automatic_exit(self):
        from unittest.mock import Mock
        import analysis_reports as reports

        q = self.new()
        q.open(self.path)
        q.configure(Preferences(auto_exit=True))
        service = ExecutionService(q)
        self.addCleanup(service.stop)
        reports.register(Mock(), service, Mock())
        started, release, exited = threading.Event(), threading.Event(), threading.Event()
        jobs = [uuid4().hex for _ in range(2)]
        reports_written = []
        def write(kind, job, log, timeout):
            self.assertEqual(timeout, 900)
            started.set()
            self.assertTrue(release.wait(5))
            reports.destination("workbench", job).with_suffix(".tmp").write_bytes(b"zip")
            reports_written.append(job)

        with patch.multiple(execution_service, DATA=self.root, JOBS=self.root / "jobs"):
            service.start(None, None)
        q.before = None
        q.on_idle = exited.set
        q.pause()
        with patch.object(reports, "REPORTS", self.root), patch.object(
            execution_service, "read_job", return_value={"status": "complete"}
        ), patch.object(service.report_tree, "run", side_effect=write):
            tasks = [q.submit("workbench", job, lambda: None) for job in jobs]
            q.resume()
            try:
                self.assertTrue(started.wait(2))
                tasks[1].result(timeout=2)
                self.assertFalse(q.snapshot())
                self.assertFalse(exited.is_set())
                self.assertFalse(reports_written)
                self.assertEqual([reports.status("workbench", j) for j in jobs], ["writing"] * 2)
                self.assertIsNone(service.report("workbench", jobs[0]))
                with q.db() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM timings").fetchone()[0], 2)
            finally:
                release.set()
            self.assertTrue(exited.wait(3))
            self.assertEqual(reports_written, jobs)
            self.assertFalse(q.registrations)

    def test_report_shutdown_cleans_pending_jobs_and_discards_partial_output(self):
        from unittest.mock import Mock
        import analysis_reports as reports

        q = self.new()
        service = ExecutionService(q)
        reports.register(Mock(), service, Mock())
        jobs = [uuid4().hex for _ in range(2)]
        started, stopped = threading.Event(), threading.Event()
        def render(kind, job, log, timeout):
            reports.destination("library", job).with_suffix(".tmp").write_bytes(b"partial")
            started.set()
            stopped.wait(5)
        def stop():
            service.report_tree.stopped = True
            stopped.set()

        with patch.object(reports, "REPORTS", self.root), patch.object(
            service.report_tree, "run", side_effect=render
        ), patch.object(service.report_tree, "stop", side_effect=stop):
            service.report("library", jobs[0])
            self.assertTrue(started.wait(2))
            service.report("library", jobs[1])
            service.stop()
            self.assertFalse(q.registrations)
            self.assertFalse(list(self.root.glob("*.tmp")))
            self.assertEqual([reports.status("library", job) for job in jobs], ["absent", "absent"])

    def test_report_failure_does_not_change_calculation_and_can_retry(self):
        from unittest.mock import Mock

        import analysis_reports as reports

        job = uuid4().hex
        service = ExecutionService(self.new())
        record = {"id": job, "status": "complete"}
        reports.register(Mock(), service, Mock())
        with (
            patch.object(reports, "REPORTS", self.root),
            patch.object(reports.library_api, "require", return_value=record),
            patch.object(service.report_tree, "run",
                         side_effect=lambda kind, job, log, timeout: reports.render("library", job, None)),
            patch.object(
                reports.library_report,
                "export_results",
                side_effect=[OSError("disk"), ("ok", b"zip")],
            ),
        ):
            with self.assertLogs("analysis_reports", level="ERROR"):
                service.report("library", job).result(timeout=5)
            self.assertEqual(record["status"], "complete")
            self.assertEqual(reports.status("library", job), "failed")
            self.assertFalse(list(self.root.glob("*.tmp")))
            service.report("library", job).result(timeout=5)
            service.stop()
            self.assertEqual(reports.status("library", job), "ready")
            self.assertEqual(reports.destination("library", job).read_bytes(), b"zip")

    def test_windows_workers_get_distinct_string_job_names_and_kill_on_close(self):
        import sys
        from unittest.mock import Mock
        import evaluation_worker as worker

        api = Mock()
        jobs = Mock(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE=8192)
        names = []

        def create(attributes, name):
            if not isinstance(name, str) or not name:
                raise TypeError("None is not a valid string in this context")
            names.append(name)
            return object()

        jobs.CreateJobObject.side_effect = create
        jobs.QueryInformationJobObject.return_value = {"BasicLimitInformation": {"LimitFlags": 1}}
        with patch.dict(sys.modules, win32api=api, win32job=jobs), \
                patch.object(worker.os, "name", "nt"), patch.object(worker, "isolate_input"), \
                patch.object(worker.threading, "Thread"):
            for _ in range(2):
                handle = worker.supervise()
                jobs.SetInformationJobObject.assert_called_with(
                    handle, jobs.JobObjectExtendedLimitInformation,
                    {"BasicLimitInformation": {"LimitFlags": 8193}},
                )
                jobs.AssignProcessToJobObject.assert_called_with(handle, api.GetCurrentProcess())
        self.assertEqual(len(set(names)), 2)

    def test_startup_probe_requires_a_fresh_success_marker(self):
        import evaluation_worker as worker

        worker.check_worker(self.root)
        log = self.root / "worker-check.log"
        self.assertIn(worker.VERSION, log.read_text())
        with patch.object(worker.subprocess, "Popen") as start:
            child = start.return_value
            child.wait.return_value = 0
            with self.assertRaisesRegex(RuntimeError, "worker-check.log"):
                worker.check_worker(self.root)
            child.wait.return_value = 1
            with self.assertRaisesRegex(RuntimeError, r"종료 코드 1[\s\S]*worker-check.log"):
                worker.check_worker(self.root)

    def test_worker_tree_dies_when_server_pipe_closes(self):
        import os
        import subprocess
        import sys

        import psutil

        code = """
import os,subprocess,sys,time
from evaluation_worker import supervise
handle = supervise()
assert os.read(0, 1) == b""
proc = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'])
print(proc.pid, flush=True)
time.sleep(30)
"""
        with subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            start_new_session=os.name != "nt",
        ) as worker:
            pid = int(worker.stdout.readline())
            child = psutil.Process(pid)
            worker.stdin.close()
            worker.wait(timeout=6)
            try:
                child.wait(5)
            except psutil.TimeoutExpired:
                if child.status() != psutil.STATUS_ZOMBIE:
                    child.kill()
                    self.fail("Worker left a running descendant")

    def test_timeout_is_limited_to_startup(self):
        import evaluation_worker as worker

        fake = self.root / "evaluation_worker.py"
        fake.write_text(
            "import sys,time,pathlib\n"
            "if sys.argv[2] == 'ready': pathlib.Path(sys.argv[3]).unlink()\n"
            "time.sleep(1.6)\n"
        )
        tree = worker.ProcessTree()
        self.addCleanup(tree.stop)
        log = self.root / "worker.log"
        with patch.object(worker, "ROOT", self.root), patch.object(worker, "STARTUP_LIMIT", 1):
            with self.assertRaisesRegex(worker.StartupTimeout, "worker.log"):
                tree.run("workbench", "stuck", log)
            self.assertIsNone(tree.child)
            tree.run("workbench", "ready", log, timeout=5)
            self.assertIsNone(tree.child)

    def test_invalid_template_cannot_mix_results_with_input(self):
        from unittest.mock import Mock
        from uuid import UUID

        import repeat_api

        router = Mock()
        q = self.new()
        q.open(self.path)
        submit = Mock(return_value={"id": "new"})
        repeat_api.register(router, q, app.Run, submit, Mock(), Mock())
        functions = {
            route.endpoint.__name__: route.endpoint
            for route in router.include_router.call_args.args[0].routes
        }
        record = {
            "accession": "P00533",
            "mode": "manual",
            "pocket": 123,
            "ligand": "CCO",
            "format": "smiles",
            "cpu": 10,
            "engine": {"pipeline": "old"},
            "result": "ignored",
        }
        with patch.object(repeat_api, "read_job", return_value=record):
            template = functions["save"](
                repeat_api.Template(kind="workbench", id=uuid4(), name="실험")
            )
        with q.db() as db:
            data = json.loads(db.execute("SELECT request FROM templates").fetchone()[0])
        self.assertTrue({"cpu", "engine", "result"}.isdisjoint(data))
        request = repeat_api.Repeat(
            kind="template",
            id=UUID(template["id"]),
            request_id=uuid4(),
            accession="O60885",
        )
        functions["repeat"](request)
        functions["repeat"](request)
        first, second = [c.args[0] for c in submit.call_args_list]
        self.assertEqual(first.request_id, second.request_id)
        self.assertEqual(first.accession, "O60885")
        self.assertIsNone(first.pocket)
        self.assertEqual(first.mode, "auto")
