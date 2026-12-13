"""Versioned purchasable compound panels, chemical filters and two-level similarity index."""

import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import re
from collections import Counter, defaultdict
from datetime import date
from functools import lru_cache
from itertools import zip_longest
from urllib.parse import urlsplit

import numpy as np
from rdkit import Chem, DataStructs, RDLogger, rdBase
from rdkit.Chem import (
    QED,
    Crippen,
    Descriptors,
    Lipinski,
    rdDepictor,
    rdFingerprintGenerator,
)
from rdkit.Chem.Draw import rdMolDraw2D
from rdkit.Chem.FilterCatalog import FilterCatalog, FilterCatalogParams
from rdkit.Chem.MolStandardize import rdMolStandardize as standard
from rdkit.Chem.Pharm2D import Generate, Gobbi_Pharm2D, SigFactory
from rdkit.Chem.Scaffolds import MurckoScaffold
from rdkit.Contrib.SA_Score import sascorer
from rdkit.SimDivFilters.rdSimDivPickers import MaxMinPicker

import library_curation as curation
import library_sources
from catalog import DATA
from library_references import CHEMBL, COCONUT, annotate
from library_sources import CLINTOX, download
from runtime_paths import acquire

DIR = DATA / "libraries"
SRC = DATA / "library_sources"
CATEGORIES = {
    "drug": "Drug-like",
    "human": "인체 사용 이력",
    "natural": "천연물",
    "skin": "피부 국소 의약품",
    "cosmetic": "EU 화장품 성분명 일치",
    "chembl": "ChEMBL 등재 소분자",
    "dermal": "피부 후보 탐색",
}
PROFILES = {"loose": "느슨", "standard": "표준", "strict": "엄격"}
FILTER_VERSION = 4
# Screening cutoffs, applied to the standardised parent used for docking.
PROFILE_LIMITS = {
    "loose": {"min_logS": -7, "max_sa": 8, "max_ro5": 2},
    "standard": {"min_logS": -6, "max_sa": 7, "max_ro5": 1},
    "strict": {"min_logS": -5, "max_sa": 6, "max_ro5": 0},
}
ORAL_CATEGORIES = {"drug", "chembl"}
SKIN_CATEGORIES = {"skin", "cosmetic", "dermal"}
GEN = rdFingerprintGenerator.GetMorganGenerator(
    radius=2, fpSize=2048, includeChirality=True
)
PHARM = SigFactory.SigFactory(
    Gobbi_Pharm2D.factory.featFactory, minPointCount=2, maxPointCount=2
)
PHARM.SetBins([(0, 2), (2, 4), (4, 7), (7, 11), (11, 100)])
PHARM.Init()


def parent(smiles):
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError("구조 해석 불가")
    frags = Chem.GetMolFrags(mol, asMols=True)
    organic = [m for m in frags if any(a.GetAtomicNum() == 6 for a in m.GetAtoms())]
    if len(organic) != 1:
        raise ValueError("단일 유기 성분 식별 불가")
    m = standard.Uncharger().uncharge(organic[0])
    if (
        any(
            a.GetSymbol()
            not in {"C", "H", "N", "O", "P", "S", "F", "Cl", "Br", "I", "B"}
            for a in m.GetAtoms()
        )
        or not 2 <= m.GetNumHeavyAtoms() <= 128
    ):
        raise ValueError("도킹 지원 범위 밖")
    return m


def evidence():
    labels = defaultdict(lambda: defaultdict(set))
    with gzip.open(download(CLINTOX, "clintox.csv.gz"), "rt") as f:
        for r in csv.DictReader(f):
            try:
                smi = Chem.MolToSmiles(parent(r["smiles"]))
            except ValueError:
                continue
            labels[smi]["clinical_failure"].add(int(r["CT_TOX"]))
            labels[smi]["fda_approved"].add(int(r["FDA_APPROVED"]))
    return labels


def clinical_reason(row):
    values = row["tox"].get("clinical_failure", [])
    return "ClinTox 기록 상충" if 0 in values and 1 in values else "ClinTox 독성 표시"


