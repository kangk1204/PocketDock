"""Coordinate evidence for the exported pose, in the docked receptor frame."""

from collections import Counter
from dataclasses import dataclass
import re

import numpy as np
from rdkit import Chem
from scipy.spatial import cKDTree

CONTACT = 4.5
POLAR = 3.5
CLASH = 0.75
ELEMENT = {"A": "C", "NA": "N", "NS": "N", "OA": "O", "OS": "O", "SA": "S"}
TABLE = Chem.GetPeriodicTable()
SYMBOLS = {TABLE.GetElementSymbol(i) for i in range(1, 119)}


@dataclass(frozen=True)
class Atom:
    serial: int
    name: str
    residue: str
    kind: str
    xyz: tuple
    element: str


def atoms(text):
    out = []
    for line in text.splitlines():
        if not line.startswith(("ATOM  ", "HETATM")):
            continue
        kind = line.split()[-1]
        if re.fullmatch(
            r"G\d+|W", kind
        ):  # Ring-closure and hydrated-docking dummy atoms.
            continue
        element = ELEMENT.get(kind, kind.capitalize())
        if kind in {"HD", "HS"}:
            element = "H"
        elif re.fullmatch(r"CG\d+", kind):
            element = "C"
        residue = (
            f"{line[21].strip() or '—'}:{line[17:20].strip()} {line[22:27].strip()}"
        )
        xyz = tuple(float(line[i : i + 8]) for i in (30, 38, 46))
        if not np.isfinite(xyz).all() or element not in SYMBOLS:
            raise ValueError("원자 유형 또는 좌표를 해석할 수 없습니다.")
        out.append(
            Atom(int(line[6:11]), line[12:16].strip(), residue, kind, xyz, element)
        )
    if not out:
        raise ValueError("분석할 원자 좌표가 없습니다.")
    return out


def donors(prepared):
    """Infer unique covalent N/O parents of polar hydrogens in the prepared input."""
    parents = [a for a in prepared if a.element in {"N", "O"}]
    if not parents:
        return set()
    tree = cKDTree([a.xyz for a in parents])
    result = set()
    for h in prepared:
        if h.kind != "HD":
            continue
        near = [
            parents[i]
            for i in tree.query_ball_point(h.xyz, 1.25)
            if parents[i].residue == h.residue
            and np.linalg.norm(np.subtract(parents[i].xyz, h.xyz)) >= 0.7
        ]
        if len(near) == 1:
            result.add(near[0].serial)
    return result


def contact_report(folder):
    rec_input = atoms((folder / "receptor.pdbqt").read_text())
    lig_input = atoms((folder / "ligand.pdbqt").read_text())
    protein_donors, ligand_donors = donors(rec_input), donors(lig_input)
    rec = [a for a in rec_input if a.element != "H"]
    tree = cKDTree([a.xyz for a in rec])
    expected = [(a.serial, a.kind) for a in lig_input if a.element != "H"]
    source = (folder / "poses.pdbqt").read_text()
    poses = re.findall(r"^MODEL\s+\d+[^\n]*\n(.*?)^ENDMDL\b", source, re.M | re.S)
    if not poses or not rec or not expected:
        raise ValueError("수용체 또는 포즈 중원자 좌표가 없습니다.")
    counts = Counter()
    rows = {}
    polar_pairs = []
    clash_count = 0
    for pose_num, block in enumerate(poses, 1):
        ligand = [a for a in atoms(block) if a.element != "H"]
        if [(a.serial, a.kind) for a in ligand] != expected:
            raise ValueError("입력 리간드와 포즈의 원자 대응을 확인할 수 없습니다.")
        xyz = [a.xyz for a in ligand]
        hits = tree.query_ball_point(xyz, CONTACT)
        counts.update({rec[i].residue for neighbors in hits for i in neighbors})
        if pose_num != 1:
            continue
        nearest, _ = tree.query(xyz)
        median = float(np.median(nearest))
        minimum = float(nearest.min())
        for lig, neighbors in zip(ligand, hits):
            for i in neighbors:
                atom = rec[i]
                distance = float(np.linalg.norm(np.subtract(atom.xyz, lig.xyz)))
                label = f"{lig.name}#{lig.serial}"
                key = atom.residue
                if key not in rows or distance < rows[key]["distance_A"]:
                    rows[key] = dict(
                        residue=key,
                        protein_atom=atom.name,
                        ligand_atom=label,
                        distance_A=distance,
                    )
                ratio = distance / (
                    TABLE.GetRvdw(atom.element) + TABLE.GetRvdw(lig.element)
                )
                if ratio < CLASH:
                    clash_count += 1
                    continue
                if distance <= POLAR:
                    directions = []
                    if atom.serial in protein_donors and lig.kind in {"OA", "NA"}:
                        directions.append("protein")
                    if lig.serial in ligand_donors and atom.kind in {"OA", "NA"}:
                        directions.append("ligand")
                    if directions:
                        polar_pairs.append(
                            dict(
                                residue=key,
                                protein_atom=atom.name,
                                ligand_atom=label,
                                distance_A=round(distance, 3),
                                donor_sides=directions,
                            )
                        )
    residues = sorted(rows.values(), key=lambda r: (r["distance_A"], r["residue"]))
    for row in residues:
        row["distance_A"] = round(row["distance_A"], 3)
        row["contact_poses"] = counts[row["residue"]]
    return dict(
        pose=1,
        pose_count=len(poses),
        contact_cutoff_A=CONTACT,
        polar_cutoff_A=POLAR,
        clash_vdw_ratio_cutoff=CLASH,
        min_distance_A=round(minimum, 3),
        median_nearest_A=round(median, 3),
        clash_pairs=clash_count,
        residues=residues,
        polar_pairs=sorted(polar_pairs, key=lambda r: r["distance_A"]),
    )
