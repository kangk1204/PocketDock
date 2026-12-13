"""Build the local procurement evidence snapshot from individual vendor listings."""

import argparse
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import lru_cache
from threading import local
from urllib.parse import urlsplit

import openpyxl
import requests
from rdkit import Chem, RDLogger

from catalog import DATA
from runtime_paths import acquire

SOURCE = DATA / "library_sources"
CLINTOX = "https://deepchemdata.s3-us-west-1.amazonaws.com/datasets/clintox.csv.gz"
SHEETS = [
    "20261204-L1400-Natural-Product-Library-96-well.xlsx",
    "20261021-L1300-FDA-approved-Drug-Library-96-well.xlsx",
    "20261204-L1700-Bioactive-Compound-Library-I-96-well.xlsx",
]
TOPICAL = [
    "adapalene",
    "azelaic acid",
    "benzoyl peroxide",
    "hydrocortisone",
    "clotrimazole",
    "miconazole nitrate",
    "ketoconazole",
    "terbinafine hydrochloride",
    "tolnaftate",
    "salicylic acid",
    "tretinoin",
    "tazarotene",
    "dapsone",
    "calcipotriene",
    "pimecrolimus",
    "tacrolimus",
    "metronidazole",
    "ivermectin",
    "desonide",
    "fluocinonide",
    "mometasone furoate",
    "triamcinolone acetonide",
    "betamethasone dipropionate",
    "clobetasol propionate",
    "lidocaine",
    "pramoxine hydrochloride",
    "menthol",
    "camphor",
    "urea",
    "allantoin",
    "resorcinol",
    "dibucaine",
    "docosanol",
    "acyclovir",
    "penciclovir",
    "crisaborole",
    "ruxolitinib phosphate",
    "roflumilast",
    "tavaborole",
    "efinaconazole",
    "sulfacetamide sodium",
    "ciclopirox",
    "diclofenac sodium",
    "naftifine hydrochloride",
    "oxiconazole nitrate",
    "luliconazole",
    "ammonium lactate",
    "doxepin hydrochloride",
    "fluticasone propionate",
    "halobetasol propionate",
    "hydroquinone",
]


def download(url, name):
    file = SOURCE / name
    if file.exists():
        return file
    from downloads import receive
    receive(url, file)
    return file


_sessions = local()


def supplier_session():
    if not hasattr(_sessions, "http"):
        _sessions.http = requests.Session()
    return _sessions.http


def label(name):
    params = {
        "search": f'openfda.route.exact:"TOPICAL" AND openfda.substance_name.exact:"{name.upper()}" AND (indications_and_usage:skin OR indications_and_usage:dermatitis OR indications_and_usage:acne OR indications_and_usage:psoriasis)',
        "limit": 5,
    }
    r = requests.get("https://api.fda.gov/drug/label.json", params=params, timeout=25)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    for v in r.json()["results"]:
        f = v.get("openfda", {})
        if (
            f.get("route") == ["TOPICAL"]
            and len(f.get("substance_name", [])) == 1
            and f["substance_name"][0].lower() == name
            and v.get("set_id")
        ):
            return (
                "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid="
                + v["set_id"]
            )
    return None


def offer_key(offer):
    return offer["vendor"] + "/" + offer["sku"]


def quarantined(offer, conflicts):
    # Old releases stored Selleck conflicts keyed only by SKU.
    return (offer.get("vendor", "") + "/" + offer.get("sku", "") in conflicts
            or offer.get("sku") in conflicts)


def fresh(offer, today=None):
    try:
        age = (today or datetime.now(UTC).date()) - datetime.fromisoformat(offer["checked"]).date()
        return 0 <= age.days <= 30
    except (KeyError, ValueError, TypeError):
        return False


def confirm(row):
    if row.get("vendor", "Selleck Korea") != "Selleck Korea" or urlsplit(row["url"]).hostname != "www.selleck.kr":
        return None
    # Require a matching SKU and an explicit stock assertion on its own product page.
    try:
        page = supplier_session().get(row["url"], timeout=12)
        if page.status_code != 200 or urlsplit(page.url).hostname != "www.selleck.kr":
            return None
        title = re.search(r"<title>(.*?)</title>", page.text, re.IGNORECASE | re.DOTALL)
        sku = re.search(r'"sku"\s*:\s*"([^"]+)"', page.text)
        if not (
            title and "국내 재고 보유" in title[1] and sku and sku[1] == row["sku"]
        ):
            return None
        purity = re.search(r'id="value_purity">\s*(\d+(?:\.\d+)?%)\s*<', page.text)
        return dict(
            row,
            purity=purity[1] if purity else None,
            evidence=title[1].strip(),
            checked=datetime.now(UTC).date().isoformat(),
            vendor="Selleck Korea",
        )
    except requests.RequestException:
        return None


def water_value(value):
    return None if value is None or value == "" else str(value)


