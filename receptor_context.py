"""Read-only annotation of the deposited components omitted from rigid docking.

Use the exact archived receptor frame. Atom indices refer to HETATM records in
that PDB, so reports can reuse one structure across many poses.
"""

import hashlib
import logging
from functools import lru_cache

import gemmi
import numpy as np
from scipy.spatial import cKDTree

from quality import ADDITIVES, COFACTORS, MIN_OCCUPANCY, active_atoms, pdbqt_xyz, xyz

LABELS = {
    "reference": "기준 리간드",
    "ligand": "주변 리간드 후보",
    "water": "물",
    "metal": "금속",
    "cofactor": "보조인자",
    "linked": "공유결합 성분",
    "other": "기타 성분",
}
RADIUS = 5.0
OVERLAP = 1.8


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def classify(res, atoms, linked):
    if res.is_water():
        return "water"
    if linked:
        return "linked"
    if res.name in COFACTORS:
        return "cofactor"
    if any(a.element.is_metal for a in atoms):
        return "metal"
    if (
        res.name not in ADDITIVES
        and len(atoms) > 1
        and any(a.element.name == "C" for a in atoms)
    ):
        return "ligand"
    return "other"


@lru_cache(maxsize=6)
def inventory(pdb):
    structure = gemmi.read_pdb_string(pdb)
    linked = {
        (p.chain_name, str(p.res_id.seqid), p.res_id.name)
        for bond in structure.connections
        if bond.type == gemmi.ConnectionType.Covale
        for p in (bond.partner1, bond.partner2)
    }
    # Gemmi serials can be hybrid-36. Resolve them once, never infer a ligand
    # from residue number alone or merge separate copies in different chains.
    records = [line for line in pdb.splitlines() if line.startswith("HETATM")]
    lookup = {line[6:11].strip(): i for i, line in enumerate(records)}
    if len(lookup) != len(records):
        raise ValueError("Ambiguous atom serials")
    residues, groups, coords, owners = {}, [], [], []
    for chain in structure[0]:
        for res in chain:
            atoms = active_atoms(res)
            if res.het_flag == "A":
                key = (chain.name, res.seqid.num, res.seqid.icode.strip())
                residues[key] = [xyz(a) for a in atoms]
                continue
            if res.het_flag != "H":
                continue
            atoms = [a for a in atoms if a.occ >= MIN_OCCUPANCY]
            if not atoms:
                continue
            start = len(coords)
            indices = []
            for a in atoms:
                if a.serial < 100000:
                    serial = str(a.serial)
                else:
                    serial = np.base_repr(a.serial - 100000 + 10 * 36**4, 36)
                indices.append(lookup[serial])
                coords.append(xyz(a))
                owners.append(len(groups))
            covalent = (chain.name, str(res.seqid), res.name) in linked
            groups.append(
                (
                    {
                        "name": res.name,
                        "chain": chain.name,
                        "resi": res.seqid.num,
                        "icode": res.seqid.icode.strip(),
                        "category": classify(res, atoms, covalent),
                        "atoms": indices,
                    },
                    slice(start, len(coords)),
                )
            )
    return (
        residues,
        groups,
        cKDTree(coords) if coords else None,
        np.array(owners),
        digest(pdb),
    )


@lru_cache(maxsize=24)
def pocket_inventory(pdb, keys, method, label):
    residues, groups, tree, owners, _ = inventory(pdb)
    points = [residues[k] for k in keys]
    if not keys or not all(points) or tree is None:
        return {}, None, "unknown"
    near = {}
    contacts = {}
    for i, atoms in enumerate(points):
        for ids in tree.query_ball_point(atoms, RADIUS):
            for j in ids:
                contacts.setdefault(int(owners[j]), set()).add(i)
    pocket = cKDTree(np.concatenate(points))
    matches = {}
    for i, hits in contacts.items():
        g, loc = groups[i]
        near[i] = round(float(pocket.query(tree.data[loc])[0].min()), 3)
        if (
            method == "BioLiP2"
            and g["name"] == label
            and len(hits) >= 3
            and g["category"] not in ("water", "linked")
        ):
            matches[i] = len(hits)
    if method != "BioLiP2":
        return near, None, "not_assigned"
    best = max(matches.values(), default=0)
    winners = [i for i, count in matches.items() if count == best]
    if len(winners) != 1:
        return near, None, "ambiguous"
    return near, winners[0], "matched"


def describe(pdb, selection, site, pose=None):
    """An absent pose means preflight only. Never feed annotations to selection."""
    result = {
        "version": 1,
        "status": "unknown",
        "sid": site.get("sid"),
        "pocket_id": site.get("id"),
        "reference": "unknown",
        "components": [],
        "review": False,
        "summary": "미평가",
    }
    if not pdb or site.get("kind") != "PDB" or not selection:
        return result
    try:
        _, groups, tree, owners, key = inventory(pdb)
        result["structure_sha256"] = key
        if tree is None:
            return result
        keys = tuple((r["chain"], r["resi"], r.get("icode") or "") for r in selection)
        near, ref, reference = pocket_inventory(
            pdb, keys, site.get("method"), site.get("label")
        )
        if reference == "unknown":
            return result
        ids = set(near)
        ligand = None
        if pose is not None:
            first = pose.split("ENDMDL", 1)[0].replace("\r\n", "\n")
            atoms = pdbqt_xyz(first.splitlines())
            if not len(atoms):
                return result
            ligand = cKDTree(atoms)
            result["pose_sha256"] = digest(first)
            # An overlapping atom may be outside the 5 Å pocket shell.
            for hits in tree.query_ball_point(atoms, OVERLAP):
                ids.update(int(owners[j]) for j in hits)
        components = []
        for i in sorted(ids):
            group, loc = groups[i]
            distance = float(ligand.query(tree.data[loc])[0].min()) if ligand else None
            category = "reference" if i == ref else group["category"]
            components.append(
                dict(
                    group,
                    category=category,
                    label=LABELS[category],
                    pocket_A=near.get(i),
                    distance_A=round(distance, 3) if ligand else None,
                    overlap=distance <= OVERLAP if ligand else None,
                )
            )
        components.sort(
            key=lambda c: (
                c["category"] != "reference",
                not c["overlap"],
                c["distance_A"] if ligand else c["pocket_A"],
            )
        )
        summary = []
        for category, label in LABELS.items():
            count = sum(
                c["category"] == category and c["overlap"] is True for c in components
            )
            if count:
                summary.append(f"{label} {count}개 겹침")
        if reference == "ambiguous":
            summary.append("기준 리간드 확인 필요")
        if any(c["category"] in ("metal", "cofactor", "linked") for c in components):
            summary.append("결합 환경 확인 필요")
        result.update(
            status="evaluated" if ligand else "preview",
            components=components,
            reference=reference,
            review=bool(summary),
            summary=" · ".join(summary)
            or ("겹침 없음" if ligand else "원본 구조 확인"),
        )
    except (ValueError, RuntimeError, KeyError, TypeError, IndexError):
        logging.getLogger(__name__).warning(
            "원본 성분을 확인할 수 없습니다. %s", site.get("sid")
        )
    return result


def label(c):
    return f"{c['name']} {c['chain']} {c['resi']}{c['icode']}"


def columns(context):
    ctx = context or {}
    items = ctx.get("components", [])
    return [
        ctx.get("summary", "미평가"),
        ", ".join(label(c) for c in items if c["category"] == "reference"),
        ", ".join(label(c) for c in items if c["overlap"]),
    ]
