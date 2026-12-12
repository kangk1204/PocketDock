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
        self.assertIn("자료 없음", replay_summary({}))
        value = dict(top=25, runs=[dict(recall=0), dict(recall=0.5)])
        self.assertIn("25.0%", replay_summary(dict(validation=json.dumps(value))))
