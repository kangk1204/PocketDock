from functools import lru_cache
from pathlib import Path
import re
import tempfile

import gemmi
import numpy as np

from catalog import CACHE, fetch
from af_archive import URL as AF_ARCHIVE, fetch_cif

TOKEN = re.compile(r"(.+)-([A-Z])(-?\d+)([A-Za-z]?)$")


def coordinates(kind, sid):
    path = CACHE / f"{sid}.cif"
    if kind == "PDB":
        url = f"https://files.rcsb.org/download/{sid.upper()}.cif"
        fetch(url, path)
        return path, url
    if path.exists():
        return path, AF_ARCHIVE
    raw = fetch_cif(sid)
    with tempfile.NamedTemporaryFile(dir=CACHE, delete=False) as f:
        f.write(raw)
    Path(f.name).replace(path)
    return path, AF_ARCHIVE


@lru_cache(maxsize=6)
def model(kind, sid):
    path, url = coordinates(kind, sid)
    block = gemmi.cif.read(str(path)).sole_block()
    expected = sid if kind == "PDB" else f"AF-{sid}-F1"
    if (block.find_value("_entry.id") or "").upper() != expected.upper():
        raise ValueError("구조 파일의 식별자가 선택한 구조와 일치하지 않습니다.")
    structure = gemmi.make_structure_from_block(block)
    while len(structure) > 1:
        del structure[-1]
    ranges = {}
    for acc, chains, start, end in block.find(
        "_struct_ref_seq.",
        ["pdbx_db_accession", "pdbx_strand_id", "seq_align_beg", "seq_align_end"],
    ):
        if start.isdigit() and end.isdigit():
            for chain in chains.split(","):
                ranges.setdefault(chain, []).append(
                    (acc.split("-")[0], int(start), int(end))
                )
    resmap = {}
    targets = {}
    ligands = set()
    for chain in structure[0]:
        for res in chain:
            if (
                res.het_flag == "H"
                and any(a.element.name == "C" for a in res)
                and sum(not a.element.is_hydrogen for a in res) >= 2
            ):
                ligands.add(res.name)
            aa = gemmi.find_tabulated_residue(res.name)
            if not aa.is_amino_acid() or res.het_flag != "A":
                continue
            key = f"{chain.name}-{aa.one_letter_code.upper()}{res.seqid.num}{res.seqid.icode.strip()}"
            resmap[key] = res
            targets[key] = (
                {sid}
                if kind == "AF2"
                else {
                    acc
                    for acc, lo, hi in ranges.get(chain.name, [])
                    if res.label_seq and lo <= res.label_seq <= hi
                }
            )
    pdb = structure.make_pdb_string()
    return resmap, targets, pdb, url, ligands


def matches(row, resmap, targets, accession, ligands):
    if row["method"] == "BioLiP2" and row["label"] not in ligands:
        return False
    tokens = row["residues"].split()
    return bool(
        tokens
        and all(t in resmap for t in tokens)
        and any(accession in targets[t] for t in tokens)
    )


def site_geometry(row, accession):
    resmap, targets, pdb, url, ligands = model(row["kind"], row["sid"])
    if not matches(row, resmap, targets, accession, ligands):
        raise ValueError("표적 체인 또는 포켓 잔기 매핑을 확인할 수 없습니다.")
    atoms = []
    selection = []
    for token in row["residues"].split():
        match = TOKEN.fullmatch(token)
        if not match:
            raise ValueError(f"지원하지 않는 잔기 표기 {token}")
        chain, _, number, ins = match.groups()
        selection.append({"chain": chain, "resi": int(number), "icode": ins})
        before = len(atoms)
        for atom in resmap[token]:
            if not atom.element.is_hydrogen and atom.altloc in ("\x00", "A"):
                atoms.append([atom.pos.x, atom.pos.y, atom.pos.z])
        if before == len(atoms):
            raise ValueError(f"잔기 {token}의 선택한 배좌에 중원자 좌표가 없습니다.")
    xyz = np.array(atoms)
    low, high = xyz.min(axis=0), xyz.max(axis=0)
    return {
        "center": np.round((low + high) / 2, 3).tolist(),
        "span": np.round(high - low, 3).tolist(),
        "selection": selection,
        "source": url,
    }, pdb
