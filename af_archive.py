"""Read exact AlphaFold v1 members from EBI's uncompressed human TAR via HTTP ranges."""

import csv
from functools import lru_cache
import gzip
from pathlib import Path
import re
import tarfile

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

URL = "https://ftp.ebi.ac.uk/pub/databases/alphafold/v1/UP000005640_9606_HUMAN_v1.tar"
TOTAL = 5015930880
ANCHORS = Path(__file__).parent / "tools" / "af2_v1_anchors.tsv"
MEMBER = re.compile(rb"AF-([A-Z0-9]+)-F\d+-model_v1\.(?:cif|pdb)\.gz\x00")
BLOCK = 1024 * 1024


def read_range(start, stop):
    end = min(stop, TOTAL) - 1
    retry = Retry(total=3, backoff_factor=0.4, status_forcelist=[429, 502, 503, 504])
    with requests.Session() as session:
        session.mount("https://", HTTPAdapter(max_retries=retry))
        with session.get(
            URL,
            params={"range": f"{start}-{end}"},
            headers={"Range": f"bytes={start}-{end}"},
            stream=True,
            timeout=(10, 45),
        ) as response:
            response.raise_for_status()
            expected = f"bytes {start}-{end}/{TOTAL}"
            if (
                response.status_code != 206
                or response.headers.get("Content-Range") != expected
            ):
                raise ValueError("AlphaFold v1 원본 파일 범위를 확인할 수 없습니다.")
            return response.content


def headers(raw, offset):
    for m in MEMBER.finditer(raw):
        pos = m.start()
        if (offset + pos) % 512 or pos + 512 > len(raw):
            continue
        try:
            member = tarfile.TarInfo.frombuf(
                raw[pos : pos + 512], encoding="ascii", errors="strict"
            )
        except tarfile.HeaderError:
            continue
        yield m[1].decode(), offset + pos, member.name, member.size


@lru_cache(maxsize=1)
def anchors():
    with ANCHORS.open() as f:
        return [(r[0], int(r[1])) for r in csv.reader(f, delimiter="\t")]


def locate(sid):
    key = f"AF-{sid}-F1-model_v1.cif.gz"
    entries = anchors()
    # The archive has multiple sorted runs (unfragmented and fragmented models).
    # Crossing a run boundary requires a sequential scan of that interval.
    intervals = list(zip(entries, entries[1:] + [("", TOTAL)]))
    possible = [(a, b) for a, b in intervals if a[0] <= sid <= b[0]]
    possible += [
        (a, b) for a, b in intervals if a[0] > b[0] and (sid >= a[0] or sid <= b[0])
    ]
    for (left, lo), (right, hi) in possible:
        hi = min(hi + 512, TOTAL)
        while hi - lo > 0:
            binary = left < right and hi - lo > 2 * BLOCK
            start = ((lo + hi) // 2) // 512 * 512 if binary else lo
            stop = min(start + BLOCK, hi)
            batch = list(headers(read_range(start, stop), start))
            for acc, pos, name, size in batch:
                if name == key:
                    return pos + 512, size
            if binary and batch:
                if sid < batch[0][0]:
                    hi = batch[0][1]
                elif sid > batch[-1][0]:
                    lo = stop
                else:
                    # F1 may precede another fragment of the same accession.
                    left = right
            elif binary:
                left = right
            else:
                lo = stop
    raise ValueError(
        "AlphaFold v1 배포본에서 해당 단백질의 원본 구조를 찾지 못했습니다."
    )


def fetch_cif(sid):
    start, size = locate(sid)
    return gzip.decompress(read_range(start, start + size))