def profile_reasons(r, cat, level, filter_version=None):
    if filter_version is None:
        filter_version = FILTER_VERSION if "assessment" in r else 3
    if filter_version >= 4:
        return curation.reasons(r, level)
    if filter_version < 3 and level == "loose":
        return []
    limits = PROFILE_LIMITS[level]
    strict = level == "strict"
    reasons = []
    if r["logS"] < limits["min_logS"]:
        reasons.append("예측 수용해도")
    if cat != "natural" and r["sa"] > limits["max_sa"]:
        reasons.append("합성 접근성")
    if cat in ORAL_CATEGORIES and r["ro5"] > limits["max_ro5"]:
        reasons.append("경구 물성 범위")
    for endpoint in ["ames", "skin_reaction"] if cat in SKIN_CATEGORIES else ["ames"]:
        values = r["tox"].get(endpoint, [])
        if 1 in values:
            reasons.append(endpoint + " 양성 또는 상충")
        elif strict and not values:
            reasons.append(endpoint + " 미평가")
    if filter_version >= 3 and 1 in r["tox"].get("clinical_failure", []):
        reasons.append(clinical_reason(r))
    return reasons


def filter_description(cat, level, filter_version, route=None):
    if filter_version >= 4:
        return curation.description(route or curation.route_for(cat), level)
    if filter_version < 3 and level == "loose":
        return "이 릴리스의 느슨 필터는 모든 구매 확인 화합물을 유지합니다."
    limits = PROFILE_LIMITS[level]
    rules = [f"예측 logS ≥ {limits['min_logS']}"]
    rules.append(
        "천연물 SA는 참고값" if cat == "natural" else f"SA ≤ {limits['max_sa']}"
    )
    if cat in ORAL_CATEGORIES:
        rules.append(f"경구 물성 위반 ≤ {limits['max_ro5']}개")
    assays = "Ames·피부 감작성" if cat in SKIN_CATEGORIES else "Ames"
    rules.append(
        assays
        + (
            " 양성·상충·미평가 제외"
            if level == "strict"
            else " 양성·상충 제외, 미평가 유지"
        )
    )
    if filter_version >= 3:
        rules.append("ClinTox 독성 표시·상충 제외")
    return " · ".join(rules)


def describe(row, m, tox):
    smi = Chem.MolToSmiles(m)
    wt = Descriptors.MolWt(m)
    lp = Crippen.MolLogP(m)
    rot = Lipinski.NumRotatableBonds(m)
    ar = sum(a.GetIsAromatic() for a in m.GetAtoms()) / m.GetNumHeavyAtoms()
    # RDKit-descriptor refit of the ESOL equation (Pat Walters implementation).
    logs = (
        0.26121066
        - 0.0066138847738667125 * wt
        - 0.7416739523408995 * lp
        + 0.003451545565957996 * rot
        - 0.42624840441316975 * ar
    )
    scaffold = MurckoScaffold.MurckoScaffoldSmiles(mol=m) or "(비고리)"
    return {
        "id": Chem.MolToInchiKey(m),
        "name": row["name"],
        "smiles": smi,
        "scaffold": scaffold,
        "mw": round(wt, 2),
        "logP": round(lp, 2),
        "logS": round(logs, 3),
        "sa": round(sascorer.calculateScore(m), 3),
        "qed": round(QED.qed(m), 3),
        "ro5": sum(
            [
                wt > 500,
                lp > 5,
                Lipinski.NumHDonors(m) > 5,
                Lipinski.NumHAcceptors(m) > 10,
            ]
        ),
        "tpsa": round(Descriptors.TPSA(m), 2),
        "rot": rot,
        "unspecified": any(
            k == "?" for _, k in Chem.FindMolChiralCenters(m, includeUnassigned=True)
        ),
        "offers": [],
        "tags": ["drug"],
        "skin_label": None,
        "tox": {k: sorted(v) for k, v in tox.get(smi, {}).items()},
    }


def assign(fps, k):
    picks = list(
        MaxMinPicker().LazyBitVectorPick(fps, len(fps), min(k, len(fps)), seed=42)
    )
    sims = np.asarray([DataStructs.BulkTanimotoSimilarity(fps[i], fps) for i in picks])
    owner = sims.argmax(axis=0)
    for g, i in enumerate(picks):
        owner[i] = g
    return picks, owner


