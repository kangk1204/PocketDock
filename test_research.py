import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException

import projects
from library_excel import replay_summary
from research_backup import backup, restore, INDEX


class ResearchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "연구 자료"
        self.job = uuid4()
        self.folder = self.root / "jobs" / self.job.hex
        self.folder.mkdir(parents=True)
        (self.folder / "request.json").write_text('{"accession":"A","pocket":1}')
        (self.folder / "state.json").write_text('{"status":"complete"}')
        self.zip = self.base / "backup.zip"
        self.out = self.base / "restored"

    def test_note_and_restore(self):
        self.assertEqual(projects.workbench(self.folder)["mode"], "manual")
        with patch.object(projects, "DATA", self.root):
            note = projects.Note(project="연구", memo="first", favorite=True)
            saved = projects.save("workbench", self.job, note)
            self.assertEqual(saved.revision, 1)
            with self.assertRaises(HTTPException) as conflict:
                projects.save("workbench", self.job, note)
            self.assertEqual(conflict.exception.status_code, 409)
        backup(self.root, self.zip)
        restore(self.zip, self.out)
        with patch.object(projects, "DATA", self.out):
            from contextlib import closing
            with closing(projects.connect()) as db:
                record = db.execute("SELECT note FROM notes").fetchone()[0]
                self.assertEqual(projects.Note.model_validate_json(record), saved)
        with self.assertRaises(FileExistsError):
            restore(self.zip, self.out)
        with self.assertRaises(FileExistsError):
            backup(self.root, self.zip)

    def test_invalid_archive(self):
        for name in ("../file", "C:/file", "bad\\file", "CON", "hash-mismatch"):
            with self.subTest(name=name), zipfile.ZipFile(self.zip, "w") as z:
                z.writestr("data/" + name, b"bad")
                z.writestr(INDEX, json.dumps(dict(format=1, files={name:"0"*64})))
            with self.assertRaises(ValueError):
                restore(self.zip, self.out)
            self.assertFalse(self.out.exists())

    def test_replay(self):
        self.assertEqual(replay_summary({}), "")
        value = dict(top=25, runs=[dict(recall=0), dict(recall=0.5)])
        from library_search import POLICY
        value.update(policy=POLICY, panel=1, budget=1)
        self.assertEqual(replay_summary(dict(validation=json.dumps(value))), "")
        from library_search import SEEDS
        value.update(panel=500, budget=150, valid=399,
                     runs=[dict(seed=s, recall=0.25) for s in SEEDS])
        self.assertEqual(replay_summary(dict(validation=json.dumps(value))), "")
        value["valid"] = 400
        self.assertIn("25.0%", replay_summary(dict(validation=json.dumps(value))))

    def test_ligand_labels_bind_to_full_input(self):
        for fmt, prefix in [("smiles", "C" * 50), ("sdf", "sample\n")]:
            first, second = [projects.ligand_label(dict(format=fmt, ligand=prefix + x)) for x in "AB"]
            self.assertNotEqual(first, second)
            self.assertNotIn("\n", first)
            self.assertLess(len(first), 64)
        self.assertEqual(projects.ligand_label({}), "리간드 미기록")

    def test_clintox_frozen_panel_keeps_order_and_distinguishes_conflicts(self):
        import library_catalog as catalog

        def row(values):
            return dict(tags=["drug"], tox={"clinical_failure": values},
                        logS=-3, sa=2, ro5=0, group=1, scaffold="a")

        rows = [row(v) for v in ([1, 0], [1], [0], [])]
        flags = ["임상 독성 실패 기록"]
        frozen = dict(order=[3, 2], excluded=[[0, flags], [1, flags]])
        data = dict(rows=rows, filter_version=3, panels={"drug/standard": frozen})
        with patch.object(catalog, "snapshot", return_value=data):
            accepted, excluded, info = catalog.panel.__wrapped__("mock", "drug", "standard")
        self.assertEqual(accepted, [rows[3], rows[2]])
        self.assertEqual(info["reasons"], {"ClinTox 기록 상충": 1, "ClinTox 독성 표시": 1})
        for r, reasons in excluded:
            self.assertEqual(catalog.profile_reasons(r, "drug", "standard"), reasons)
        self.assertEqual(flags, ["임상 독성 실패 기록"])

    def test_archive_export_preserves_missing_score_and_literal_name(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from library_excel import archive_workbook

        row = dict(cid="id", name="=test", energy=None, status="failed", stage="a", detail="b")
        payload = archive_workbook("job", dict(version="old", accession="ACC"), [row])
        book = load_workbook(BytesIO(payload))
        self.assertEqual(book.active.title, "지표 설명")
        sheet = book["보관 기록"]
        self.assertEqual(sheet["E2"].data_type, "s")
        self.assertIsNone(sheet["G2"].value)

    def test_old_server_is_not_reused(self):
        import launcher
        from io import BytesIO

        response = BytesIO(b'{"app":"PocketDock","version":"old"}')
        with patch.object(launcher.urllib.request, "urlopen", return_value=response):
            with self.assertRaisesRegex(SystemExit, "다른 버전"):
                launcher.running()