@lru_cache(maxsize=1)
def source_records():
    """Retain all sheet observations, including zeroes and conflicting structures."""
    records = {}
    for sheet in SHEETS:
        book = openpyxl.load_workbook(SOURCE / sheet, read_only=True, data_only=True)
        try:
            rows = iter(book.worksheets[-1].values)
            cols = next(rows)
            for index, values in enumerate(rows, 2):
                row = dict(zip(cols, values))
                if row.get("Cat"):
                    records.setdefault(str(row["Cat"]), []).append({
                        "sheet": sheet, "row": index, "smiles": row.get("SMILES"),
                        "water": water_value(row.get("Water (mM)Max Solubility")),
                        "nda": water_value(row.get("FDA NDA/ANDA")),
                        "purity": water_value(row.get("Purity")),
                        "price": water_value(row.get("Price")),
                        "pack": water_value(row.get("Pack Size")),
                    })
        finally:
            book.close()
    return records


@lru_cache(maxsize=32768)
def canonical_product(smiles):
    if not isinstance(smiles, str) or len(smiles.split()) != 1:
        return None
    mol = Chem.MolFromSmiles(smiles)
    return Chem.MolToSmiles(mol) if mol else None


def audit_product(offer, records):
    entries = records.get(offer["sku"], [])
    identity = canonical_product(offer["smiles"])
    conflict = not identity or not entries or any(
        canonical_product(e["smiles"]) != identity for e in entries
    )
    waters = list(dict.fromkeys(e["water"] for e in entries if e["water"] is not None))
    return {
        "conflict": conflict,
        "water": " / ".join(waters) or None,
        "observations": entries,
    }


def collect(refresh=False, limit=8200):
    SOURCE.mkdir(parents=True, exist_ok=True)
    RDLogger.DisableLog("rdApp.*")
    download(CLINTOX, "clintox.csv.gz")
    import library_toxicity
    library_toxicity.collect()
    marks = SOURCE / "topical_labels.json"
    if not marks.exists():
        with ThreadPoolExecutor(3) as pool:
            labels = {
                n: url for n, url in zip(TOPICAL, pool.map(label, TOPICAL)) if url
            }
        marks.write_text(json.dumps(labels))
    labels = json.loads(marks.read_text())
    products = {}
    for sheet in SHEETS:
        file = download(
            "https://file.selleckchem.com/downloads/library/" + sheet, sheet
        )
        book = openpyxl.load_workbook(file, read_only=True, data_only=True)
        rows = iter(book.worksheets[-1].values)
        cols = next(rows)
        for values in rows:
            r = dict(zip(cols, values))
            if not all(r.get(k) for k in ["Cat", "Name", "SMILES", "URL"]):
                continue
            name = r["Name"]
            forms = {name.lower(), name.split(" (")[0].lower()}
            skin = next((labels[n] for n in forms if n in labels), None)
            sku = str(r["Cat"])
            if not re.fullmatch(r"[A-Z]\d+", sku):
                continue
            url = urlsplit(r["URL"])
            if url.hostname not in [
                "www.selleckchem.com",
                "selleckchem.com",
                "www.selleck.kr",
            ] or not url.path.startswith("/products/"):
                continue
            rec = products.setdefault(
                sku,
                {
                    "sku": sku,
                    "name": name,
                    "smiles": r["SMILES"],
                    "url": "https://www.selleck.kr" + url.path,
                    "natural": False,
                    "skin": None,
                    "source_sheets": [],
                    "water": None,
                },
            )
            rec["natural"] |= "L1400" in sheet
            rec["skin"] = rec["skin"] or skin
            rec["water"] = water_value(r.get("Water (mM)Max Solubility"))
            rec["source_sheets"].append(sheet)
        book.close()
    candidates = sorted(
        products.values(), key=lambda r: hashlib.sha256(r["sku"].encode()).digest()
    )
    # Catalog membership only identifies candidate pages. Each SKU needs its own evidence.
    proofs = SOURCE / "selleck_verified.jsonl"
    verified = (
        {}
        if refresh or not proofs.exists()
        else {
            r["sku"]: r
            for line in proofs.read_text().splitlines()
            if (r := json.loads(line)) and fresh(r)
        }
    )
    wanted = sorted(candidates, key=lambda r: not bool(r["skin"]))[:limit]
    for r in wanted:
        if r["sku"] in verified:
            verified[r["sku"]].update(
                natural=r["natural"], skin=r["skin"], source_sheets=r["source_sheets"]
            )
    needed = [r for r in wanted if r["sku"] not in verified]
    temp = proofs.with_suffix(".part")
    with temp.open("w") as f, ThreadPoolExecutor(8) as pool:
        for r in verified.values():
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        for i, rec in enumerate(pool.map(confirm, needed), 1):
            if rec:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if i % 500 == 0:
                f.flush()
                print(f"개별 제품 확인 {i}/{len(needed)}", flush=True)
    if temp.stat().st_size == 0:
        raise RuntimeError("확인된 개별 SKU가 없습니다.")
    temp.replace(proofs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--refresh", action="store_true", help="개별 SKU의 재고 상태를 다시 조회"
    )
    args = parser.parse_args()
    SOURCE.mkdir(parents=True, exist_ok=True)
    with (SOURCE / ".collect.lock").open("a") as lock:
        acquire(lock)
        collect(refresh=args.refresh)
