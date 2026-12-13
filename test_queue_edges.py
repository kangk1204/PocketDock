"""Mixed schedules, interrupted writes and transitions between two clients."""

import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from fastapi import HTTPException

import app
import catalog
import execution_service
import library_api
import library_runs as runs
import projects
from evaluation_queue import EvaluationQueue
from execution_service import ExecutionService
from execution_settings import Preferences


class QueueEdges(unittest.TestCase):
    def test_dispatch_policy_failure_can_resume(self):
        queue = EvaluationQueue()
        attempted = threading.Event()
        ran = threading.Event()

        def policy():
            if threading.current_thread().name == "evaluation-dispatch":
                attempted.set()
                raise OSError("unavailable")

        queue.tick = policy
        try:
            with self.assertLogs(level="ERROR"):
                future = queue.submit("panel", "first", ran.set)
                self.assertTrue(attempted.wait(3))
                with queue.lock:
                    self.assertTrue(queue.paused)
                    self.assertFalse(ran.is_set())
                    queue.tick = lambda: None
            queue.resume()
            future.result(timeout=3)
            self.assertTrue(ran.is_set())
        finally:
            queue.shutdown(drain=False)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        jobs = self.root / "jobs"
        jobs.mkdir()
        q = self.queue = EvaluationQueue()
        q.open(self.root / "queue.sqlite")
        q.pause()
        service = self.service = ExecutionService(q)
        self.enterContext(patch.multiple(
            app, queue=q, jobs_lock=q.lock, service=service, JOBS=jobs,
            pending={}, slots=threading.BoundedSemaphore(3),
        ))
        self.enterContext(patch.multiple(execution_service, JOBS=jobs, DATA=self.root))
        self.enterContext(patch.multiple(projects, DATA=self.root, legacy=lambda v: False))
        self.enterContext(patch.object(catalog, "DB", self.root / "catalog.sqlite"))
        self.enterContext(patch.object(library_api, "require_skus"))
        self.enterContext(patch.object(library_api, "legacy", return_value=False))
        self.enterContext(patch.multiple(runs, RUNS=self.root / "panels", members=lambda req: [{}]))
        self.enterContext(patch.object(Preferences, "threads", return_value=2))
        self.addCleanup(q.shutdown, drain=False)
        db = sqlite3.connect(catalog.DB)
        db.execute("CREATE TABLE proteins(acc TEXT, genes TEXT)")
        db.close()
        runs.initialize()
        router = Mock()
        library_api.register(router, q, app.slots, lambda _: None)
        self.api = {r.endpoint.__name__: r.endpoint for r in router.include_router.call_args.args[0].routes}

    def panel(self, status="cancelled", context=None):
        job = uuid4()
        req = dict(accession="P00533", category="drug", profile="standard", version="a"*16,
                   size=1, budget=1, strategy="full", padding=4, exhaustiveness=4,
                   cpu=5, engine=runs.engine_signature(5))
        with runs.database() as db:
            db.execute("INSERT INTO runs(id,request,status,step,created,context) VALUES(?,?,?,?,1,?)",
                       (job.hex, json.dumps(req), status, "saved step", context))
        return job

    def work(self):
        job = uuid4()
        folder = app.JOBS / job.hex
        folder.mkdir()
        (folder / "request.json").write_text(json.dumps(dict(accession="P00533", mode="auto", ligand="CCO")))
        app.state(folder, "queued", "대기")
        self.queue.submit("workbench", job.hex, lambda: None)
        return job

    def test_unstarted_panel_can_rebudget_but_frozen_context_cannot(self):
        new, fixed, partial = self.panel(), self.panel("paused", "fixed"), self.panel("failed")
        with runs.database() as db:
            db.execute("INSERT INTO outcomes(job,cid,status) VALUES(?, 'c', 'accepted')", (partial.hex,))
        for job in [fixed, partial]:
            with self.assertRaises(HTTPException) as conflict:
                self.api["resume"](job)
            self.assertEqual(conflict.exception.status_code, 409)
        self.api["resume"](new)
        self.assertTrue(self.service.prepare("library", new.hex))
        req = json.loads(runs.getjob(new.hex)["request"])
        self.assertEqual((req["cpu"], req["engine"]), (2, runs.engine_signature(2)))

    def test_retry_requires_failed_rows_and_keeps_the_original_ticket(self):
        job = self.panel("complete")
        with self.assertRaises(HTTPException) as rejected:
            self.api["resume"](job)
        self.assertEqual(rejected.exception.status_code, 409)
        with runs.database() as db:
            db.execute("INSERT INTO outcomes(job,cid,status) VALUES(?, 'x','failed')", (job.hex,))
        with patch.object(Preferences, "threads", return_value=6):
            self.api["resume"](job)
            before = self.queue.ticket("library", job.hex)
            self.assertTrue(before)
            self.api["resume"](job)
            self.assertEqual(before, self.queue.ticket("library", job.hex))
        self.assertEqual(runs.done_rows(job.hex)[0]["status"], "failed")

    def test_full_queue_resume_keeps_failure_and_releases_no_extra_slot(self):
        job = self.panel("failed")
        before = runs.getjob(job.hex)
        for _ in range(3):
            self.assertTrue(app.slots.acquire(False))
        with patch.object(Preferences, "threads", return_value=5):
            with self.assertRaises(HTTPException) as conflict:
                self.api["resume"](job)
        self.assertEqual(conflict.exception.status_code, 429)
        self.assertEqual(runs.getjob(job.hex), before)
        self.assertFalse(app.slots.acquire(False))
        self.assertFalse(self.queue.snapshot())

    def test_one_bad_record_does_not_hide_neighbors_or_replace_the_ticket(self):
        jobs = [self.work() for _ in range(3)]
        middle = app.JOBS / jobs[1].hex
        tickets = [row[-1] for row in self.queue.snapshot()]
        for name in ["request", "state"]:
            path = middle / (name + ".json")
            original = path.read_bytes()
            for data in [b"{", b"[]", b"{}", None]:
                with self.subTest(name=name, data=data):
                    if data is None:
                        path.unlink()
                    else:
                        path.write_bytes(data)
                    try:
                        items = app.evaluations()["items"]
                        self.assertEqual([i["ticket"] for i in items], tickets)
                        self.assertTrue(items[1].get("unavailable"))
                        self.assertEqual(items[2]["acc"], "P00533")
                        notes = projects.records()
                        self.assertEqual(notes["skipped"], 1)
                        self.assertEqual({r["id"] for r in notes["items"]}, {jobs[0].hex, jobs[2].hex})
                    finally:
                        path.write_bytes(original)

    def test_bad_panel_does_not_hide_workbench_or_other_panel(self):
        valid, broken = self.panel(), self.panel("queued")
        with runs.database() as db:
            db.execute("UPDATE runs SET request='[]' WHERE id=?", (broken.hex,))
        self.queue.submit("library", broken.hex, lambda: None)
        work = self.work()
        self.assertEqual([r["id"] for r in self.api["history"]()], [valid.hex])
        self.assertEqual({r["id"] for r in projects.records()["items"]}, {work.hex, valid.hex})
        self.assertTrue(app.evaluations()["items"][0].get("unavailable"))
        with self.assertRaises(HTTPException) as broken_link:
            self.api["load"](broken)
        self.assertEqual(broken_link.exception.status_code, 422)

    def test_invalid_panel_ids_and_dates_do_not_break_neighbors(self):
        keep, broken, bad_date = self.panel(), self.panel("complete"), self.panel()
        with runs.database() as db:
            db.execute("UPDATE runs SET id='../other' WHERE id=?", (broken.hex,))
            db.execute("UPDATE runs SET created='unknown' WHERE id=?", (bad_date.hex,))
        self.assertEqual([row["id"] for row in self.api["history"]()], [keep.hex])
        notes = projects.records()
        self.assertEqual(notes["skipped"], 2)
        self.assertEqual([row["id"] for row in notes["items"]], [keep.hex])

    def test_bad_state_fields_are_isolated_even_when_opened_from_a_saved_link(self):
        job, other = self.work(), self.work()
        folder = app.JOBS / job.hex
        path = folder / "state.json"
        valid = json.loads(path.read_text())
        for fields in ({"submitted_at":"yesterday"}, {"recent_steps":[None]},
                       {"recent_steps":{}}, {"status":None}, {"winner":[{}]}):
            with self.subTest(fields=fields):
                path.write_text(json.dumps({**valid, **fields}))
                with self.assertRaises(HTTPException) as broken_link:
                    app.status(job)
                self.assertEqual(broken_link.exception.status_code, 422)
                self.assertTrue(app.evaluations()["items"][0]["unavailable"])
                self.assertEqual([i["id"] for i in projects.records()["items"]], [other.hex])
        path.write_text(json.dumps(valid))
        (folder / "request.json").write_text("[]")
        self.assertEqual(app.status(job)["ligand_label"], "리간드 미기록")

    def test_missing_pocket_in_one_saved_result_does_not_hide_other_notes(self):
        job, other = self.work(), self.work()
        folder = app.JOBS / job.hex
        (folder / "request.json").write_text('{"accession":"P00533","pocket":12}')
        (folder / "result.json").write_text('{"pocket":null}')
        result = projects.records()
        self.assertEqual(result["skipped"], 1)
        self.assertEqual([i["id"] for i in result["items"]], [other.hex])

    def test_bad_saved_state_cannot_stop_the_dispatcher(self):
        bad = self.work()
        path = app.JOBS / bad.hex / "state.json"
        path.write_text("[]")
        q = self.queue
        q.before = self.service.prepare
        q.after = self.service.finish
        done = threading.Event()
        follow = self.work()
        q.cancel_waiting("workbench", follow.hex)
        def finish_valid_job():
            app.state(app.JOBS / follow.hex, "no_match", "완료")
            done.set()

        q.submit("workbench", follow.hex, finish_valid_job)
        with self.assertLogs(level="ERROR"):
            q.resume()
            self.assertTrue(done.wait(2))
        self.assertEqual(path.read_text(), "[]")
        self.assertFalse(q._closing)

    def test_only_waiting_jobs_offer_a_cancellation_ticket_during_worker_startup(self):
        job = self.work()
        panel = self.panel("queued")
        self.queue.submit("library", panel.hex, lambda: None)
        with patch.object(runs, "summary", side_effect=lambda _: {"status": "queued"}):
            for kind, ident, status in [
                ("workbench", job, app.status), ("library", panel, self.api["load"])
            ]:
                with self.subTest(kind=kind):
                    self.assertTrue(status(ident)["ticket"])
                    with self.queue.lock:
                        self.queue.active = (kind, ident.hex)
                        result = status(ident)
                        self.queue.active = None
                    self.assertEqual(result["status"], "running")
                    self.assertFalse(result.get("ticket"))

    def test_waiting_startup_and_calculation_agree_across_views(self):
        self.enterContext(patch.object(runs, "property_reference", return_value={}))
        job = self.work()
        panel = self.panel("queued")
        self.queue.submit("library", panel.hex, lambda: None)
        for kind, ident, status in [
            ("workbench", job, app.status), ("library", panel, self.api["load"])
        ]:
            with self.subTest(kind=kind), self.queue.lock, patch.object(self.queue, "started", return_value=100), patch("time.time", return_value=127):
                self.queue.active = (kind, ident.hex)
                rows = app.evaluations()["items"]
                active, = [r for r in rows if r["running"]]
                waiting, = [r for r in rows if not r["running"]]
                self.assertFalse(waiting.get("starting"))
                detail = status(ident)
                for record in (active, detail):
                    self.assertTrue(record["starting"])
                    self.assertEqual(record["step"], "계산 도구 시작 지연")
                    self.assertEqual(record["startup_seconds"], 27)
                if kind == "workbench":
                    app.state(app.JOBS / ident.hex, "running", "도킹")
                else:
                    runs.transition(ident.hex, "running", "도킹")
                active, = [r for r in app.evaluations()["items"] if r["running"]]
                self.assertFalse(active.get("starting"))
                self.assertEqual(active["step"], status(ident)["step"])
                self.queue.active = None

    def test_startup_expiry_protects_following_panel(self):
        from evaluation_worker import StartupTimeout
        job = self.work()
        panel = self.panel("queued")
        self.queue.submit("library", panel.hex, lambda: None)
        self.queue.after = self.service.finish
        with self.queue.lock:
            self.queue.paused = ""
            self.service.finish("workbench", job.hex, 0, StartupTimeout("시작 지연"))
            self.assertTrue(self.queue.paused)
            self.assertEqual(app.status(job)["status"], "failed")
            self.assertEqual(runs.getjob(panel.hex)["status"], "queued")
            self.assertTrue(self.queue.ticket("library", panel.hex))

    def test_concurrent_cancel_is_idempotent_and_stale_order_does_not_apply(self):
        jobs = [self.work() for _ in range(3)]
        rev = self.queue.revision
        tickets = [UUID(x[-1]) for x in self.queue.snapshot()]
        req = app.Cancellations(tickets=[tickets[1], tickets[1]])
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(app.cancel_many, [req] * 8))
        self.assertEqual([t for r in results for t in r["cancelled"]], [tickets[1].hex])
        with self.assertRaises(HTTPException) as conflict:
            app.reorder(app.QueueOrder(tickets=tickets[::-2], revision=rev))
        self.assertEqual(conflict.exception.status_code, 409)
        self.assertEqual([r[1] for r in self.queue.snapshot()], [jobs[0].hex, jobs[2].hex])

    def test_notes_and_queue_labels_share_genes_and_keep_panel_counts_and_private_notes_separate(self):
        job, panel = self.work(), self.panel("paused")
        with sqlite3.connect(catalog.DB) as db:
            db.execute("INSERT INTO proteins VALUES ('P00533','EGFR ERBB1')")
        db.close()
        with runs.database() as db:
            db.execute("INSERT INTO outcomes(job,cid,status) VALUES(?, 'c', 'excluded')", (panel.hex,))
        projects.save("workbench", job, projects.Note(memo="personal"))
        notes = {item["id"]: item for item in projects.records()["items"]}
        summary = {item["id"]: item for item in projects.records(summary=True)["items"]}
        for key in [job.hex, panel.hex]:
            self.assertEqual(notes[key]["gene"], "EGFR ERBB1")
            self.assertEqual(notes[key]["gene"], summary[key]["gene"])
            self.assertNotIn("memo", summary[key])
        self.assertEqual(notes[panel.hex]["processed"], 1)
        self.assertTrue(notes[panel.hex]["detail"])
        self.assertEqual(notes[job.hex]["memo"], "personal")
        self.assertEqual(notes[panel.hex]["memo"], "")

    def test_existing_records_survive_unavailable_gene_lookup(self):
        job = self.work()
        catalog.DB.write_bytes(b"invalid catalog")
        result = projects.records()
        self.assertTrue(result["names_unavailable"])
        self.assertEqual(result["items"][0]["id"], job.hex)
        self.assertEqual(result["items"][0]["acc"], "P00533")

    def test_archive_link_identifies_run_and_preserves_original_row_format(self):
        job = self.panel("complete")
        with runs.database() as db:
            db.execute("INSERT INTO outcomes(job,cid,status,energy) VALUES(?, 'c', 'accepted',0)", (job.hex,))
        with patch.object(library_api, "snapshot", return_value={}), patch.object(
            library_api, "compound_index", return_value={"c": {"name": "Example"}}
        ):
            items = self.api["archived"](job)
            archived = self.api["archived"](job, context=True)
        self.assertEqual(items, archived["items"])
        self.assertEqual(items[0]["energy"], 0)
        self.assertEqual(archived["version"], "a"*16)
        self.assertEqual(archived["acc"], "P00533")
        self.assertEqual(archived["status"], "complete")

    def test_simultaneous_memo_saves_have_exactly_one_winner(self):
        job = self.work()
        def save(i):
            try:
                return projects.save("workbench", job, projects.Note(memo=str(i))).memo
            except HTTPException as e:
                self.assertEqual(e.status_code, 409)
        with ThreadPoolExecutor(max_workers=6) as pool:
            saved = list(filter(None, pool.map(save, range(6))))
        record = projects.records()["items"][0]
        self.assertEqual(saved, [record["memo"]])
        self.assertEqual(record["revision"], 1)

    def test_corrupt_state_does_not_block_other_cancellations_or_get_overwritten(self):
        bad, good = self.work(), self.work()
        path = app.JOBS / bad.hex / "state.json"
        path.write_text("[]")
        tickets = [row[3] for row in self.queue.snapshot()]
        result = app.cancel_many(app.Cancellations(tickets=tickets))
        self.assertEqual(result["cancelled"], tickets)
        self.assertEqual(self.queue.snapshot(), [])
        self.assertEqual(path.read_text(), "[]")
        self.assertEqual(app.status(good)["status"], "cancelled")

    def test_unreadable_note_stays_untouched_and_other_notes_still_open(self):
        bad, good = self.work(), self.work()
        saved = projects.save("workbench", good, projects.Note(memo="valid"))
        with sqlite3.connect(self.root / "notes.sqlite") as db:
            db.execute("INSERT INTO notes VALUES ('workbench', ?, '[]')", (bad.hex,))
        db.close()
        items = {row["id"]: row for row in projects.records()["items"]}
        self.assertTrue(items[bad.hex]["note_unavailable"])
        self.assertEqual(items[good.hex]["memo"], saved.memo)
        with self.assertRaises(HTTPException) as conflict:
            projects.save("workbench", bad, projects.Note(memo="replacement"))
        self.assertEqual(conflict.exception.status_code, 409)

    def test_old_pause_cannot_remove_a_new_attempt_of_the_same_panel(self):
        panel = self.panel("queued")
        key = ("library", panel.hex)
        q = self.queue
        q.submit(*key, lambda: None)
        old = UUID(q.ticket(*key))
        self.assertTrue(q.cancel_waiting(*key))
        q.submit(*key, lambda: None)
        now = UUID(q.ticket(*key))
        # A different tab resumed the job while the first tab's prompt was open.
        for active in (None, key):
            with q.lock:
                q.active = active
                with self.assertRaises(HTTPException) as stale:
                    self.api["pause"](panel, active_ticket=old)
                self.assertEqual(stale.exception.status_code, 409)
                self.assertEqual(runs.getjob(panel.hex)["stop"], 0)
                self.assertEqual(q.ticket(*key), now.hex)
        self.api["pause"](panel, active_ticket=now)
        self.assertEqual(runs.getjob(panel.hex)["stop"], 1)
        q.active = None
