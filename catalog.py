"""Install the public HOTPocket v2 data and build the local search catalog."""

from contextlib import closing
import csv
import gzip
import hashlib
from pathlib import Path
import re
import sqlite3
import tarfile
import tempfile

import requests

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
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


def fetch(url, path):
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        stage = Path(tmp.name)
        try:
            with requests.get(url, stream=True, timeout=(15, 120)) as response:
                response.raise_for_status()
                for chunk in response.iter_content(1024 * 1024):
                    tmp.write(chunk)
            tmp.flush()
            stage.replace(path)
        finally:
            stage.unlink(missing_ok=True)


def connect():
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def add_observed(db):
    humans = {row[0] for row in db.execute("SELECT acc FROM proteins")}
    sites = set()
    mapping = set()
    with tarfile.open(KNOWN, "r|gz") as archive:
        for item in archive:
            if Path(item.name).name != "known_pockets.csv":
                continue
            rows = csv.DictReader(line.decode() for line in archive.extractfile(item))
            for row in rows:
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
            break
    if not sites:
        raise ValueError("BioLiP2 관찰 포켓을 읽지 못했습니다.")
    db.executemany(
        "INSERT INTO pockets(kind,sid,method,label,residues) VALUES('PDB',?,'BioLiP2',?,?)",
        sorted(sites),
    )
    db.executemany(
        "INSERT OR IGNORE INTO structures VALUES(?,'PDB',?)", sorted(mapping)
    )
    db.executemany("INSERT INTO observed VALUES(?,?)", sorted(mapping))
    print(f"Indexed {len(sites):,} observed ligand sites.", flush=True)


def build():
    fetch(ZENODO, ARCHIVE)
    fetch(UNIPROT, HUMAN)
    fetch(KNOWN_URL, KNOWN)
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
            with gzip.open(HUMAN, "rt") as fh:
                rows = csv.reader(fh, delimiter="\t")
                next(rows)
                db.executemany("INSERT INTO proteins VALUES(?,?,?)", rows)
            mappings = set()
            seen = 0
            with tarfile.open(ARCHIVE, "r|gz") as archive:
                for item in archive:
                    if Path(item.name).name != "proteome_hotpocket_embs_NN_score.csv":
                        continue
                    stream = (
                        line.decode("utf-8") for line in archive.extractfile(item)
                    )
                    batch = []
                    for row in csv.DictReader(stream):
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
                    break
            if seen < 2400000:
                raise ValueError(f"Incomplete HOTPocket catalog: {seen}")
            db.executemany("INSERT INTO structures VALUES(?,?,?)", sorted(mappings))
            add_observed(db)
            db.execute("CREATE INDEX pocket_structure ON pockets(kind,sid,score DESC)")
            db.execute("CREATE INDEX protein_structure ON structures(kind,sid)")
            db.commit()
        staging.replace(DB)
        print(f"Indexed {seen:,} HOTPocket predictions.", flush=True)
    finally:
        staging.unlink(missing_ok=True)


if __name__ == "__main__":
    build()
