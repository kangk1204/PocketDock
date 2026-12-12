import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import launcher
import windows_update as updater


class WindowsUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local = Path(tmp.name).resolve()
        self.base = self.local / "Programs" / "PocketDockRC"
        self.home = self.install(11)
        self.desktop = self.local / "바탕 화면"
        self.desktop.mkdir()
        self.data = self.local / "PocketDock" / "data"
        self.data.mkdir(parents=True)
        (self.data / "notes").write_text("keep")
        self.args = self.home, self.data, self.local, self.desktop

    def install(self, number, suffix="ba5126285a490beb90e82efb"):
        version = f"0.3.0-rc.{number}"
        folder = self.base / f"{version}-{suffix}"
        (folder / "tools").mkdir(parents=True)
        for name in ("launcher.py", "tools/uv.exe", "requirements.lock"):
            (folder / name).touch()
        (folder / "PocketDock.cmd").write_text("python launcher.py")
        (folder / "runtime_paths.py").write_text(f'VERSION = "{version}"')
        return folder

    @patch.object(updater, "shortcut")
    def test_upgrade(self, shortcut):
        older = [self.install(9), self.install(10)]
        self.install(11, "1" * 24)
        self.install(12)
        self.install(8).joinpath("data").mkdir()
        self.install(7).joinpath("tools", "report.xlsx").touch()
        self.install(6).joinpath("runtime_paths.py").write_text('VERSION = "other"')
        self.install(5).joinpath("notes.txt").touch()
        self.install(4, "invalid")
        self.install(4, "abcdef012345")
        self.install(4, "1" * 25)
        self.install(3).joinpath("launcher.py").unlink()

        def move(folder):
            shortcut.assert_called_once_with(self.home, self.desktop)
            folder.rename(self.local / folder.name)

        with patch.object(updater, "recycle", side_effect=move) as recycle:
            updater.update(*self.args)
            updater.update(*self.args)
        self.assertCountEqual([call.args[0] for call in recycle.call_args_list], older)
        self.assertEqual((self.data / "notes").read_text(), "keep")

    @patch.object(updater, "recycle")
    @patch.object(updater, "shortcut", side_effect=OSError)
    def test_failed_shortcut_or_unsafe_path(self, shortcut, recycle):
        old = self.install(10)
        with self.assertRaises(ValueError):
            updater.update(self.home, old / "data", self.local, self.desktop)
        with self.assertRaises(OSError):
            updater.update(*self.args)
        shortcut.assert_called_once()
        recycle.assert_not_called()

    @patch.object(updater, "recycle", side_effect=PermissionError)
    @patch.object(updater, "shortcut")
    def test_locked_folder(self, shortcut, recycle):
        old = self.install(10)
        updater.update(*self.args)
        recycle.assert_called_once_with(old)
        self.assertTrue(old.exists())

    @patch.object(launcher.webbrowser, "open")
    @patch.object(launcher, "running")
    @patch.object(updater, "finish")
    def test_only_healthy_install(self, finish, running, browser):
        stop = Mock()
        stop.is_set.return_value = False
        server = Mock(started=False)
        launcher.open_when_ready(server, stop, True)
        running.assert_not_called()
        server.started = True
        running.return_value = False
        launcher.open_when_ready(server, stop, True)
        running.return_value = True
        launcher.open_when_ready(server, stop, False)
        finish.assert_not_called()
        launcher.open_when_ready(server, threading.Event(), True)
        finish.assert_called_once_with(launcher.ROOT, launcher.DATA)
        self.assertEqual(browser.call_count, 2)

    @unittest.skipUnless(os.name == "nt", "Windows Shell")
    def test_real_windows_shortcut_in_sandbox(self):
        import pythoncom
        from win32com.client.dynamic import Dispatch

        pythoncom.CoInitialize()
        try:
            old = self.install(10)
            updater.shortcut(old, self.desktop)
            updater.shortcut(self.home, self.desktop)
            link = Dispatch("WScript.Shell").CreateShortcut(str(self.desktop / "PocketDock RC.lnk"))
            self.assertEqual(Path(link.TargetPath), self.home / "PocketDock.cmd")
            updater.recycle(old)
            self.assertFalse(old.exists())
        finally:
            pythoncom.CoUninitialize()
