"""Regression tests for retried submissions and cancellation while queued."""

from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException

import app


class SubmissionTests(TestCase):
    def test_shared_queue_fifo_cancel_and_resume_at_tail(self):
        from threading import Event

        queue = app.EvaluationQueue()
        gate, started = Event(), Event()
        order = []

        def first():
            started.set()
            gate.wait(5)
            order.append("first")

        try:
            queue.submit("workbench", "first", first)
            self.assertTrue(started.wait(2))
            panel = queue.submit("library", "panel", order.append, "cancelled")
            queue.submit("workbench", "second", order.append, "second")
            old_ticket = queue.ticket("library", "panel")
            self.assertFalse(queue.cancel_waiting("workbench", "first", queue.ticket("workbench", "first")))
            self.assertTrue(queue.cancel_waiting("library", "panel", old_ticket))
            self.assertTrue(panel.cancelled())
            queue.submit("library", "panel", order.append, "resumed")
            self.assertFalse(queue.cancel_waiting("library", "panel", old_ticket))
            self.assertEqual([item[:3] for item in queue.snapshot()], [
                ("workbench", "first", True),
                ("workbench", "second", False),
                ("library", "panel", False),
            ])
        finally:
            gate.set()
            queue.shutdown()
        self.assertEqual(order, ["first", "second", "resumed"])
        self.assertEqual(queue.snapshot(), [])

    def test_cancel_only_waiting_and_reuse_all_five_slots(self):
        from threading import Event
        from uuid import UUID

        queue = app.EvaluationQueue()
        gate, started = Event(), Event()
        executed = []

        def worker(folder, mode):
            executed.append(folder.name)
            started.set()
            gate.wait(5)

        def submit():
            req = app.Run(request_id=uuid4(), accession="P00533", mode="auto",
                          format="smiles", ligand="CCO")
            app.submit(req)
            return req.request_id

        with (
            TemporaryDirectory() as tmp,
            patch.multiple(app, JOBS=Path(tmp), queue=queue, slots=BoundedSemaphore(6), pending={}),
            patch.object(app, "worker", worker),
            patch.object(app, "coverage", return_value={"pockets": 1, "passed": 1}),
        ):
            try:
                active = submit()
                self.assertTrue(started.wait(2))
                waiting = [submit() for _ in range(5)]
                with self.assertRaises(HTTPException) as conflict:
                    app.cancel(active, UUID(queue.ticket("workbench", active.hex)))
                self.assertEqual(conflict.exception.status_code, 409)
                self.assertFalse((Path(tmp) / active.hex / "cancel").exists())
                tickets = [UUID(queue.ticket("workbench", job.hex)) for job in waiting]
                with ThreadPoolExecutor(max_workers=5) as pool:
                    list(pool.map(app.cancel, waiting, tickets))
                for job in waiting:
                    self.assertEqual(app.status(job)["status"], "cancelled")
                with self.assertRaises(HTTPException):
                    app.cancel(waiting[0], tickets[0])
                new_jobs = [submit() for _ in range(5)]
                with self.assertRaises(HTTPException) as full:
                    submit()
                self.assertEqual(full.exception.status_code, 429)
            finally:
                gate.set()
                queue.shutdown()
            self.assertEqual(executed, [active.hex] + [j.hex for j in new_jobs])

    def test_manual_queue_cancellation_releases_the_slot(self):
        req = app.Run(request_id=uuid4(), accession="P00533", pocket=1,
                      mode="manual", format="smiles", ligand="CCO")
        queue = Mock()
        queue.submit.return_value = Future()
        with (
            TemporaryDirectory() as tmp,
            patch.multiple(app, JOBS=Path(tmp), queue=queue, slots=BoundedSemaphore(1), pending={}),
            patch.object(app, "geometry"),
        ):
            app.submit(req)
            app.cancel(req.request_id)
            app.cancel(req.request_id)
            self.assertEqual(app.status(req.request_id)["status"], "cancelled")
            self.assertTrue(app.slots.acquire(blocking=False))

    def test_concurrent_retries_and_cancellation(self):
        request = app.Run(
            request_id=uuid4(),
            accession="P00533",
            mode="auto",
            format="smiles",
            ligand="CCO",
        )
        queue = Mock()
        queue.submit.side_effect = lambda *args: Future()
        with (
            TemporaryDirectory() as tmp,
            patch.multiple(
                app, JOBS=Path(tmp), queue=queue, slots=BoundedSemaphore(1), pending={}
            ),
            patch.object(app, "coverage", return_value={"pockets": 1, "passed": 1}),
            ThreadPoolExecutor(max_workers=4) as clients,
        ):
            ids = list(clients.map(lambda _: app.submit(request)["id"], range(8)))
            self.assertEqual(set(ids), {request.request_id.hex})
            queue.submit.assert_called_once()
            conflict = request.model_copy(update={"ligand": "CCC"})
            with self.assertRaises(HTTPException) as error:
                app.submit(conflict)
            self.assertEqual(error.exception.status_code, 409)

            other = request.model_copy(update={"request_id": uuid4()})
            with self.assertRaises(HTTPException) as error:
                app.submit(other)
            self.assertEqual(error.exception.status_code, 429)
            app.cancel(request.request_id)
            app.cancel(request.request_id)
            self.assertEqual(app.status(request.request_id)["status"], "cancelled")
            self.assertEqual(app.submit(request)["id"], ids[0])
            queue.submit.assert_called_once()
            self.assertEqual(app.submit(other)["id"], other.request_id.hex)
            app.cancel(other.request_id)

    def test_preparation_failure_can_retry_without_an_orphaned_job(self):
        req = app.Run(
            request_id=uuid4(),
            accession="P00533",
            mode="auto",
            format="smiles",
            ligand="CCO",
        )
        queue = Mock()
        queue.submit.side_effect = RuntimeError("worker pool unavailable")
        with (
            TemporaryDirectory() as tmp,
            patch.multiple(
                app, JOBS=Path(tmp), queue=queue, slots=BoundedSemaphore(1), pending={}
            ),
            patch.object(app, "coverage", return_value={"pockets": 1, "passed": 1}),
        ):
            with (
                patch.object(app, "state", side_effect=OSError("disk full")),
                self.assertRaises(HTTPException) as error,
            ):
                app.submit(req)
            self.assertEqual(error.exception.status_code, 507)
            self.assertEqual(list(Path(tmp).iterdir()), [])
            job = app.submit(req)
            self.assertEqual(app.status(req.request_id)["status"], "failed")
            self.assertEqual(app.submit(req), job)
            queue.submit.assert_called_once()


