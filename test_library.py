import json
import unittest
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import library_runs
from library_catalog import curated_order, profile_reasons, verified_offer
from library_search import POLICY, hierarchy_plan, replay
from library_stereo import audit
from runtime_paths import acquire


class LibraryTests(unittest.TestCase):
    def test_missing_stereo_is_flagged_even_with_matching_key(self):
        rows = [{"id": "ABCDEFGHIJKLMN-X", "smiles": "CC(O)C(=O)O"}]
        reference = StringIO("standard_inchi_key\tchembl_id\nABCDEFGHIJKLMN-X\tC1\nABCDEFGHIJKLMN-Y\tC2\n")
        review = audit(rows, reference)[rows[0]["id"]]
        self.assertEqual(review["unassigned"], 1)
        self.assertEqual(review["related_keys"], 1)
        self.assertEqual(review["chembl"], "C1")
        self.assertEqual(review["status"], "입체정보 미지정")

    def test_panel_eta_uses_real_durations_and_the_actual_search_budget(self):
        req = {
            "accession": "P00533",
            "pocket": None,
            "exhaustiveness": 7,
            "strategy": "hierarchy",
            "budget": 5,
        }
        with (
            TemporaryDirectory() as temp,
            patch.object(library_runs, "RUNS", Path(temp)),
            patch.object(library_runs, "members", return_value=[{}] * 20),
        ):
            library_runs.initialize()
            with library_runs.database() as db:
                db.execute(
                    "INSERT INTO runs(id,status,request) VALUES('job','queued',?)",
                    (json.dumps(req),),
                )
                db.execute(
                    "UPDATE runs SET status='running',step='도킹 준비' WHERE id='job'"
                )
                for i, seconds in enumerate((10, 20, 30)):
                    db.execute(
                        "INSERT INTO outcomes(job,cid,status,stage,seconds) VALUES('job',?,'accepted','도킹',?)",
                        (str(i), seconds),
                    )
                run = db.execute("SELECT * FROM runs WHERE id='job'").fetchone()
                checkpoint = db.execute(
                    "SELECT checkpoint FROM run_timing WHERE job='job'"
                ).fetchone()[0]
                with patch.object(
                    library_runs.time, "time", return_value=checkpoint + 5
                ):
                    progress = library_runs.panel_progress(db, run, req)
                    self.assertEqual(
                        (progress["processed"], progress["target"], progress["total"]),
                        (3, 5, 20),
                    )
                    self.assertEqual(
                        progress["eta"],
                        {
                            "state": "estimated",
                            "source": "run",
                            "samples": 3,
                            "finish_at": checkpoint + 40,
                        },
                    )
                with patch.object(
                    library_runs.time, "time", return_value=checkpoint + 12
                ):
                    eta = library_runs.panel_progress(db, run, req)["eta"]
                    self.assertEqual(eta["finish_at"], checkpoint + 25 + 20)
                with patch.object(
                    library_runs.time, "time", return_value=checkpoint + 33
                ):
                    self.assertEqual(
                        library_runs.panel_progress(db, run, req)["eta"]["state"],
                        "overrun",
                    )
                for change in (
                    {"stop": 1},
                    {"status": "queued"},
                    {"status": "paused"},
                    {"status": "complete"},
                ):
                    self.assertIsNone(
                        library_runs.panel_progress(db, dict(run) | change, req)["eta"]
                    )
                db.execute("UPDATE run_timing SET checkpoint=1 WHERE job='job'")
                db.execute("UPDATE runs SET status='queued' WHERE id='job'")
                db.execute("UPDATE runs SET status='running' WHERE id='job'")
                self.assertGreater(
                    db.execute(
                        "SELECT checkpoint FROM run_timing WHERE job='job'"
                    ).fetchone()[0],
                    1,
                )

    def test_initial_eta_uses_comparable_history_and_skips_cache_only_timings(self):
        req = {"accession": "P00533", "pocket": None, "exhaustiveness": 7, "padding": 4}
        with (
            TemporaryDirectory() as temp,
            patch.object(library_runs, "RUNS", Path(temp)),
        ):
            library_runs.initialize()
            with library_runs.database() as db:
                for job, padding in (("current", 4), ("other", 6), ("prior", 4)):
                    db.execute(
                        "INSERT INTO runs(id,status,request) VALUES(?, 'complete', ?)",
                        (job, json.dumps(req | {"padding": padding})),
                    )
                db.execute(
                    "INSERT INTO run_timing(job,checkpoint) VALUES('current',1000)"
                )
                run = {
                    "id": "current",
                    "status": "running",
                    "stop": 0,
                    "step": "도킹 준비",
                }
                cached = [{"stage": "전수 도킹 · 캐시", "seconds": 0.001}]
                with patch.object(library_runs.time, "time", return_value=1001):
                    for i in range(3):
                        db.execute(
                            "INSERT INTO outcomes(job,cid,status,stage,seconds) VALUES('other',?,'accepted','도킹',900)",
                            (str(i),),
                        )
                    self.assertEqual(
                        library_runs.panel_eta(db, run, req, cached, 3)["state"],
                        "measuring",
                    )
                    for i in range(3):
                        db.execute(
                            "INSERT INTO outcomes(job,cid,status,stage,seconds) VALUES('prior',?,'accepted','도킹',10)",
                            (str(i),),
                        )
                    eta = library_runs.panel_eta(db, run, req, cached, 3)
                    self.assertEqual(
                        (eta["source"], eta["samples"], eta["finish_at"]),
                        ("history", 3, 1030),
                    )
                    db.execute("INSERT INTO runs(id,request,status) VALUES('broken','{','complete')")
                    db.execute("INSERT INTO outcomes(job,cid,status,stage,seconds) VALUES('broken','y','accepted','도킹',999)")
                    self.assertEqual(library_runs.panel_eta(db, run, req, cached, 3), eta)
                    mixed = cached * 20 + [{"stage": "도킹", "seconds": 20}]
                    eta = library_runs.panel_eta(db, run, req, mixed, 3)
                    self.assertEqual((eta["source"], eta["samples"], eta["finish_at"]),
                                     ("run", 1, 1060))
                    self.assertIsNone(library_runs.panel_eta(db, run, req, cached, 0))

    def test_batch_progress_reads_only_the_current_pocket_log(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            outer = root / "tmprun"
            inner = outer / "tmppocket"
            inner.mkdir(parents=True)
            (outer / "vina.log").write_bytes(b"|---|\n*****\n")
            self.assertIsNone(library_runs.current_vina_percent(root, True, 0))
            self.assertEqual(library_runs.current_vina_percent(root, False, 0), 100)
            current = inner / "vina.log"
            current.write_bytes(b"|---|\r\n**")
            self.assertEqual(library_runs.current_vina_percent(root, True, 0), 40)
            next_pocket = current.stat().st_mtime + 1
            self.assertIsNone(library_runs.current_vina_percent(root, True, next_pocket))

    def test_requires_dated_product_level_stock(self):
        offer = {
            "vendor": "Selleck Korea",
            "sku": "S1653",
            "checked": "2026-01-02",
            "url": "https://www.selleck.kr/products/Tretinoin.html",
            "evidence": "한국 국내 재고 보유",
        }
        self.assertTrue(verified_offer(offer))
        for override in (
            {"sku": "L1400", "url": "https://www.selleck.kr/library"},
            {"evidence": "컬렉션 소속"},
            {"checked": "invalid"},
            {"url": "https://example.org/products/S1653"},
            {"vendor": "Mcule", "sku": "MCULE-12345"},
        ):
            self.assertFalse(verified_offer(offer | override))

    def test_each_ligand_keeps_its_winning_structure_and_alternate_pose(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            work = root / "work"
            (work / "candidate_views").mkdir(parents=True)
            (work / "structure.pdb").write_text("receptor A")
            winner = {
                "sid": "1abc",
                "kind": "PDB",
                "id": 5,
                "method": "fpocket",
                "label": "1",
            }
            manifest = {
                "pocket": winner,
                "geometry": {"selection": [{"resi": 2}]},
                "accession": "P00533",
                "comparison": {"completed": 2, "top": [winner, {"id": 9, "energy": -5.0}]},
            }
            for cid in ("first", "second"):
                view = {
                    "structure": "receptor B",
                    "pocket_id": 9,
                    "pose": "REMARK VINA RESULT: -5.0\n" + cid,
                    "selection": [{"resi": 19}],
                }
                (work / "candidate_views/9.json").write_text(json.dumps(view))
                site = library_runs.store_representative(root, work, manifest, cid)
                alt = json.loads((root / (cid + ".views.json")).read_text())["9"]
                candidate = site["candidates"][1]
                args = (candidate, "receptor B", root.name, cid, "best")
                self.assertFalse(library_runs.validate_alternative(alt, *args))
                with self.assertRaises(ValueError):
                    library_runs.validate_alternative(dict(alt, selection=[]), *args)
                with self.assertRaises(ValueError):
                    library_runs.validate_alternative(alt, candidate, "receptor B", "another", cid, "best")
                self.assertEqual(
                    (root / (site["protein_sha256"] + ".pdb")).read_text(), "receptor A"
                )
            for cid in ("first", "second"):
                alt = json.loads((root / (cid + ".views.json")).read_text())["9"]
                self.assertEqual(alt["pose"], "REMARK VINA RESULT: -5.0\n" + cid)
                self.assertEqual(alt["selection"], [{"resi": 19}])
                self.assertEqual(
                    (root / (alt["protein_sha256"] + ".pdb")).read_text(), "receptor B"
                )
            self.assertEqual(len(list(root.glob("*.pdb"))), 2)

    def test_unmeasured_is_not_negative(self):
        r = {"logS": -3, "sa": 4, "ro5": 0, "tox": {"ames": [0]}}
        self.assertFalse(profile_reasons(r, "drug", "strict"))
        self.assertIn("skin_reaction 미평가", profile_reasons(r, "skin", "strict"))
        r["tox"]["ames"] = [0, 1]
        self.assertTrue(profile_reasons(r, "drug", "standard"))

    def test_loose_filter_boundaries_and_archived_policy(self):
        r = {"logS": -7, "sa": 8, "ro5": 2, "tox": {}}
        self.assertEqual(profile_reasons(r, "drug", "loose"), [])
        for change in [
            {"logS": -7.01},
            {"sa": 8.01},
            {"ro5": 3},
            {"tox": {"ames": [0, 1]}},
            {"tox": {"clinical_failure": [1]}},
        ]:
            self.assertTrue(profile_reasons(r | change, "drug", "loose"))
            self.assertFalse(profile_reasons(r | change, "drug", "loose", 2))
        self.assertFalse(profile_reasons(r | {"sa": 9, "ro5": 4}, "natural", "loose"))
        skin = r | {"tox": {"skin_reaction": [1]}}
        self.assertTrue(profile_reasons(skin, "dermal", "loose"))
        self.assertFalse(profile_reasons(skin, "drug", "loose"))

    def test_panel_represents_pharmacophores_within_one_structural_group(self):
        rows = [
            {
                "id": str(i),
                "group": 0,
                "leaf": 0,
                "scaffold": "ring",
                "centrality": 1,
                "pharm_group": g,
            }
            for i, g in enumerate([0, 0, 1, None])
        ]
        order = curated_order(rows)
        self.assertEqual([r["pharm_group"] for r in order[:3]], [0, 1, None])
        self.assertCountEqual([r["id"] for r in order], ["0", "1", "2", "3"])
        self.assertEqual(order, curated_order(rows))

    def test_archived_results_supplement_exact_structures_only(self):
        base = {
            "name": "sample",
            "group": 0,
            "scaffold": "ring",
            "offers": [{}],
            "sa": 4,
            "logS": -6,
            "ro5": 0,
            "tox": {"ames": [0]},
            "smiles": "CCO",
        }
        rows = [dict(base, id=cid) for cid in ("a", "b")]
        more = dict(
            base,
            qed=0.6,
            pharm_bits=2,
            pharm_group=0,
            tox={"clinical_failure": [1], "ames": [1]},
        )
        with (
            patch.object(
                library_runs, "getjob", return_value={"request": '{"version":"old","strategy":"full","pocket":123,"accession":"P12345"}'}
            ),
            patch.object(library_runs, "members", return_value=rows),
            patch.object(
                library_runs, "done_rows", return_value=[{"cid": "a", "status": "accepted", "metrics": None, "energy": -5}]
            ),
            patch.object(library_runs, "property_reference", return_value="new"),
            patch.object(
                library_runs,
                "compound_index",
                return_value={"a": more, "b": more | {"smiles": "CCC"}},
            ),
        ):
            a, b = library_runs.result_rows("run")
        self.assertEqual(
            (a["qed"], a["solubility_uM"], a["energy"], a["property_version"]),
            (0.6, 1, -5, "new"),
        )
        self.assertEqual(a["tox"], {"ames": [0], "clinical_failure": [1]})
        self.assertEqual(b["status"], "unsearched")
        self.assertIsNone(b["qed"])
        self.assertEqual(b["property_version"], "old")

    def test_hierarchy_budget_boundaries(self):
        for count in range(1, 25):
            for groups in (1, 2, count):
                rows = [dict(id=str(i), group=i % groups, leaf=i % 3, centrality=i,
                             neighbors=[0, 1]) for i in range(count)]
                for limit in range(30):
                    plan = hierarchy_plan(rows, limit)
                    seen = set()
                    visited = set()
                    value = None
                    while True:
                        try:
                            item, phase = plan.send(value)
                        except StopIteration:
                            break
                        self.assertNotIn(item["id"], seen)
                        if phase == "신규 구조 군집 탐색":
                            self.assertNotIn(item["group"], visited)
                        if phase == "기존 군집 추가 표본":
                            self.assertIn(item["group"], visited)
                        seen.add(item["id"])
                        visited.add(item["group"])
                        value = None if len(seen) % 2 else -1
                    self.assertEqual(len(seen), min(count, limit))

    def test_screening_budget_and_incomplete_validation(self):
        rows = [
            {
                "id": str(i),
                "group": i % 12,
                "leaf": i % 7,
                "centrality": i % 9,
                "scaffold": str(i % 23),
                "neighbors": [1, 2, 5],
            }
            for i in range(500)
        ]
        for budget in (1, 2, 4, 30, 150, 500, 501):

            def select(limit):
                g = hierarchy_plan(rows, limit)
                selected = []
                value = None
                while True:
                    try:
                        r, _ = g.send(value)
                    except StopIteration:
                        break
                    selected.append(r["id"])
                    value = -float(r["id"]) if len(selected) % 4 else None
                return selected

            result = select(budget)
            self.assertEqual(result, select(budget))
            self.assertEqual(len(set(result)), min(500, budget))
            self.assertEqual(len(result), len(set(result)))
        self.assertIsNone(replay(rows, {"0": -1}))
        few = {r["id"]: None for r in rows}
        few["0"] = -1
        self.assertFalse(replay(rows, few)["passed"])
        timed = replay(rows, few, {key: 2.0 for key in few})
        self.assertEqual(timed["summary"]["hierarchy_seconds"]["worst"], 300)
        self.assertEqual(timed["summary"]["recall"]["worst"], min(r["recall"] for r in timed["runs"]))
        for trial in timed["runs"]:
            self.assertEqual(trial["full_seconds"], 1000)
            self.assertEqual(trial["hierarchy_seconds"], 300)

    def test_medium_gate_requires_three_distinct_targets_and_matching_pocket(self):
        request = {
            "version": "abcd",
            "category": "drug",
            "profile": "standard",
            "exhaustiveness": 1,
            "padding": 4,
            "size": 500,
            "strategy": "full",
            "group": None,
            "accession": "A",
            "pocket": 10,
        }
        from library_search import SEEDS
        passed = json.dumps(dict(passed=True, policy=POLICY, panel=500, budget=150, top=25,
                                 valid=400, runs=[dict(seed=s, recall=0.8) for s in SEEDS]))
        with (
            TemporaryDirectory() as folder,
            patch.object(library_runs, "RUNS", Path(folder)),
        ):
            library_runs.initialize()

            def add(job, **changes):
                with library_runs.database() as db:
                    db.execute(
                        "INSERT INTO runs(id,request,status,validation) VALUES(?,?,'complete',?)",
                        (job, json.dumps(request | changes), passed),
                    )

            add("a")
            add("b", accession="B", pocket=11)
            add("a2", pocket=13)
            add("branch", accession="C", pocket=12, group=1)
            self.assertFalse(library_runs.validated(request))
            add("c", accession="C", pocket=12)
            self.assertTrue(library_runs.validated(request))
            self.assertFalse(library_runs.validated(request | {"pocket": 14}))
            self.assertFalse(library_runs.validated(request | {"profile": "strict"}))

    def test_recovery_preserves_active_worker(self):
        with (
            TemporaryDirectory() as folder,
            patch.object(library_runs, "RUNS", Path(folder) / "runs"),
        ):
            library_runs.initialize()
            with library_runs.database() as db:
                db.executemany(
                    "insert into runs (id,request,status) values(?, '{}','running')",
                    [("a" * 32,), ("b" * 32,), ("../outside",)],
                )
            with (library_runs.RUNS / ("a" * 32 + ".lock")).open("a") as lease:
                acquire(lease)
                library_runs.initialize()
                self.assertEqual(library_runs.getjob("a" * 32)["status"], "running")
                self.assertEqual(library_runs.getjob("b" * 32)["status"], "paused")
                self.assertFalse((Path(folder) / "outside.lock").exists())
