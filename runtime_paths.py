"""Local installation paths and advisory locks held until the file is closed."""

import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("POCKETDOCK_DATA", ROOT / "data")).resolve()
VINA = ROOT / "tools" / ("vina.exe" if os.name == "nt" else "vina")
VERSION = "0.3.0-rc.1"

if os.name == "nt":
    import portalocker
else:
    import fcntl


def acquire(handle, *, shared=False, wait=True):
    if os.name != "nt":
        flag = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(handle, flag if wait else flag | fcntl.LOCK_NB)
        return
    flag = portalocker.LOCK_SH if shared else portalocker.LOCK_EX
    while True:
        try:
            portalocker.lock(handle, flag | portalocker.LOCK_NB)
            return
        except portalocker.exceptions.AlreadyLocked as exc:
            if not wait:
                raise BlockingIOError("파일 사용 중") from exc
            time.sleep(0.1)
