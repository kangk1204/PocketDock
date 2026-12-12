"""Finish a Windows installation while the launcher owns the startup lock."""

import os
import re
import stat
import uuid
from pathlib import Path


def linked(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def release(folder):
    match = re.fullmatch(r"([0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+)-[a-f0-9]{24}", folder.name)
    if not match or linked(folder) or not folder.is_dir():
        return None
    for name in ("runtime_paths.py", "launcher.py", "requirements.lock", "PocketDock.cmd", "tools/uv.exe"):
        path = folder / name
        if not path.is_file() or linked(path):
            return None
    version = match[1]
    if f'VERSION = "{version}"' not in (folder / "runtime_paths.py").read_text("utf-8").splitlines():
        return None
    if "launcher.py" not in (folder / "PocketDock.cmd").read_text("utf-8"):
        return None
    return tuple(map(int, re.findall(r"[0-9]+", version)))


def app_only(folder, current, nested=False):
    for item in folder.iterdir():
        if linked(item):
            return False
        counterpart = current / item.name
        if item.is_dir():
            if not nested and item.name in {".venv", "__pycache__"}:
                continue
            if not counterpart.is_dir() or not app_only(item, counterpart, nested=True):
                return False
        elif not counterpart.is_file():
            return False
    return True


def shortcut(home, desktop):
    from win32com.client.dynamic import Dispatch

    shell = Dispatch("WScript.Shell")
    temp = desktop / f"PocketDock-{uuid.uuid4().hex}.lnk"
    try:
        link = shell.CreateShortcut(str(temp))
        link.TargetPath = str(home / "PocketDock.cmd")
        link.WorkingDirectory = str(home)
        link.Save()
        if Path(shell.CreateShortcut(str(temp)).TargetPath) != home / "PocketDock.cmd":
            raise OSError("Shortcut target mismatch")
        os.replace(temp, desktop / "PocketDock RC.lnk")
    finally:
        temp.unlink(missing_ok=True)


def recycle(folder):
    from win32com.shell import shell, shellcon
    import pythoncom

    operation = pythoncom.CoCreateInstance(
        shell.CLSID_FileOperation, None, pythoncom.CLSCTX_ALL, shell.IID_IFileOperation
    )
    # Request recycling explicitly. Never retry by deleting the directory directly.
    operation.SetOperationFlags(shellcon.FOF_SILENT | shellcon.FOF_NOERRORUI |
                                shellcon.FOF_ALLOWUNDO | shellcon.FOF_NOCONFIRMATION |
                                0x00080000)  # FOFX_RECYCLEONDELETE
    item = shell.SHCreateItemFromParsingName(str(folder), None, shell.IID_IShellItem)
    operation.DeleteItem(item)
    operation.PerformOperations()
    if folder.exists():
        reason = "작업 취소" if operation.GetAnyOperationsAborted() else "폴더가 남아 있음"
        raise OSError(reason)


def update(home, data, local, desktop):
    base = local / "Programs" / "PocketDockRC"
    if (not local.is_absolute() or home.parent != base or base.resolve() != base
            or linked(base) or data.resolve().is_relative_to(base)):
        raise ValueError("Unexpected install location")
    current = release(home)
    if not current:
        raise ValueError("Unknown installation")
    shortcut(home, desktop)
    deferred = []
    for folder in base.iterdir():
        try:
            old = release(folder)
            if old and old < current and app_only(folder, home):
                recycle(folder)
                print("이전 버전을 휴지통으로 옮겼습니다.", folder.name, flush=True)
        except Exception as exc:
            deferred.append(f"{folder.name} ({str(exc) or type(exc).__name__})")
    if deferred:
        print("새 버전은 실행 중입니다. 이전 설치 폴더의 휴지통 이동은 보류했습니다.",
              *deferred, sep="\n  ", flush=True)


def finish(home, data):
    import pythoncom
    from win32com.shell import shell, shellcon

    pythoncom.CoInitialize()
    try:
        desktop = shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0)
        if not desktop:
            raise OSError("Desktop unavailable")
        update(home, data, Path(os.environ["LOCALAPPDATA"]), Path(desktop))
    finally:
        pythoncom.CoUninitialize()
