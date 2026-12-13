"""Offline evidence matching and QSAR materialisation for the v4 library builder."""

import csv
import gzip
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import openpyxl
import sklearn
from rdkit import Chem, rdBase

import library_qsar as qsar
from library_sources import SOURCE, download

TDC = {
    "ames": 4259564,
    "skin_reaction": 4259609,
    "herg_karim": 6822246,
    "dili": 4259585,
    "carcinogens_lagunin": 4259570,
    "cyp3a4_veith": 4259582,
    "cyp2d6_veith": 4259580,
    "cyp2c9_veith": 4259577,
}
FILES = {
    name + ".tab": f"https://dataverse.harvard.edu/api/access/datafile/{fid}"
    for name, fid in TDC.items()
}
HPPT = "hppt_database_14feb2023.xlsx"
FILES.update(
    {
        HPPT: "https://ntp.niehs.nih.gov/iccvam/methods/immunotox/hppt/" + HPPT,
        "dilirank2.xlsx": "https://www.fda.gov/media/113052/download?attachment",
        "skin_irritation.xlsx": "https://raw.githubusercontent.com/taraponglab/irritationrnn/main/dataset/irritation_dataset.xlsx",
        "toxcast_data.csv.gz": "https://deepchemdata.s3-us-west-1.amazonaws.com/datasets/toxcast_data.csv.gz",
    }
)


def collect():
    for name, url in FILES.items():
        download(url, name)


def worksheet(path, tabs):
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for title in tabs:
            rows = iter(book[title].values)
            if title == "version 2":
                next(rows)
            fields = next(rows)
            for row in rows:
                yield dict(zip(fields, row))
    finally:
        book.close()


def records(key):
    if key in TDC:
        with (SOURCE / (key + ".tab")).open(encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter="\t"):
                yield r["Drug"], float(r["Y"])
    elif key == "hppt":
        for r in worksheet(SOURCE / HPPT, ["HPPT Data"]):
            yield r["SMILES"], {"Active": 1, "Inactive": 0}[r["Call"]]
    elif key == "skin_irritation":
        for r in worksheet(SOURCE / "skin_irritation.xlsx", ["Train", "Test"]):
            yield (
                r["SMILES"],
                {"Irritant": 1, "Non-irritant": 0}[r["GHS classification"]],
            )
    elif key == "cytotoxicity":
        with gzip.open(SOURCE / "toxcast_data.csv.gz", "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                value = r["ATG_XTT_Cytotoxicity_up"]
                if value:
                    yield r["smiles"], float(value)


def normalize(pairs, parent):
    labels = defaultdict(set)
    rejected = 0
    with rdBase.BlockLogs():
        for smiles, value in pairs:
            if value not in (0, 1):
                raise ValueError("이진 독성 레이블이 아닙니다.")
            try:
                if not isinstance(smiles, str) or not smiles.strip():
                    raise ValueError
                smi = Chem.MolToSmiles(parent(smiles))
            except (ValueError, RuntimeError):
                rejected += 1
                continue
            labels[smi].add(int(value))
    if not labels:
        raise ValueError("독성 자료에서 구조를 확인할 수 없습니다.")
    return labels, rejected


def liver_names(rows):
    # FDA supplies names, not structures. No automatic exclusions from a name match.
    by_name = defaultdict(set)
    for r in rows:
        for product in r["offers"]:
            by_name[product["name"].strip().casefold()].add(r["id"])
    matched = defaultdict(list)
    for entry in worksheet(SOURCE / "dilirank2.xlsx", ["version 2"]):
        names = by_name.get(entry["CompoundName"].strip().casefold(), ())
        if len(names) == 1:
            matched[next(iter(names))].append(
                {
                    "id": entry["LTKBID"],
                    "concern": entry["vDILI-Concern"],
                    "name": entry["CompoundName"],
                }
            )
    return matched


def annotate(rows, parent, hashes):
    reports = {}
    matches = liver_names(rows)
    queries = [r["smiles"] for r in rows]
    metadata = {
        "model": qsar.VERSION,
        "sklearn": sklearn.__version__,
        "domain": qsar.DOMAIN,
        "high": qsar.HIGH,
        "endpoints": reports,
    }
    key = hashlib.sha256(
        json.dumps([metadata, hashes, rdBase.rdkitVersion], sort_keys=True).encode()
    )
    for path in (Path(__file__), Path(qsar.__file__)):
        key.update(path.read_bytes())
    version = key.hexdigest()[:16]
    metadata["version"] = version
    for r in rows:
        r["predictions"] = {}
        r["model_version"] = version
        r["dilirank"] = matches.get(r["id"], [])
    for endpoint in [*TDC, "hppt", "skin_irritation", "cytotoxicity"]:
        print("QSAR", endpoint, flush=True)
        labels, rejected = normalize(records(endpoint), parent)
        report, estimates = qsar.predict(labels, queries)
        reports[endpoint] = dict(report, rejected=rejected)
        for r in rows:
            smi = r["smiles"]
            if smi in labels:
                r["tox"][endpoint] = sorted(labels[smi])
            elif smi in estimates:
                r["predictions"][endpoint] = estimates[smi]
        print(endpoint, report.get("warning"), report["can_hold"], flush=True)
    qsar.features.cache_clear()
    return metadata
