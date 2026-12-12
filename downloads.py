"""Publish validated downloads only after closing the staging file on Windows."""

import gzip
import hashlib
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests


def verify(path, suffix, checksum):
    if not path.stat().st_size:
        raise ValueError("빈 파일")
    if checksum:
        with path.open("rb") as stream:
            if (
                hashlib.file_digest(
                    stream, "sha256" if len(checksum) == 64 else "md5"
                ).hexdigest()
                != checksum
            ):
                raise ValueError("원본 체크섬 불일치")
    elif suffix == ".gz":
        with gzip.open(path) as stream:
            while stream.read(1024 * 1024):
                pass
    elif suffix in (".zip", ".xlsx"):
        with zipfile.ZipFile(path) as archive:
            if not archive.namelist() or archive.testzip():
                raise ValueError("압축 파일 손상")
    elif suffix == ".html":
        ET.parse(path)
    elif suffix in (".tab", ".cif"):
        with path.open("rb") as stream:
            head = stream.readline()
        if not (b"\t" in head if suffix == ".tab" else head.startswith(b"data_")):
            raise ValueError("자료 형식 불일치")


def receive(url, path, *, checksum=None, headers=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(3):
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temp = Path(file.name)
        try:
            with requests.get(
                url, headers=headers, stream=True, timeout=(15, 120)
            ) as resp:
                resp.raise_for_status()
                with temp.open("wb") as out:
                    for block in resp.iter_content(1 << 20):
                        out.write(block)
            verify(temp, path.suffix, checksum)
            temp.replace(path)
            return
        except (
            requests.RequestException,
            OSError,
            EOFError,
            ValueError,
            ET.ParseError,
            zipfile.BadZipFile,
        ):
            if attempt == 2:
                raise
            time.sleep(2**attempt)
        finally:
            temp.unlink(missing_ok=True)
