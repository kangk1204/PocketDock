import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import downloads
from library_runs import checked_pose
from runtime_paths import acquire


class ReleaseTests(unittest.TestCase):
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

    def test_lock_lifetime(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "저장 상태.lock"
            with path.open("a") as first, path.open("r") as second:
                acquire(first)
                with self.assertRaises(BlockingIOError):
                    acquire(second, shared=True, wait=False)
            with path.open("a") as third:
                acquire(third, wait=False)
