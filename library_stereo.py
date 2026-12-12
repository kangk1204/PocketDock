"""Audit vendor stereochemistry against ChEMBL without changing frozen panels."""

import csv
import gzip
import json
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from rdkit import Chem, rdBase

from catalog import DATA
from library_references import CHEMBL

DIR = DATA / "libraries"


def audit(rows, stream):
    compounds = {r["id"]: r for r in rows}
    prefixes = {key[:14] for key in compounds}
    matches = defaultdict(dict)
    for entry in csv.DictReader(stream, delimiter="\t"):
        key = entry["standard_inchi_key"]
        if key[:14] in prefixes:
            matches[key[:14]].setdefault(key, entry)
    result = {}
    for key, row in compounds.items():
        mol = Chem.MolFromSmiles(row["smiles"])
        missing = [
            s
            for s in Chem.FindPotentialStereo(mol)
            if s.specified != Chem.StereoSpecified.Specified
        ]
        candidates = matches[key[:14]]
        exact = candidates.get(key)
        entry = {
            "unassigned": len(missing),
            "chembl": exact["chembl_id"] if exact else None,
            "related_keys": len(candidates) - int(bool(exact)),
        }
        if missing:
            entry["status"] = "입체정보 미지정"
        elif exact:
            entry["status"] = "ChEMBL 키 일치"
        elif candidates:
            entry["status"] = "연결 구조만 일치"
        else:
            entry["status"] = "ChEMBL 일치 없음"
        result[key] = entry
    return result


@lru_cache(maxsize=4)
def records(version):
    if len(version) != 16 or any(c not in "0123456789abcdef" for c in version):
        return {}
    path = DIR / f"{version}.stereo.json"
    return json.loads(path.read_text()) if path.exists() else {}


def annotation(version, row):
    return records(version).get(
        row["id"],
        {
            "status": "입체정보 미지정" if row.get("unspecified") else "교차 검토 전",
            "chembl": row.get("chembl"),
        },
    )


def build(version):
    from library_catalog import parent, snapshot

    rows = snapshot(version)["rows"]
    with rdBase.BlockLogs():
        for row in rows:
            for offer in row["offers"]:
                if Chem.MolToInchiKey(parent(offer["smiles"])) != row["id"]:
                    raise ValueError(f"공급 구조 불일치 {offer['sku']}")
    with gzip.open(DATA / "library_sources" / CHEMBL.split("/")[-1], "rt") as stream:
        findings = audit(rows, stream)
    with NamedTemporaryFile("w", dir=DIR, delete=False) as tmp:
        json.dump(findings, tmp, ensure_ascii=False)
    Path(tmp.name).replace(DIR / f"{version}.stereo.json")
    records.cache_clear()
    print(version, Counter(v["status"] for v in findings.values()))


if __name__ == "__main__":
    import sys

    for release in sys.argv[1:] or [(DIR / "current").read_text().strip()]:
        build(release)