def hierarchy(rows):
    mols = [Chem.MolFromSmiles(r["smiles"]) for r in rows]
    fps = [GEN.GetFingerprint(m) for m in mols]
    pharm = [
        DataStructs.ConvertToExplicit(Generate.Gen2DFingerprint(m, PHARM)) for m in mols
    ]
    unique = {fp.ToBitString(): fp for fp in pharm if fp.GetNumOnBits()}
    pharm_groups = {}
    if unique:
        _, owners = assign(list(unique.values()), 32)
        pharm_groups = dict(zip(unique, owners.tolist()))
    for r, fp in zip(rows, pharm):
        r["pharm_group"] = pharm_groups.get(fp.ToBitString())
        r["pharm_bits"] = fp.GetNumOnBits()
    picks, groups = assign(fps, min(64, max(1, int(math.sqrt(len(rows))))))
    leaders = []
    for g in range(len(picks)):
        indices = np.flatnonzero(groups == g).tolist()
        sub = [fps[i] for i in indices]
        _, parts = assign(sub, min(8, max(1, len(sub) // 18)))
        # Approximate medoid of the branch using a deterministic sample.
        sample = sub[:: max(1, len(sub) // 48)][:64]
        sim = np.array(
            [DataStructs.BulkTanimotoSimilarity(fp, sub) for fp in sample]
        ).mean(axis=0)
        leader = indices[int(sim.argmax())]
        leaders.append(pharm[leader])
        for n, i in enumerate(indices):
            rows[i].update(
                group=g, leaf=int(parts[n]), centrality=round(float(sim[n]), 5)
            )
    near = {}
    for g, fp in enumerate(leaders):
        sims = DataStructs.BulkTanimotoSimilarity(fp, leaders)
        near[g] = sorted(
            (
                i
                for i, sim in enumerate(sims)
                if i != g and fp.GetNumOnBits() and sim > 0
            ),
            key=lambda i: (-sims[i], i),
        )[:3]
    for r in rows:
        r["neighbors"] = near[r["group"]]


def diverse(rows):
    branches = defaultdict(lambda: defaultdict(list))
    for r in rows:
        branches[r["group"]][r["leaf"]].append(r)
    groups = []
    for leaves in branches.values():
        chunks = [
            sorted(q, key=lambda r: (-r["centrality"], r["id"]))
            for q in leaves.values()
        ]
        groups.append([r for group in zip_longest(*chunks) for r in group if r])
    return [r for group in zip_longest(*groups) for r in group if r]


def curated_order(rows):
    """Balance repeated structural groups, scaffolds and pharmacophore groups in each prefix."""
    rows = diverse(rows)
    if rows and "assessment" in rows[0]:
        rows.sort(key=curation.priority)
    if not rows:
        return []
    structures = np.array([r["group"] for r in rows])
    pharmacophores = np.array(
        [r["pharm_group"] if r["pharm_group"] is not None else -1 for r in rows]
    )
    _, scaffolds = np.unique([r["scaffold"] for r in rows], return_inverse=True)
    repeats = np.zeros(len(rows), dtype=np.int32)
    ordered = []
    for _ in rows:
        pick = int(repeats.argmin())
        ordered.append(rows[pick])
        repeats += structures == structures[pick]
        repeats += pharmacophores == pharmacophores[pick]
        repeats += scaffolds == scaffolds[pick]
        repeats[pick] = 3 * len(rows) + 1
    return ordered


def verified_offer(v):
    try:
        checked = date.fromisoformat(v["checked"])
        page = urlsplit(v["url"])
        return (
            checked <= date.today()
            and v["vendor"] == "Selleck Korea"
            and bool(re.fullmatch(r"[A-Z]\d+", v["sku"]))
            and page.scheme == "https"
            and page.hostname == "www.selleck.kr"
            and page.path.startswith("/products/")
            and "국내 재고 보유" in v["evidence"]
        )
    except (KeyError, TypeError, ValueError):
        return False


def build():
    import library_toxicity
    library_toxicity.collect()
    RDLogger.DisableLog("rdApp.*")
    DIR.mkdir(exist_ok=True)
    library_sources.source_records.cache_clear()
    records = library_sources.source_records()
    quarantine = {}
    clinical = evidence()
    docs = {}
    dropped = Counter()
    for file in ["selleck_verified.jsonl"]:
        for line in (SRC / file).read_text().splitlines():
            v = json.loads(line)
            if not verified_offer(v) or not library_sources.fresh(v):
                dropped["개별 SKU 재고 근거 부족"] += 1
                continue
            try:
                check = library_sources.audit_product(v, records)
                if check["conflict"]:
                    quarantine[library_sources.offer_key(v)] = check["observations"]
                    dropped["공급 구조 충돌 또는 원본 미확인"] += 1
                    continue
                v.update(check)
                for field in ("price", "pack", "purity"):
                    v[field] = v.get(field) or next((o[field] for o in check["observations"] if o.get(field)), None)
                m = parent(v["smiles"])
            except ValueError as e:
                dropped[str(e)] += 1
                continue
            key = Chem.MolToInchiKey(m)
            if key not in docs:
                docs[key] = describe(v, m, clinical)
            r = docs[key]
            if Chem.MolToSmiles(m) != r["smiles"]:
                quarantine[library_sources.offer_key(v)] = check["observations"]
                dropped["동일 키의 표준 구조 불일치"] += 1
                continue
            r["offers"].append(
                {
                    k: v.get(k)
                    for k in [
                        "vendor",
                        "name",
                        "sku",
                        "url",
                        "checked",
                        "evidence",
                        "smiles",
                        "source_sheets",
                        "water",
                        "observations", "price", "pack", "purity",
                    ]
                }
            )
            if v["natural"] and "natural" not in r["tags"]:
                r["tags"].append("natural")
            if v["skin"]:
                r["skin_label"] = v["skin"]
                if "skin" not in r["tags"]:
                    r["tags"].append("skin")
    rows = sorted(docs.values(), key=lambda r: r["id"])
    if not rows:
        raise ValueError("구매 근거가 있는 단일 구조가 없습니다.")
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError(
            "같은 표준 InChIKey에 여러 구조가 연결되어 릴리스를 보류합니다."
        )
    sources = annotate(rows)
    sources["clintox"] = CLINTOX
    params = FilterCatalogParams()
    params.AddCatalog(FilterCatalogParams.FilterCatalogs.PAINS)
    pains = FilterCatalog(params)
    for r in rows:
        r["tags"].append("dermal")
        history = []
        if r["skin_label"]:
            history.append("피부 국소 의약품 라벨")
        if r["tox"].get("fda_approved") == [1]:
            history.append("ClinTox FDA_APPROVED")
        for offer in r["offers"]:
            for evidence_row in offer["observations"]:
                if evidence_row.get("nda"):
                    history.append("공급사 FDA NDA/ANDA " + evidence_row["nda"])
        r["human_use"] = list(dict.fromkeys(history))
        if history:
            r["tags"].append("human")
        r["interference"] = [
            m.GetDescription()
            for m in pains.GetMatches(Chem.MolFromSmiles(r["smiles"]))
        ]
    hierarchy(rows)
    materials = [
        *library_toxicity.FILES,
        "clintox.csv.gz",
        "selleck_verified.jsonl",
        "topical_labels.json",
        "eu-glossary-2025.html",
        CHEMBL.rsplit("/", 1)[1],
        COCONUT.rsplit("/", 1)[1],
        *library_sources.SHEETS,
    ]
    checksums = {}
    for name in materials:
        with (SRC / name).open("rb") as stream:
            checksums[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    sources.update(library_toxicity.FILES)
    models = library_toxicity.annotate(rows, parent, {k: checksums[k] for k in library_toxicity.FILES})
    for r in rows:
        r["assessments"] = {route: curation.assess(r, route) for route in curation.ROUTES}
    panels = curation.freeze(rows, CATEGORIES, PROFILES, curated_order)
    data = {
        "panels": panels,
        "models": models,
        "validation": curation.audit(rows, panels),
        "source_audit": 1,
        "quarantine": quarantine,
        "sha256": checksums,
        "rdkit": rdBase.rdkitVersion,
        "filter_version": FILTER_VERSION,
        "diversity_method": "Morgan r2/2048 + Murcko + Gobbi Pharm2D feature pairs; grade quotas 80/15/5 + balanced cluster counts v2",
        "procurement": "individual-sku-v1",
        "sources": sources,
        "dropped": dropped,
        "rows": rows,
    }
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    version = hashlib.sha256(payload).hexdigest()[:16]
    tmp = DIR / (version + ".tmp")
    tmp.write_bytes(payload)
    tmp.replace(DIR / (version + ".json"))
    from library_stereo import build as audit_stereo

    audit_stereo(version)
    publish(version)
    print(version, len(rows), Counter(t for r in rows for t in r["tags"]), flush=True)


def publish(version):
    # Older runs can cite a fixed source for new annotations without changing membership.
    reference = DIR / "property-reference-v3"
    if not reference.exists():
        tmp = DIR / "property-reference-v3.tmp"
        tmp.write_text(version)
        tmp.replace(reference)
    tmp = DIR / "current.tmp"
    tmp.write_text(version)
    tmp.replace(DIR / "current")


@lru_cache(maxsize=3)
def snapshot(version):
    if len(version) != 16 or any(c not in "0123456789abcdef" for c in version):
        raise ValueError("잘못된 릴리스")
    path = DIR / (version + ".json")
    if path.is_symlink():
        raise ValueError("라이브러리 원본 파일을 확인하세요.")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest()[:16] != version:
        raise ValueError("라이브러리 내용과 릴리스 번호가 다릅니다.")
    return json.loads(raw)


@lru_cache(maxsize=3)
def compound_index(version):
    return {r["id"]: r for r in snapshot(version)["rows"]}


def property_reference(version):
    if snapshot(version).get("filter_version", 1) >= 3:
        return version
    try:
        return (DIR / "property-reference-v3").read_text().strip()
    except FileNotFoundError:
        return None


@lru_cache(maxsize=64)
def panel(version, cat, profile, route=None):
    if cat not in CATEGORIES or profile not in PROFILES:
        raise ValueError("잘못된 패널")
    data = snapshot(version)
    rows = [r for r in data["rows"] if cat in r["tags"]]
    v4 = data.get("filter_version", 1) >= 4
    key = cat + "/" + profile
    if v4:
        route = route or curation.route_for(cat)
        if route not in curation.ROUTES:
            raise ValueError("잘못된 적용 경로")
        key += "/" + route
    elif route or cat == "human":
        raise ValueError("v4 이상에서만 지원하는 옵션입니다.")
    frozen = data.get("panels", {}).get(key)
    if v4 and frozen is None:
        raise ValueError("고정된 v4 패널이 없습니다.")

    def entry(index):
        row = data["rows"][index]
        if not v4:
            return row
        return {**row, "assessment": row["assessments"][route]}

    if frozen is not None:
        accepted = [entry(i) for i in frozen["order"]]
        # Update legacy wording only. Never recompute a frozen selection.
        excluded = []
        for i, flags in frozen["excluded"]:
            row = entry(i)
            excluded.append((row, [
                clinical_reason(row) if flag == "임상 독성 실패 기록" else flag
                for flag in flags
            ]))
    else:
        # Early SKU snapshots predate persisted membership.
        excluded = [
            (r, why)
            for r in rows
            if (why := profile_reasons(r, cat, profile, data.get("filter_version", 1)))
        ]
        removed = {r["id"] for r, _ in excluded}
        accepted = diverse([r for r in rows if r["id"] not in removed])
    reasons = Counter(why for _, flags in excluded for why in flags)
    return (
        accepted,
        excluded,
        {
            "total": len(rows),
            "eligible": len(accepted),
            "scaffolds": len({r["scaffold"] for r in accepted}),
            "before_scaffolds": len({r["scaffold"] for r in rows}),
            "unknown": sum(not r["tox"].get("ames") for r in accepted),
            "filter_description": filter_description(
                cat, profile, data.get("filter_version", 1), route
            ),
            "route": route,
            "eligible_groups": len({r["group"] for r in accepted}),
            "eligible_pharm_groups": len(
                {r.get("pharm_group") for r in accepted} - {None}
            ),
            "reasons": reasons,
        },
    )


@lru_cache(maxsize=8192)
def product_parent(smiles):
    try:
        return Chem.MolToSmiles(parent(smiles)) if smiles else None
    except (ValueError, RuntimeError):
        return None


def products(row, conflicts=()):
    result = []
    for offer in row["offers"]:
        hold = library_sources.quarantined(offer, conflicts) or product_parent(offer.get("smiles")) != row["smiles"]
        result.append(dict(offer, review=hold, stale=not library_sources.fresh(offer), url="" if hold else offer.get("url", "")))
    return result


def matched_offer(row, query):
    """Choose the displayed SKU without running structure checks on off-screen rows."""
    offers = row["offers"]

    def priority(o):
        sku = o["sku"].casefold()
        if sku == query:
            return 0
        if query in sku:
            return 1
        return 2 if query in (o.get("name") or "").casefold() else 3

    return min(range(len(offers)), key=lambda i: priority(offers[i])) if query else 0


def preview_item(row, query, conflicts=()):
    return dict(row, offers=products(row, conflicts), matched_offer=matched_offer(row, query))


def member_list(included, removed, excluded, query, sort, direction):
    """Order a separate list for browsing. Ties retain their original panel order."""
    rows = [dict(r, reasons=why) for r, why in removed] if excluded else list(included)
    if query:
        rows = [
            r for r in rows
            if query in r["name"].casefold() or query in r["id"].casefold()
            or any(query in o["sku"].casefold() or query in (o.get("name") or "").casefold()
                   for o in r["offers"])
        ]
    if sort == "default":
        return rows

    def value(row):
        if sort in ("supplier", "checked"):
            offer = row["offers"][matched_offer(row, query)]
            if sort == "supplier":
                return (offer["vendor"].casefold(), offer["sku"].casefold())
            return offer.get("checked") or None
        if sort == "decision":
            return ", ".join(row.get("reasons") or ["포함"]).casefold()
        if sort == "name":
            return row["name"].casefold()
        return row.get(sort)

    # Missing measurements always follow measured values, including in descending order.
    missing, present = [], []
    for row in rows:
        key = value(row)
        if key is None:
            missing.append(row)
        else:
            present.append((key, row))
    present.sort(key=lambda pair: pair[0], reverse=direction == "desc")
    return [row for _, row in present] + missing


def structure_svg(smiles):
    mol = Chem.MolFromSmiles(smiles)
    rdDepictor.Compute2DCoords(mol)
    draw = rdMolDraw2D.MolDraw2DSVG(220, 130)
    draw.DrawMolecule(mol)
    draw.FinishDrawing()
    return draw.GetDrawingText()


def verify_release(version):
    """Offline audit of a v4 snapshot. Never edit or re-publish historical data."""
    data = snapshot(version)
    with (DIR / (version + ".json")).open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest()[:16] != version:
            raise ValueError("라이브러리 해시 불일치")
    if data.get("filter_version") != FILTER_VERSION:
        raise ValueError("v4 라이브러리가 필요합니다.")
    rows = data["rows"]
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("화합물 ID 중복")
    skus = set()
    for row in rows:
        if not row["offers"]:
            raise ValueError("구매 근거 누락")
        for offer in row["offers"]:
            key = library_sources.offer_key(offer)
            if (key in skus or not verified_offer(offer)
                    or library_sources.quarantined(offer, data["quarantine"])
                    or product_parent(offer["smiles"]) != row["smiles"]):
                raise ValueError("제품 근거 불일치 " + key)
            skus.add(key)
        for route in curation.ROUTES:
            if curation.assess(row, route) != row["assessments"][route]:
                raise ValueError("독성 판정 불일치 " + row["id"])
    panels = curation.freeze(rows, CATEGORIES, PROFILES, curated_order)
    if panels != data["panels"] or curation.audit(rows, panels) != data["validation"]:
        raise ValueError("패널 재현 실패")
    return {"version": version, "compounds": len(rows), "offers": len(skus),
            "stale_compounds": sum(not any(library_sources.fresh(o) for o in r["offers"]) for r in rows),
            "panels": len(panels), "validation": data["validation"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", action="store_true", help="현재 v4 릴리스를 재학습 없이 검증")
    if parser.parse_args().verify:
        print(json.dumps(verify_release((DIR / "current").read_text().strip()), indent=2))
        raise SystemExit
    DIR.mkdir(parents=True, exist_ok=True)
    with (DIR / ".build.lock").open("a") as lock:
        acquire(lock)
        with (SRC / ".collect.lock").open("a") as source_lock:
            acquire(source_lock, shared=True)
            if os.environ.get("POCKETDOCK_FIRST_BUILD") != "1" or not (DIR / "current").exists():
                build()
