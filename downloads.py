"""Publish validated downloads only after closing the staging file on Windows."""

import gzip
import hashlib
import time
import threading
from contextlib import contextmanager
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


def duration(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes}분 {seconds:02d}초" if minutes else f"{seconds}초"


def progress_text(done, total, elapsed, idle):
    amount = f"{done / 1e6:.2f} MB"
    if total and total >= done:
        percentage = 100 if done == total else min(99.9, 100 * done / total)
        filled = 10 * done // total
        bar = "#" * filled + "-" * (10 - filled)
        amount = f"[{bar}] {percentage:.1f}%  {amount} / {total / 1e6:.2f} MB"
    if idle >= 12:
        return f"{amount} · {duration(idle)} 동안 새 데이터 대기 중"
    if not done or elapsed <= 0:
        return f"응답 대기 중 · {duration(elapsed)} 경과"
    rate = done / elapsed
    speed = f"{rate / 1e6:.2f} MB/s" if rate >= 1e5 else f"{rate / 1000:.1f} KB/s"
    if total and total > done:
        return f"{amount} · {speed} · 약 {duration(max(1, round((total-done)/rate)))} 남음"
    return f"{amount} · {speed} · {duration(elapsed)} 경과"


@contextmanager
def monitor(label):
    """Keep the console responsive even while a network read or SQLite call blocks."""
    start = time.monotonic()
    stopped = threading.Event()
    sample = None

    def update(done, total=None):
        nonlocal sample
        sample = (done, total, time.monotonic())

    def report():
        while not stopped.wait(3):
            now = time.monotonic()
            current = sample
            if current is None:
                message = duration(now - start) + " 경과"
            else:
                done, total, last = current
                message = progress_text(done, total, now - start, now - last)
            print(f"{label} · {message}", flush=True)

    print(label, flush=True)
    thread = threading.Thread(target=report, daemon=True)
    thread.start()
    try:
        yield update
    finally:
        stopped.set()
        thread.join()


def download_stream(url, headers, temp, progress):
    with requests.get(url, headers=headers, stream=True, timeout=(15, 120)) as resp:
        resp.raise_for_status()
        total = None
        if progress and resp.headers.get("Content-Encoding", "identity").lower() == "identity":
            size = resp.headers.get("Content-Length", "")
            if size.isdecimal():
                total = int(size)
        with temp.open("wb") as out:
            for block in resp.iter_content(65536 if progress else 1 << 20):
                out.write(block)
                if progress and block:
                    progress(out.tell(), total)
            return out.tell()


def receive(url, path, *, checksum=None, headers=None, label=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(3):
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temp = Path(file.name)
        try:
            if label:
                with monitor(f"{label} · {path.name} 다운로드") as update:
                    update(0)
                    size = download_stream(url, headers, temp, update)
                with monitor(f"  {path.name} · {size / 1e6:.2f} MB 수신 · 파일 확인 중"):
                    verify(temp, path.suffix, checksum)
            else:
                download_stream(url, headers, temp, None)
                verify(temp, path.suffix, checksum)
            temp.replace(path)
            if label:
                print(f"  100% · {path.name} 저장 완료", flush=True)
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
            if label:
                print(f"  {path.name} 다운로드 또는 검증 실패 · {2**attempt}초 후 재시도 ({attempt+2}/3)", flush=True)
            time.sleep(2**attempt)
        finally:
            temp.unlink(missing_ok=True)
