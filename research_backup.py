"""Offline data snapshots. Restore only trusted backups to a new directory."""
import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path, PureWindowsPath

INDEX = "PocketDock-manifest.json"


def validate(name):
    parts = name.split("/")
    if any(p in ("", ".", "..") or p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved()
           or any(c in p for c in '\\:*?"<>|') for p in parts):
        raise ValueError(f"Invalid backup path: {name}")


def transfer(src, dst):
    digest = hashlib.sha256()
    while chunk := src.read(1024 * 1024):
        digest.update(chunk)
        dst.write(chunk)
    return digest.hexdigest()


def inventory(root):
    files = {}
    unique = set()
    for p in root.rglob("*"):
        if p.is_symlink() or getattr(p, "is_junction", lambda: False)():
            raise ValueError(f"Linked path: {p}")
        if not p.is_file() or p.name.endswith((".lock", "-shm")):
            continue
        name = p.relative_to(root).as_posix()
        validate(name)
        if name.casefold() in unique:
            raise ValueError(name)
        unique.add(name.casefold())
        stat = p.stat()
        files[name] = (stat.st_size, stat.st_mtime_ns)
    return files


def backup(root, target):
    root = root.resolve(strict=True)
    if target.resolve().is_relative_to(root):
        raise ValueError("데이터 폴더 밖에 저장하세요.")
    files = inventory(root)
    if not files:
        raise ValueError("백업할 파일이 없습니다.")
    hashes = {}
    with target.open("xb") as output:
        try:
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
                for name in sorted(files):
                    with (root / name).open("rb") as src, z.open("data/" + name, "w", force_zip64=True) as dst:
                        hashes[name] = transfer(src, dst)
                z.writestr(INDEX, json.dumps(dict(format=1, files=hashes)))
            if files != inventory(root):
                raise ValueError("백업 도중 파일이 바뀌었습니다. 앱을 종료하고 다시 시도하세요.")
        except BaseException:
            output.close()
            target.unlink()
            raise


def restore(source, target):
    with zipfile.ZipFile(source) as z:
        meta = json.loads(z.read(INDEX))
        files = meta["files"]
        expected = {INDEX, *("data/" + n for n in files)}
        if (meta["format"] != 1 or not files or len(set(n.casefold() for n in files)) != len(files)
                or len(z.namelist()) != len(expected) or set(z.namelist()) != expected):
            raise ValueError("백업 목록이 일치하지 않습니다.")
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            stage = Path(tmp) / "data"
            for name, digest in files.items():
                validate(name)
                p = stage / name
                p.parent.mkdir(parents=True, exist_ok=True)
                with z.open("data/" + name) as src, p.open("xb") as dst:
                    if transfer(src, dst) != digest:
                        raise ValueError(f"Checksum mismatch: {name}")
            for db in stage.rglob("*.sqlite"):
                with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                    if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                        raise ValueError(db.name)
            if os.path.lexists(target):
                raise FileExistsError(target)
            stage.rename(target)


def main(root):
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--backup", type=Path)
    group.add_argument("--restore", nargs=2, type=Path, metavar=("ZIP", "NEW_FOLDER"))
    args = parser.parse_args()
    try:
        if args.backup:
            backup(root, args.backup)
        else:
            restore(*args.restore)
    except FileExistsError:
        raise SystemExit("같은 이름의 파일이나 폴더가 있습니다. 새 이름을 지정하세요.") from None
    print("완료", args.backup or args.restore[1])


if __name__ == "__main__":
    from runtime_paths import DATA
    main(DATA)
