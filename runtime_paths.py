"""Local installation paths and advisory locks held until the file is closed."""

import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("POCKETDOCK_DATA", ROOT / "data")).resolve()
VINA = ROOT / "tools" / ("vina.exe" if os.name == "nt" else "vina")
VERSION = "0.3.0-rc.42"

# Only the team's frozen v3 is eligible for automatic replacement.
V3_VERSION = "a716e4fa4a4a4913"
LIBRARY_VERSION = "8b9352ba791b9c81"
LIBRARY_ZIP_NAME = "PocketDock-Library-v4.zip"
LIBRARY_ZIP_SHA256 = "e4eb45d1f5e4db5906638f69376ecdbf8ae956187b540fa3568a9c120e412b7b"
LIBRARY_ZIP_LIMIT = 4_000_000

if os.name != "nt":
    import fcntl


def acquire(handle, *, shared=False, wait=True):
    if os.name != "nt":
        flag = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(handle, flag if wait else flag | fcntl.LOCK_NB)
        return
    import portalocker

    flag = portalocker.LOCK_SH if shared else portalocker.LOCK_EX
    while True:
        try:
            portalocker.lock(handle, flag | portalocker.LOCK_NB)
            return
        except portalocker.exceptions.AlreadyLocked as exc:
            if not wait:
                raise BlockingIOError("파일 사용 중") from exc
            time.sleep(0.1)