class CandidateViewTests(TestCase):
    def test_saved_candidate_bound_to_job_site_score_and_coordinates(self):
        import json
        from screening import read_candidate, save_candidate

        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / uuid4().hex
            (folder / "candidate_views").mkdir(parents=True)
            entry = dict(id=42, sid="1abc", kind="PDB", energy=-5.25)
            save_candidate(folder, "A", entry, "pdb", [{"resi": 1}],
                           {"center_x": 2}, "REMARK VINA RESULT: -5.25\n")
            view = read_candidate(folder, "A", entry)
            self.assertEqual(view["job"], folder.name)
            for change in ({"sid": "2abc"}, {"energy": -4}, {"kind": "AF2"}):
                with self.assertRaises(ValueError):
                    read_candidate(folder, "A", entry | change)
            with self.assertRaises(ValueError):
                read_candidate(folder, "B", entry)
            path = folder / "candidate_views/42.json"
            for change in ({"pose": "other"}, {"structure": "other"},
                           {"vina": {"center_x": 4}}, {"selection": []}):
                path.write_text(json.dumps(view | change))
                with self.assertRaises(ValueError):
                    read_candidate(folder, "A", entry)
            path.write_text(json.dumps(view))
            other = folder.rename(Path(tmp) / uuid4().hex)
            with self.assertRaises(ValueError):
                read_candidate(other, "A", entry)

    def test_legacy_candidate_checks_score_and_id(self):
        import json
        from screening import read_candidate

        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "candidate_views").mkdir()
            path = folder / "candidate_views/4.json"
            entry = dict(id=4, energy=-3.1)
            view = dict(pocket_id=4, pose="MODEL 1\nREMARK VINA RESULT: -3.100 0 0")
            path.write_text(json.dumps(view))
            self.assertEqual(read_candidate(folder, "A", entry), view)
            with self.assertRaises(ValueError):
                read_candidate(folder, "A", dict(entry, energy=-3.2))
            path.write_text(json.dumps(dict(view, pocket_id=3)))
            with self.assertRaises(ValueError):
                read_candidate(folder, "A", entry)
