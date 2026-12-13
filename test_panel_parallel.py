import json
import subprocess
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import library_runs as runs
import panel_parallel as parallel
from execution_settings import Preferences


class PlanningTests(unittest.TestCase):
    def test_budget_and_scope(self):
        self.assertEqual(Preferences().threads(10), 5)
        self.assertEqual(Preferences().panel_mode, "auto")
        for strategy in ("full", "diverse", "hierarchy"):
            for pocket in (None, 123):
                for mode in ("auto", "serial"):
                    for budget in range(1, 33):
                        req = dict(strategy=strategy, pocket=pocket, exhaustiveness=4)
                        with patch.object(parallel, "memory_slots", return_value=10):
                            layout = parallel.plan(req, budget, mode, 150)
                        req.update(cpu=layout["threads"], execution=layout)
                        parallel.check(req)
                        self.assertLessEqual(parallel.needed(req), budget)
                        multi = (
                            strategy != "hierarchy"
                            and pocket
                            and mode == "auto"
                            and budget >= 4
                        )
                        self.assertEqual(
                            layout["workers"], (4 if budget >= 8 else 2) if multi else 1
                        )
                        if not multi:
                            self.assertEqual(req["cpu"], budget)

    def test_low_memory_and_corrupt_request(self):
        req = dict(strategy="full", pocket=123, exhaustiveness=4)
        with patch.object(
            parallel.psutil,
            "virtual_memory",
            return_value=SimpleNamespace(
                total=16 * parallel.GIB, available=3 * parallel.GIB
            ),
        ):
            self.assertEqual(parallel.plan(req, 8, "auto", 10)["workers"], 1)
        with patch.object(parallel, "memory_slots", return_value=4):
            self.assertEqual(parallel.plan(req, 8, "auto", 1)["workers"], 1)
            self.assertEqual(parallel.plan(req, 5, "auto", 10)["workers"], 1)
            self.assertEqual(parallel.plan(req, 8, "auto", 10)["workers"], 2)
            self.assertEqual(parallel.plan(req, 5, "auto", 50)["workers"], 2)
            layout = parallel.plan(req, 8, "auto", 10)
        for overrides in (
            dict(threads=1),
            dict(budget=7),
            dict(mode="serial"),
            dict(workers=0),
        ):
            with self.assertRaises(ValueError):
                parallel.check(
                    dict(req, cpu=layout["threads"], execution={**layout, **overrides})
                )


class PanelTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(runs, "RUNS", Path(folder)))
        runs.initialize()
        self.rows = [
            dict(id=str(i), name=f"화합물 {i}", smiles=str(i), offers=[])
            for i in range(1, 151)
        ]
        self.req = dict(
            accession="P12345",
            strategy="diverse",
            pocket=123,
            budget=150,
            exhaustiveness=4,
        )
        self.enterContext(patch.object(parallel, "memory_slots", return_value=10))
        with patch("execution_settings.available", return_value=8):
            parallel.assign(self.req, Preferences(), 150)
        self.calls = []
        self.gates = {}
        self.ready = {}
        self.bad = {}
        self.enterContext(patch.object(runs, "members", return_value=self.rows))
        self.enterContext(
            patch.object(runs, "prepare_fixed_run", side_effect=self.site)
        )
        self.enterContext(patch.object(runs, "quarantine", return_value=set()))
        self.enterContext(patch.object(runs, "prepare_ligand", side_effect=self.ligand))
        self.enterContext(patch.object(runs, "dock_site", side_effect=self.dock))
        self.enterContext(patch.object(runs, "select_poses"))
        self.enterContext(
            patch.object(
                runs,
                "contact_report",
                return_value=dict(
                    residues=[], clash_pairs=0, polar_pairs=[], min_distance_A=2
                ),
            )
        )
        self.enterContext(patch.object(runs, "pose_dispersion", return_value={}))
        self.enterContext(
            patch.object(runs, "describe", return_value=dict(review=[], summary=""))
        )
        self.enterContext(patch.object(runs, "replay", return_value=None))

    def site(self, job, req, folder):
        for name in ("receptor.pdbqt", "structure.pdb"):
            (folder / name).write_bytes(b"shared")
        return "context", (
            dict(id=123, sid="abcd", method="x", label="p"),
            None,
            dict(selection=[]),
            "",
            [],
            set(),
            None,
        )

    def ligand(self, data, folder):
        (folder / "id").write_text(data["ligand"])
        return 1

    def dock(self, work, req, row, *args, **kwargs):
        cid = (work / "id").read_text()
        self.assertEqual((work / "receptor.pdbqt").read_bytes(), b"shared")
        self.calls.append(cid)
        if cid in self.ready:
            self.ready[cid].set()
        if cid in self.gates:
            self.assertTrue(self.gates[cid].wait(10))
        if self.bad.get(cid) == "timeout":
            raise subprocess.TimeoutExpired(["vina"], 1)
        energy = -int(cid)
        (work / "poses.pdbqt").write_text(f"REMARK VINA RESULT: {energy} 0 0\nENDMDL\n")
        return dict(
            energies=[energy],
            pocket=dict(id=777) if self.bad.get(cid) else row,
            quality=dict(removed_overlap=[]),
            receptor_context=dict(review=[], summary=""),
        )

    def queue(self, job):
        with runs.database() as db:
            db.execute(
                "INSERT INTO runs(id,request,status) VALUES(?,?,'queued')",
                (job, json.dumps(self.req)),
            )

    def resume(self, job):
        with runs.database() as db:
            db.execute("UPDATE runs SET status='queued',stop=0 WHERE id=?", (job,))
        runs.run(job)
        self.assertEqual(
            runs.getjob(job)["status"], "complete", runs.getjob(job)["step"]
        )

    def test_out_of_order_pause_and_resume_150(self):
        job = "test"
        self.queue(job)
        self.ready = {str(i): threading.Event() for i in (1, 2, 3)}
        self.gates = {str(i): threading.Event() for i in (1, 3)}
        worker = threading.Thread(target=runs.run, args=(job,))
        worker.start()
        try:
            self.assertTrue(self.ready["3"].wait(5), runs.getjob(job)["step"])
            with runs.database() as db:
                run = runs.getjob(job)
                progress = runs.panel_progress(db, run, self.req)
                db.execute("UPDATE runs SET stop=1 WHERE id=?", (job,))
            self.assertEqual(progress["processed"], 1)
            self.assertEqual(
                {i["cid"] for i in progress["active_compounds"]}, {"1", "3"}
            )
            self.assertEqual(runs.done_rows(job)[0]["cid"], "2")
        finally:
            for gate in self.gates.values():
                gate.set()
            worker.join(10)
        self.assertEqual(runs.getjob(job)["status"], "paused")
        self.assertEqual(len(runs.done_rows(job)), 3)
        self.resume(job)
        self.assertCountEqual(self.calls, [r["id"] for r in self.rows])
        self.assertFalse(list((runs.RUNS / job).glob("tmp*")))
        for row in runs.done_rows(job, with_pose=True):
            self.assertEqual(row["energy"], -int(row["cid"]))
            self.assertEqual(json.loads(row["metrics"])["cid"], row["cid"])
        self.queue("cached")
        runs.run("cached")
        self.assertEqual(len(self.calls), 150)
        self.assertEqual(len(runs.done_rows("cached")), 150)
        self.assertTrue(all("캐시" in r["stage"] for r in runs.done_rows("cached")))

    def test_retry_and_reject_cross_pocket(self):
        self.rows[:] = self.rows[:5]
        self.req["strategy"] = "full"
        self.bad = {"1": "timeout", "3": "mismatch"}
        self.queue("job")
        runs.run("job")
        self.assertEqual(
            {r["cid"] for r in runs.done_rows("job") if r["status"] == "failed"},
            {"1", "3"},
        )
        self.calls.clear()
        self.bad.clear()
        self.resume("job")
        self.assertCountEqual(self.calls, ["1", "3"])
        self.assertTrue(all(r["status"] == "accepted" for r in runs.done_rows("job")))

    def test_dispatch_replans_but_resume_preserves_cpu_and_context(self):
        from execution_service import ExecutionService
        from unittest.mock import Mock

        queue = Mock(preferences=Preferences(panel_mode="serial"))
        service = ExecutionService(queue)
        with (
            patch("execution_settings.available", return_value=8),
            patch.object(runs, "base_signature", return_value={"pipeline": "test"}),
        ):
            self.req["engine"] = runs.engine_signature(self.req["cpu"])
            self.queue("fresh")
            self.assertTrue(service.prepare("library", "fresh"))
            self.assertEqual(
                json.loads(runs.getjob("fresh")["request"])["execution"],
                dict(mode="serial", budget=4, workers=1, threads=4),
            )
            self.queue("resume")
            runs.bind_context("resume", "frozen")
            queue.preferences = Preferences(cpu_percent=25)
            self.assertFalse(service.prepare("library", "resume"))
            queue.pause.assert_called_once()
            queue.preferences = Preferences(panel_mode="serial")
            self.assertTrue(service.prepare("library", "resume"))
            self.assertEqual(json.loads(runs.getjob("resume")["request"]), self.req)

    def test_eta_uses_elapsed_time_and_separates_serial_samples(self):
        self.queue("eta")
        with runs.database() as db:
            db.execute("UPDATE runs SET status='running',step='test' WHERE id='eta'")
            db.executemany(
                "INSERT INTO outcomes(job,cid,status,stage,seconds) VALUES('eta',?,'accepted','dock',10)",
                [(str(i),) for i in range(4)],
            )
            db.execute("INSERT INTO panel_runtime VALUES('eta',20,'[]',100)")
            with patch("time.time", return_value=100):
                run = db.execute("SELECT * FROM runs WHERE id='eta'").fetchone()
                report = runs.panel_progress(db, run, self.req)
                self.assertEqual(report["eta"]["finish_at"], 100 + 146 * 5)
            db.execute("UPDATE runs SET status='complete' WHERE id='eta'")
            self.assertEqual(runs.comparable_times(db, self.req), [5])
            db.execute("UPDATE outcomes SET stage='캐시' WHERE job='eta' AND cid='0'")
            self.assertEqual(runs.comparable_times(db, self.req), [])
            self.assertEqual(
                runs.comparable_times(
                    db, {k: v for k, v in self.req.items() if k != "execution"}
                ),
                [],
            )

    def test_missing_site_preserves_checkpoint(self):
        self.queue("saved")
        with runs.database() as db:
            db.execute(
                "INSERT INTO outcomes(job,cid,status) VALUES('saved','cid','excluded')"
            )
        with self.assertRaisesRegex(ValueError, "포켓 정보"):
            runs.bind_context("saved", "new", missing_site=True)
        self.assertIsNone(runs.getjob("saved")["context"])
        self.assertEqual(runs.done_rows("saved")[0]["cid"], "cid")

    def test_incomplete_cached_binding_is_not_reused(self):
        with runs.database() as db:
            db.execute(
                "INSERT INTO cached VALUES(?,?,?,?,?,?,?)",
                ("key", "1", "accepted", -1, "", "{}", "REMARK VINA RESULT: -1 0 0"),
            )
        self.assertIsNone(runs._cached("key", "1", self.req, None, None, None, None))

    def test_total_failure_does_not_publish_success(self):
        self.rows[:] = self.rows[:3]
        self.bad = {row["id"]: "timeout" for row in self.rows}
        self.queue("job")
        runs.run("job")
        self.assertEqual(runs.getjob("job")["status"], "failed")
        self.assertIn("모든 화합물", runs.getjob("job")["step"])
        self.assertEqual(len(runs.done_rows("job")), 3)
        self.bad.clear()
        self.resume("job")

    def test_swapped_pose_blocks_resume_before_new_calculations(self):
        self.rows[:] = self.rows[:3]
        self.queue("job")
        runs.run("job")
        self.calls.clear()
        with runs.database() as db:
            db.execute("UPDATE outcomes SET pose=pose || 'changed' WHERE cid='1'")
            db.execute("UPDATE runs SET status='queued'")
        runs.run("job")
        self.assertEqual(runs.getjob("job")["status"], "failed")
        self.assertIn("해시", runs.getjob("job")["step"])
        self.assertFalse(self.calls)

    def test_duplicate_panel_stops_before_launch(self):
        self.rows.append(self.rows[0])
        self.queue("job")
        runs.run("job")
        self.assertEqual(runs.getjob("job")["status"], "failed")
        self.assertFalse(self.calls)
