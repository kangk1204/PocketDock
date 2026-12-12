import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from pydantic import ValidationError

import app
import execution_service
import library_runs as runs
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
        with patch.object(runs, "base_signature", return_value={"pipeline":"legacy"}):
            self.assertEqual(runs.engine_signature(), {"pipeline":"legacy"})
            self.assertNotEqual(runs.engine_signature(2), runs.engine_signature(4))
        with patch.object(runs, "RUNS", self.root):
            runs.initialize()
            req = dict(accession="P00533", pocket=123, exhaustiveness=4)
            with runs.database() as db:
                db.execute("INSERT INTO runs(id,request) VALUES('old',?)", (json.dumps(req),))
                db.execute("INSERT INTO outcomes(job,cid,status,stage,seconds) VALUES('old','a','accepted','sample',5)")
                self.assertEqual(runs.comparable_times(db, req | {"cpu":2}), [5])
                self.assertEqual(runs.comparable_times(db, req | {"cpu":4}), [])

    def test_orphan_recovery_preserves_terminal_and_cancelled_jobs(self):
        q = self.new()
        ids = [uuid4().hex for _ in range(3)]
        with patch.multiple(execution_service, DATA=self.root, JOBS=self.root/"jobs"):
            q.open(self.path)
            q.pause()
            for job, status in zip(ids, ["complete", "running", "queued"]):
                folder = self.root / "jobs" / job
                folder.mkdir(parents=True)
                (folder/"request.json").write_text('{"mode":"manual"}')
                app.state(folder, status, "step")
                (folder/"poses.pdbqt").write_text("original")
                q.submit("workbench", job, lambda: None)
            (folder/"cancel").touch()
            q.shutdown(drain=False)
            reopened = self.new()
            def dispatch(folder, mode, restore):
                reopened.submit("workbench", folder.name, lambda: None, restore=restore)
            ExecutionService(reopened).start(dispatch, None)
            self.assertEqual([r[1] for r in reopened.snapshot()], [ids[1]])
            self.assertEqual(execution_service.read_job(ids[0], "state")["status"], "complete")
            self.assertEqual(execution_service.read_job(ids[2], "state")["status"], "cancelled")
            self.assertEqual(len(list((self.root/"jobs"/ids[1]).glob("interrupted-*/poses.pdbqt"))), 1)

    def test_night_boundaries_and_finish_estimate(self):
        from datetime import datetime
        prefs = Preferences(mode="night")
        for hour, minute, allowed in [(21,59,False), (22,0,True), (0,0,True), (6,59,True), (7,0,False)]:
            self.assertEqual(prefs.allowed(datetime(2026,12,1,hour,minute)), allowed)
        start = datetime(2026,12,1,6,30)
        end = datetime(2026,12,1,22,30)
        self.assertEqual(prefs.finish_time(start.timestamp(), 3600), end.timestamp())
        day = Preferences(mode="night", start="13:00", end="16:00")
        self.assertFalse(day.allowed(start))
        self.assertTrue(day.allowed(start.replace(hour=13)))
        self.assertEqual(day.finish_time(start.timestamp(), 3600), start.replace(hour=14,minute=0).timestamp())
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
        self.assertEqual(order, [0,1])
        with self.assertRaises(RuntimeError):
            q.submit("workbench", "late", order.append, 3)
