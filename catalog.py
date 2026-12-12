"""Install the public HOTPocket v2 data and build the local search catalog."""

import csv
import gzip
import hashlib
import re
import sqlite3
import tarfile
import tempfile
import time
from contextlib import closing
from pathlib import Path

from downloads import duration, monitor, receive
from runtime_paths import DATA
from runtime_paths import ROOT as ROOT

CACHE = DATA / "cache"
DB = DATA / "catalog.sqlite"
ARCHIVE = CACHE / "hotpocket_csvs.tar.gz"
HUMAN = CACHE / "human.tsv.gz"
KNOWN = CACHE / "all_pocket_preds.tar.gz"
KNOWN_URL = (
    "https://zenodo.org/records/17653326/files/all_pocket_preds.tar.gz?download=1"
)
ZENODO = "https://zenodo.org/records/17653326/files/hotpocket_csvs.tar.gz?download=1"
UNIPROT = (
    "https://rest.uniprot.org/uniprotkb/stream?query=(organism_id:9606)%20AND%20(reviewed:true)"
    "&fields=accession,gene_names,protein_name&format=tsv&compressed=true"
)
DIGEST = "e7d0092a6145a13f1389a6ff372d66c6"


def fetch(url, path, label=None):
    if path.exists():
        if label:
            print(f"{label} · {path.name} 저장된 파일 사용", flush=True)
        return
    checks = {ARCHIVE: DIGEST, KNOWN: "cefd927bddeebb266cd8e7a3e3379ba3"}
    receive(url, path, checksum=checks.get(path), label=label)


def connect():
    db = sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def find_csv(archive, name):
    with monitor(f"  압축 파일에서 {name} 찾는 중"):
        for item in archive:
            if Path(item.name).name == name:
                return item
    raise ValueError(f"압축 파일에 {name} 없음")


def csv_rows(archive, item, label):
    with archive.extractfile(item) as source, monitor(label) as update:
        for count, row in enumerate(csv.DictReader(line.decode("utf-8") for line in source), 1):
            if count % 10000 == 0:
                update(source.tell(), item.size)
            yield row


def add_observed(db):
    humans = {row[0] for row in db.execute("SELECT acc FROM proteins")}
    sites = set()
    mapping = set()
    with tarfile.open(KNOWN, "r|gz") as archive:
        item = find_csv(archive, "known_pockets.csv")
        for row in csv_rows(archive, item, "  관찰 포켓 CSV 읽기"):
            acc, sid, chain, ligand = (
                row[k].strip() for k in ("uniprot", "pdb", "chain", "ligand id")
            )
            if acc not in humans or not re.fullmatch(r"[A-Z0-9]{1,5}", ligand):
                continue
            residues = " ".join(
                f"{chain}-{r}"
                for r in row["binding site residues, pdb numbering"].split()
            )
            if not residues:
                continue
            mapping.add((acc, sid))
            sites.add((sid, ligand, residues))
    if not sites:
        raise ValueError("BioLiP2 관찰 포켓을 읽지 못했습니다.")
    with monitor("  관찰 포켓 저장"):
        db.executemany(
            "INSERT INTO pockets(kind,sid,method,label,residues) VALUES('PDB',?,'BioLiP2',?,?)",
            sorted(sites),
        )
        db.executemany(
            "INSERT OR IGNORE INTO structures VALUES(?,'PDB',?)", sorted(mapping)
        )
        db.executemany("INSERT INTO observed VALUES(?,?)", sorted(mapping))
    print(f"  관찰 포켓 {len(sites):,}개 등록 완료", flush=True)


