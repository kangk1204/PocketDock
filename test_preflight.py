"""Exercise catalog triage offline, including unavailable and failed results."""
import csv
import io
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

import app
import catalog
import preflight
import screening


class PreflightTests(TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        path = Path(root) / "catalog.sqlite"
        self.enterContext(patch.object(catalog, "DB", path))
        self.enterContext(patch.object(preflight, "DB", path))
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE proteins(acc, genes, name);
            CREATE TABLE structures(acc, kind, sid);
            CREATE TABLE pockets(id INTEGER PRIMARY KEY, kind, sid, method, label, score, confidence, residues);
            INSERT INTO proteins VALUES ('Q02413','DSG1','Desmoglein-1 (test)'),
                ('P10451','SPP1','Osteopontin'),('O60885','BRD4','BRD4');
            INSERT INTO structures VALUES ('Q02413','AF2','Q02413'),('O60885','PDB','test');
        """)
        rows = [(i, "AF2", "Q02413", "prank", str(i), .4 if i < 10 else .5, 79, "a b c d e")
                for i in range(1, 15)]
        rows.extend([(15, "PDB", "test", "BioLiP2", "GOL", None, None, "a b c d e"),
                     (16, "PDB", "test", "prank", "=test", .5, None, "a b c d e"),
                     (17, "PDB", "test", "prank", "x", .8, None, "a a b c d")])
        db.executemany("INSERT INTO pockets VALUES (?,?,?,?,?,?,?,?)", rows)
        db.commit()
        db.close()

    def test_count_once_and_block_before_submission(self):
        info = app.coverage("Q02413")
        self.assertEqual((info["structures"], info["pockets"], info["passed"]), (1, 14, 0))
        self.assertEqual([r["count"] for r in info["reasons"]], [9, 5])
        self.assertEqual(app.coverage("O60885")["passed"], 1)
        self.assertEqual(app.coverage("P10451")["pockets"], 0)
        with patch.object(app, "dispatch_job") as queue, patch.object(app, "geometry") as geometry:
            for mode in ("auto", "all"):
                with self.assertRaises(HTTPException) as error:
                    app.submit(app.Run(accession="Q02413", mode=mode, ligand="CCO", format="smiles"))
                self.assertEqual(error.exception.status_code, 422)
                self.assertIn("사전 통과 0개", error.exception.detail)
            queue.assert_not_called()
            geometry.assert_not_called()

    def test_manual_keeps_mapping_check(self):
        with patch.object(app, "geometry", side_effect=ValueError("mapping")) as geometry:
            with self.assertRaisesRegex(ValueError, "mapping"):
                app.submit(app.Run(accession="Q02413", pocket=1, ligand="CC", format="smiles"))
            geometry.assert_called_once_with("Q02413", 1)

    def test_filters_and_full_csv(self):
        def rows(acc="Q02413", query="", status="all", why=""):
            return preflight.rows(acc, query, status, "score", "desc", why)
        self.assertEqual([r["id"] for r in rows()][:5], list(range(10, 15)))
        self.assertEqual(len(list(rows(why=app.coverage("Q02413")["reasons"][0]["reason"]))), 9)
        self.assertEqual([r["id"] for r in rows(query="#14")], [14])
        data = "".join(preflight.export(rows("O60885", status="passed")))
        result = list(csv.DictReader(io.StringIO(data.lstrip("\ufeff"))))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["label"], "'=test")
        self.assertEqual(result[0]["confidence"], "")
        self.assertEqual(result[0]["status"], "passed")

    def test_outcomes_identify_distinct_stages(self):
        state = dict(stopped=False, download_failed=0, failed=0, catalog_passed=0, docked=0)
        messages = {screening.outcome(dict(state, **change)) for change in [
            {}, {"catalog_passed": 2}, {"failed": 1}, {"download_failed": 1, "failed": 1},
            {"catalog_passed": 2, "docked": 2}, {"stopped": True}
        ]}
        self.assertEqual(len(messages), 6)
