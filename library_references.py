"""Annotate verified vendor structures against pinned public reference data."""

import csv
import gzip
import io
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict

import requests

from library_sources import SOURCE, download

COCONUT = (
    "https://coconut.s3.uni-jena.de/prod/downloads/2026-12/coconut_csv_lite-12-2026.zip"
)
CHEMBL = "https://ftp.ebi.ac.uk/pub/databases/chembl/ChEMBLdb/releases/chembl_36/chembl_36_chemreps.txt.gz"
GLOSSARY = "https://publications.europa.eu/resource/celex/32025D1175"


def annotate(rows):
    by_id = {r["id"]: r for r in rows}
    csv.field_size_limit(1 << 26)
    with (
        zipfile.ZipFile(download(COCONUT, COCONUT.split("/")[-1])) as z,
        z.open("coconut_csv_lite-12-2026.csv") as stream,
    ):
        for entry in csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8")):
            r = by_id.get(entry["standard_inchi_key"])
            if r is not None:
                r["coconut"] = entry["identifier"]
                if "natural" not in r["tags"]:
                    r["tags"].append("natural")
    with gzip.open(download(CHEMBL, CHEMBL.split("/")[-1]), "rt") as stream:
        for entry in csv.DictReader(stream, delimiter="\t"):
            r = by_id.get(entry["standard_inchi_key"])
            if r is not None and "chembl" not in r:
                r["chembl"] = entry["chembl_id"]
                r["tags"].append("chembl")
    path = SOURCE / "eu-glossary-2025.html"
    if not path.exists():
        response = requests.get(
            GLOSSARY,
            headers={"Accept": "application/xhtml+xml", "Accept-Language": "en"},
            timeout=60,
        )
        response.raise_for_status()
        ET.fromstring(response.content)
        path.write_bytes(response.content)
    by_name = defaultdict(list)
    for r in rows:
        by_name[r["name"].strip().casefold()].append(r)
    for tr in ET.parse(path).getroot().iter("{http://www.w3.org/1999/xhtml}tr"):
        cells = ["".join(td.itertext()).strip() for td in tr]
        if len(cells) == 2 and cells[0].isdigit():
            matches = by_name.get(cells[1].casefold(), [])
            if len(matches) == 1 and "inci" not in matches[0]:
                matches[0]["inci"] = cells[1]
                matches[0]["tags"].append("cosmetic")
    return {"coconut": COCONUT, "chembl": CHEMBL, "inci": GLOSSARY}
