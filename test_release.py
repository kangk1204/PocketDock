import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import downloads
from library_runs import checked_pose
from runtime_paths import acquire


class ReleaseTests(unittest.TestCase):
    def test_resume_retries_failures_without_erasing_accepted_or_changing_hierarchy(self):
        import json
        import library_runs as runs
        with TemporaryDirectory() as tmp, patch.object(runs, "RUNS", Path(tmp)):
            runs.initialize()
            for strategy in ("full", "diverse", "hierarchy"):
                folder = Path(tmp) / strategy
                folder.mkdir()
                for name in ("receptor.pdbqt", "structure.pdb"):
                    (folder / name).touch()
                req = {"pocket": 123, "strategy": strategy, "budget": 3}
                rows = [dict(id=cid, name=cid, smiles="CC", offers=[], group=1,
                             centrality=1, leaf=0, neighbors=[]) for cid in "abc"]
                with runs.database() as db:
                    db.execute("INSERT INTO runs(id,request,status) VALUES(?,?,'queued')",
                               (strategy, json.dumps(req)))
                    db.executemany("INSERT INTO outcomes(job,cid,status,energy,detail) VALUES(?,?,?,?,?)",
                                   [(strategy, "a", "accepted", -5, "kept"),
                                    (strategy, "b", "failed", None, "old"),
                                    (strategy, "c", "excluded", None, "kept")])
                with (
                    patch.object(runs, "members", return_value=rows),
                    patch.object(runs, "prepare_fixed_run", return_value=(strategy, (None,) * 7)),
                    patch.object(runs, "quarantine", return_value={}),
                    patch.object(runs, "prepare_ligand", side_effect=runs.Excluded("retry")) as prepare,
                    patch.object(runs, "replay", return_value=None),
                ):
                    runs._run(strategy)
                self.assertEqual(runs.getjob(strategy)["status"], "complete", runs.getjob(strategy)["step"])
                outcomes = {r["cid"]: r for r in runs.done_rows(strategy)}
                self.assertEqual(len(outcomes), 3)
                self.assertEqual(outcomes["a"]["energy"], -5)
                self.assertEqual(outcomes["c"]["detail"], "kept")
                if strategy == "hierarchy":
                    prepare.assert_not_called()
                    self.assertEqual(outcomes["b"]["detail"], "old")
                else:
                    prepare.assert_called_once()
                    self.assertEqual(outcomes["b"]["detail"], "retry")
                    self.assertEqual(outcomes["b"]["status"], "excluded")

    def test_fixed_panel_resume_without_windows_symlink_privileges(self):
        import json
        import library_runs as runs

        req = {"pocket": 123, "strategy": "diverse", "budget": 1}
        with (
            TemporaryDirectory() as tmp,
            patch.object(runs, "RUNS", Path(tmp)),
            patch.object(Path, "symlink_to", side_effect=PermissionError("WinError 1314")) as link,
            patch.object(runs, "members", return_value=[{"id": "saved"}]),
            patch.object(runs, "prepare_fixed_run", return_value=("context", (None,) * 7)),
            patch.object(runs, "quarantine", return_value=set()),
        ):
            runs.initialize()
            folder = Path(tmp) / "job"
            folder.mkdir()
            with runs.database() as db:
                db.execute("INSERT INTO runs(id, request, status) VALUES('job', ?, 'queued')", (json.dumps(req),))
                db.execute("INSERT INTO outcomes(job, cid, status, energy) VALUES('job', 'saved', 'accepted', -1.25)")
            (folder / "receptor.pdbqt").write_bytes(b"receptor")
            # Missing structure must fail without removing the checkpoint or leaving partial files.
            runs._run("job")
            self.assertEqual(runs.getjob("job")["status"], "failed")
            (folder / "structure.pdb").write_bytes(b"structure")
            runs.transition("job", "queued", "retry")
            runs._run("job")
            self.assertEqual(runs.getjob("job")["status"], "complete")
            self.assertEqual(runs.done_rows("job")[0]["energy"], -1.25)
            self.assertEqual((folder / "receptor.pdbqt").read_bytes(), b"receptor")
            self.assertEqual((folder / "structure.pdb").read_bytes(), b"structure")
            self.assertFalse(list(folder.glob("tmp*")))
            link.assert_not_called()

    def test_site_progress_is_isolated_and_cleared_on_completion(self):
        import asyncio
        import uuid
        import library_api
        from fastapi import HTTPException
        from unittest.mock import Mock

        app = Mock()
        library_api.register(app, None, None)
        endpoints = {r.endpoint.__name__: r.endpoint for r in app.include_router.call_args.args[0].routes}
        request = uuid.uuid4()
        def status(acc="A", token=request):
            return asyncio.run(endpoints["inspection_progress"](acc, token))

        candidates = [dict(sid=str(i), method="BioLiP2", label="X", kind="PDB",
                           id=i, residues="A B C D E", score=None) for i in range(9)]
        def inspect(row, acc):
            item = status()
            self.assertEqual(item["checked"], row["id"])
            self.assertEqual(item["passed"], row["id"])
            self.assertEqual(item["total"], 9)
            self.assertEqual(status(token=uuid.uuid4()), {})
            self.assertEqual(status("B"), {})
            return (dict(resolution=2, rfree=.24, target_residues=5, residues=5),)

        with patch.object(library_api, "candidates", return_value=candidates), \
                patch.object(library_api, "catalog_check"), \
                patch.object(library_api, "inspect_site", side_effect=inspect) as check:
            choose = endpoints["recommend_site"]
            result = choose("A", request)
            self.assertEqual(result["inspected"], 6)
            self.assertEqual(status(), {})
            self.assertEqual(choose("A", uuid.uuid4()), result)
            self.assertEqual(check.call_count, 6)
            check.side_effect = OSError
            with self.assertRaises(HTTPException):
                choose("B", request)
            self.assertEqual(status("B"), {})

    def test_structure_fetch_without_install_label(self):
        import structures

        with TemporaryDirectory() as folder, patch.object(structures, "CACHE", Path(folder)), patch("catalog.receive") as receive:
            path, url = structures.coordinates("PDB", "4nr8")
            receive.assert_called_once_with(url, path, checksum=None, label=None)
            path.touch()
            structures.coordinates("PDB", "4nr8")
            receive.assert_called_once()

    def test_library_zip_requires_exact_bytes_and_preserves_existing_data(self):
        import io
        import zipfile
        import library_api
        from fastapi import HTTPException

        data = io.BytesIO()
        raw = b'{"procurement":"individual-sku-v1","rows":[{"id":"A"}]}'
        version = hashlib.sha256(raw).hexdigest()[:16]
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("libraries/" + version + ".json", raw)
            archive.writestr("libraries/" + version + ".stereo.json", '{"A":{"status":"ok"}}')
            archive.writestr("libraries/current", version)
        payload = data.getvalue()
        with TemporaryDirectory() as tmp, patch.object(library_api, "DIR", Path(tmp)), patch.object(
            library_api, "LIBRARY_ZIP_SHA256", hashlib.sha256(payload).hexdigest()
        ), patch.object(library_api, "LIBRARY_VERSION", version):
            current = Path(tmp) / "current"
            with self.assertRaises(HTTPException) as bad:
                library_api.install_library(payload + b"!")
            self.assertEqual(bad.exception.status_code, 422)
            self.assertFalse(current.exists())
            old = current.with_name(library_api.V3_VERSION + ".json")
            old.write_bytes(b"frozen")
            current.write_text(library_api.V3_VERSION)
            with patch.object(library_api, "current_version", side_effect=[library_api.V3_VERSION, version]):
                library_api.install_library(payload)
            self.assertEqual(old.read_bytes(), b"frozen")
            self.assertEqual(current.read_text(), version)
            self.assertEqual(library_api.current_version(), version)
            with self.assertRaises(HTTPException) as conflict:
                library_api.install_library(payload)
            self.assertEqual(conflict.exception.status_code, 409)
            self.assertEqual(current.read_text(), version)
            stereo = current.with_name(version + ".stereo.json")
            listing = current.with_name(version + ".json")
            listing.write_bytes(b"initial")
            stereo.write_bytes(b"initial stereo")
            with patch.object(library_api, "STEREO_DIGESTS", {version: "bad"}):
                with self.assertRaises(HTTPException) as failure:
                    library_api.install_library(payload)
                self.assertEqual(failure.exception.status_code, 422)
                self.assertEqual(listing.read_bytes(), b"initial")
                self.assertEqual(stereo.read_bytes(), b"initial stereo")
            library_api._checked_version.cache_clear()
            library_api.install_library(payload)
            for path in (current, listing, stereo):
                path.write_text("damaged")
                self.assertIsNone(library_api.current_version())
                library_api.install_library(payload)
                self.assertEqual(library_api.current_version(), version)
                self.assertIn("damaged", [p.read_text() for p in Path(tmp).glob("recovery-*/" + path.name)])
                path.unlink()
                self.assertIsNone(library_api.current_version())
                library_api.install_library(payload)
                self.assertEqual(library_api.current_version(), version)

    def test_setup_imports_only_verified_team_zip_when_missing(self):
        import launcher
        import library_api
        import os

        with TemporaryDirectory() as tmp, patch.dict(os.environ, POCKETDOCK_SETUP_DIR=tmp), \
                patch.object(launcher, "DATA", Path(tmp)), patch.object(library_api, "DIR", Path(tmp) / "libraries"):
            root = Path(tmp)
            self.enterContext(patch.object(launcher, "ROOT", root))
            current = root / "libraries/current"
            launcher.import_team_library()
            self.assertFalse(current.exists())
            (Path(tmp) / library_api.LIBRARY_ZIP_NAME).write_bytes(b"invalid")
            launcher.import_team_library()
            self.assertFalse(current.exists())
            with patch.object(library_api, "install_library") as install:
                launcher.import_team_library()
                install.assert_called_once_with(b"invalid")
                current.parent.mkdir()
                current.write_text("existing")
                with patch.object(library_api, "current_version", return_value="valid"):
                    launcher.import_team_library()
                install.assert_called_once()
                launcher.import_team_library()
                self.assertEqual(install.call_count, 2)
                self.assertEqual(current.read_text(), "existing")
                (root / "tools").mkdir()
                (root / "tools" / library_api.LIBRARY_ZIP_NAME).write_bytes(b"bundled")
                with patch.object(library_api, "current_version", return_value=library_api.V3_VERSION):
                    launcher.import_team_library()
                install.assert_called_with(b"bundled")
                with patch.object(library_api, "current_version", return_value=library_api.LIBRARY_VERSION):
                    launcher.import_team_library()
                self.assertEqual(install.call_count, 3)

    def test_tampered_pose_or_wrong_selection(self):
        digest = hashlib.sha256(b"pose").hexdigest()
        with patch("library_runs.first_pose_sdf", return_value="sdf") as convert:
            for source in (
                dict(cid="other"),
                dict(pocket=21),
                dict(pose_sha256="wrong"),
            ):
                with self.assertRaises(ValueError):
                    checked_pose({}, source, "pose", "A", 20)
            with self.assertRaises(ValueError):
                checked_pose({"pose_sha256": digest}, None, "changed", "A", 20)
            convert.assert_not_called()
            self.assertEqual(
                checked_pose({"pose_sha256": digest}, None, "pose", "A", 20), "sdf"
            )

    def test_download_failure_preserves_previous_file(self):
        with (
            TemporaryDirectory() as folder,
            patch("downloads.requests.get") as get,
            patch("downloads.time.sleep"),
        ):
            dest = Path(folder) / "한글 경로" / "자료.exe"
            dest.parent.mkdir()
            dest.write_bytes(b"original")
            response = get.return_value.__enter__.return_value
            response.iter_content.return_value = [b"wrong"]
            with self.assertRaises(ValueError):
                downloads.receive("https://example.org", dest, checksum="0" * 64)
            self.assertEqual(get.call_count, 3)
            self.assertEqual(dest.read_bytes(), b"original")
            self.assertEqual(list(dest.parent.iterdir()), [dest])
            downloads.receive(
                "https://example.org",
                dest,
                checksum=hashlib.sha256(b"wrong").hexdigest(),
            )
            self.assertEqual(dest.read_bytes(), b"wrong")

    def test_progress_uses_measured_rate_and_omits_unknown_eta(self):
        text = downloads.progress_text(1_000_000, 4_000_000, 2, 0)
        for part in ("[##--------]", "25.0%", "0.50 MB/s", "약 6초 남음"):
            self.assertIn(part, text)
        unknown = downloads.progress_text(1_000_000, None, 2, 0)
        self.assertNotIn("%", unknown)
        self.assertNotIn("[", unknown)
        self.assertIn("[##########]", downloads.progress_text(10, 10, 2, 0))
        self.assertNotIn("남음", unknown)
        self.assertIn("대기", downloads.progress_text(0, None, 15, 15))
        self.assertNotIn("100.0%", downloads.progress_text(9999, 10000, 2, 0))

    def test_progress_keeps_label_while_waiting(self):
        import threading

        reported = threading.Event()
        def capture(message, **kwargs):
            if "검증 중 · " in message and "경과" in message:
                reported.set()

        with patch("downloads.print", side_effect=capture):
            with downloads.monitor("검증 중"):
                self.assertTrue(reported.wait(6))

    def test_progress_ignores_encoded_transfer_length(self):
        from unittest.mock import Mock

        with TemporaryDirectory() as folder, patch("downloads.requests.get") as get:
            response = get.return_value.__enter__.return_value
            response.iter_content.return_value = [b"ab", b"c"]
            for encoding, expected in [("identity", 3), ("gzip", None)]:
                response.headers = {"Content-Length": "3", "Content-Encoding": encoding}
                progress = Mock()
                downloads.download_stream("https://example.org", {}, Path(folder)/"data", progress)
                progress.assert_called_with(3, expected)

    def test_lock_lifetime(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "저장 상태.lock"
            with path.open("a") as first, path.open("r") as second:
                acquire(first)
                with self.assertRaises(BlockingIOError):
                    acquire(second, shared=True, wait=False)
            with path.open("a") as third:
                acquire(third, wait=False)

    def test_library_startup_reports_worker_failure(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        from fastapi import FastAPI

        import library_api

        app = FastAPI()
        with patch.object(app, "include_router") as register:
            library_api.register(app, None, None)
        routes = register.call_args.args[0].routes
        status = next(r.endpoint for r in routes if r.path.endswith("/build-status"))
        with (
            TemporaryDirectory() as folder,
            patch.object(library_api, "DIR", Path(folder)),
            patch.object(library_api, "SOURCE", Path(folder)),
        ):
            app.state.library_worker = SimpleNamespace(poll=Mock(return_value=None))
            self.assertEqual(status()["stage"], "preparing")
            app.state.library_worker.poll.return_value = 1
            self.assertEqual(status()["stage"], "unavailable")
            (Path(folder) / "current").write_text("test-version")
            self.assertEqual(status()["stage"], "unavailable")
            self.assertIn("손상", status()["detail"])
            with patch.object(library_api, "current_version", return_value="a"*16):
                self.assertEqual(status()["stage"], "ready")

    def test_scope_before_paging_and_scaffold_selection(self):
        import uuid

        from fastapi import FastAPI

        import library_api

        app = FastAPI()
        with patch.object(app, "include_router") as register:
            library_api.register(app, None, None)
        routes = register.call_args.args[0].routes
        results = next(r.endpoint for r in routes if r.path.endswith("/results"))
        rows = [
            dict(
                result_pocket=site,
                result_structure="A",
                scaffold="same",
                tier_rank=i + 1,
                cid=str(i),
                name=name,
            )
            for i, (site, name) in enumerate([(1, "C"), (2, "B"), (1, "A")])
        ]
        with (
            patch("library_api.require"),
            patch("library_runs.result_rows", return_value=rows),
        ):
            job = uuid.uuid4()
            all_rows = results(job, offset=0, pocket=None)
            self.assertEqual([r["name"] for r in all_rows["items"]], ["A", "B", "C"])
            self.assertEqual(
                results(job, offset=0, pocket=None, scaffolds=True)["count"], 2
            )
            selected = results(job, offset=1, pocket=1)
            self.assertEqual(selected["count"], 2)
            self.assertEqual(selected["items"][0]["name"], "A")