def build():
    start = time.monotonic()
    fetch(ZENODO, ARCHIVE, "[1/7] 예측 포켓")
    fetch(UNIPROT, HUMAN, "[2/7] 단백질 목록")
    fetch(KNOWN_URL, KNOWN, "[3/7] 관찰 포켓")
    print("[4/7] 자료 검증 및 단백질 목록 등록", flush=True)
    with monitor("  포켓 파일 체크섬 검증"):
        with KNOWN.open("rb") as f:
            if (
                hashlib.file_digest(f, "md5").hexdigest()
                != "cefd927bddeebb266cd8e7a3e3379ba3"
            ):
                raise ValueError("Invalid BioLiP2 archive checksum")
        with ARCHIVE.open("rb") as f:
            if hashlib.file_digest(f, "md5").hexdigest() != DIGEST:
                raise ValueError(f"Zenodo checksum mismatch: {ARCHIVE}")
    with tempfile.NamedTemporaryFile(dir=DATA, suffix=".sqlite", delete=False) as f:
        staging = Path(f.name)
    try:
        with closing(sqlite3.connect(staging)) as db:
            db.executescript("""
                PRAGMA journal_mode=OFF;
                PRAGMA synchronous=OFF;
                CREATE TABLE proteins(acc TEXT PRIMARY KEY, genes TEXT, name TEXT);
                CREATE TABLE pockets(id INTEGER PRIMARY KEY, kind TEXT, sid TEXT, method TEXT,
                                     label TEXT, score REAL, confidence REAL, residues TEXT);
                CREATE TABLE observed(acc TEXT, sid TEXT, PRIMARY KEY(acc,sid));
                CREATE TABLE structures(acc TEXT, kind TEXT, sid TEXT, PRIMARY KEY(acc,kind,sid));
            """)
            with monitor("  단백질 목록 등록"):
                with gzip.open(HUMAN, "rt") as fh:
                    rows = csv.reader(fh, delimiter="\t")
                    next(rows)
                    db.executemany("INSERT INTO proteins VALUES(?,?,?)", rows)
            mappings = set()
            seen = 0
            print("[5/7] 예측 포켓 압축 해제 및 등록", flush=True)
            with tarfile.open(ARCHIVE, "r|gz") as archive:
                item = find_csv(archive, "proteome_hotpocket_embs_NN_score.csv")
                batch = []
                for row in csv_rows(archive, item, "  예측 포켓 CSV 읽기"):
                    kind, sid = row["structure type"], row["structure id"]
                    for acc in re.findall(r"[A-Z0-9]{6,10}", row["uniprot id"]):
                        mappings.add((acc, kind, sid))
                    batch.append(
                        (
                            kind,
                            sid,
                            row["contributing method name"],
                            row["pocket id"],
                            float(row["embs NN score"]),
                            float(row["avg confidence"]),
                            row["pocket res"],
                        )
                    )
                    seen += 1
                    if len(batch) == 10000:
                        db.executemany(
                            "INSERT INTO pockets VALUES(NULL,?,?,?,?,?,?,?)", batch
                        )
                        batch.clear()
                db.executemany(
                    "INSERT INTO pockets VALUES(NULL,?,?,?,?,?,?,?)", batch
                )
            if seen < 2400000:
                raise ValueError(f"Incomplete HOTPocket catalog: {seen}")
            with monitor("  예측 포켓 구조 정보 저장"):
                db.executemany("INSERT INTO structures VALUES(?,?,?)", sorted(mappings))
            print(f"  예측 포켓 {seen:,}개 등록 완료", flush=True)
            print("[6/7] 관찰 포켓 압축 해제 및 등록", flush=True)
            add_observed(db)
            with monitor("[7/7] 검색 색인 생성 및 데이터베이스 저장"):
                db.execute("CREATE INDEX pocket_structure ON pockets(kind,sid,score DESC)")
                db.execute("CREATE INDEX protein_structure ON structures(kind,sid)")
                db.commit()
        with monitor("  데이터베이스 파일 교체"):
            staging.replace(DB)
        print(f"  단백질 목록과 포켓 자료 준비 완료 · 7/7 · 총 {duration(time.monotonic() - start)}", flush=True)
    finally:
        staging.unlink(missing_ok=True)


if __name__ == "__main__":
    build()
