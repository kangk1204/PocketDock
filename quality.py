"""Conservative acceptance rules for automatic rigid, noncovalent docking."""

from functools import lru_cache
import math
import re

import gemmi
import numpy as np
from scipy.spatial import cKDTree

from pocket_policy import LIMITS
from structures import TOKEN, coordinates, model

# Intended operating limits, not universal definitions of a valid structure.
MAX_RESOLUTION = 3.2
MAX_RFREE = 0.32
MIN_PREDICTION, MIN_MEAN_PLDDT = LIMITS["standard"]
MIN_RESIDUE_PLDDT = 60
MIN_RESIDUES = 5
MIN_OCCUPANCY = 0.5
COFACTORS = {"HEM", "HEC", "FAD", "FMN", "PLP", "SF4", "FES"}
ADDITIVES = {"GOL", "EDO", "PEG", "PGE", "MPD", "DMS", "TRS", "MES", "HEP"}
HEAVY_COUNTS = dict(
    zip(
        "ARNDCQEGHILKMFPSTWYV",
        [5, 11, 8, 8, 6, 9, 9, 4, 10, 8, 8, 9, 8, 11, 7, 6, 7, 14, 12, 7],
    )
)


class Excluded(ValueError):
    """The candidate cannot support an automatic recommendation."""


def number(block, tag):
    values = [gemmi.cif.as_number(v) for v in block.find_values(tag)]
    valid = [v for v in values if math.isfinite(v) and v > 0]
    return max(valid) if valid else None


@lru_cache(maxsize=8)
def metadata(kind, sid):
    path, _ = coordinates(kind, sid)
    b = gemmi.cif.read(str(path)).sole_block()
    methods = [gemmi.cif.as_string(v) for v in b.find_values("_exptl.method")]
    is_em = "ELECTRON MICROSCOPY" in methods
    resolution = (
        number(b, "_em_3d_reconstruction.resolution")
        if is_em
        else number(b, "_refine.ls_d_res_high")
        or number(b, "_reflns.d_resolution_high")
    )
    rfree = number(b, "_refine.ls_R_factor_R_free")
    changes = set()
    for acc, chain, num, ins, aa, ref in b.find(
        "_struct_ref_seq_dif.",
        [
            "pdbx_seq_db_accession_code",
            "pdbx_pdb_strand_id",
            "pdbx_auth_seq_num",
            "pdbx_pdb_ins_code",
            "mon_id",
            "db_mon_id",
        ],
    ):
        if aa != ref and ref not in (".", "?") and aa not in (".", "?"):
            changes.add((acc, chain, num + (ins if ins not in (".", "?") else "")))
    return {
        "experimental_method": " / ".join(methods),
        "resolution": resolution,
        "rfree": rfree,
    }, changes


def catalog_check(row, policy="standard"):
    if policy != "standard" and row["kind"] != "AF2":
        raise Excluded("탐색용 비교는 AlphaFold 포켓만 사용")
    score, confidence = LIMITS[policy]
    residues = set(row["residues"].split())
    if len(residues) < MIN_RESIDUES:
        raise Excluded("포켓 잔기 5개 미만")
    if row["method"] == "BioLiP2" and row["label"] in ADDITIVES:
        raise Excluded("결정화 첨가제 접촉 부위")
    if row["method"] != "BioLiP2" and not (
        row["score"] is not None and math.isfinite(row["score"]) and row["score"] >= score
    ):
        raise Excluded(f"HOTPocket 점수 {score:.2f} 미만 또는 누락")
    if row["kind"] == "AF2":
        value = row["confidence"]
        if value is None or not math.isfinite(value):
            raise Excluded("포켓 평균 pLDDT 누락")
        if value < confidence:
            raise Excluded(f"포켓 평균 pLDDT {confidence} 미만")


def xyz(atom):
    return [atom.pos.x, atom.pos.y, atom.pos.z]


def active_atoms(residue):
    return [
        a for a in residue if not a.element.is_hydrogen and a.altloc in ("\x00", "A")
    ]


@lru_cache(maxsize=6)
def environment(kind, sid):
    block = gemmi.cif.read(str(coordinates(kind, sid)[0])).sole_block()
    structure = gemmi.make_structure_from_block(block)
    linked = set()
    for bond in structure.connections:
        if bond.type == gemmi.ConnectionType.Covale:
            for partner in (bond.partner1, bond.partner2):
                linked.add(
                    (partner.chain_name, str(partner.res_id.seqid), partner.res_id.name)
                )
    reference = {}
    removed = []
    components = []
    for chain in structure[0]:
        for res in chain:
            if res.het_flag != "H":
                continue
            atoms = active_atoms(res)
            coords = np.asarray(
                [xyz(a) for a in atoms if a.occ >= MIN_OCCUPANCY]
            ).reshape(-1, 3)
            if len(coords):
                components.append((res.name, coords))
            if res.is_water():
                continue
            if (chain.name, str(res.seqid), res.name) not in linked:
                reference.setdefault(res.name, []).append(coords)
            removed.extend(
                xyz(a) for a in atoms if a.element.is_metal or res.name in COFACTORS
            )
    return reference, cKDTree(removed) if removed else None, components


def component_index(components, reference):
    # Retain other copies of the same ligand elsewhere in the structure.
    groups = [(name, xyz) for name, xyz in components if xyz is not reference]
    if not groups:
        return None
    return (cKDTree(np.concatenate([xyz for _, xyz in groups])),
            [name for name, xyz in groups for _ in xyz])


def overlap_names(index, atoms):
    if index is None:
        return ""
    tree, names = index
    # Displaced components are context, not part of the prepared rigid receptor.
    return ", ".join(sorted({names[i] for hits in tree.query_ball_point(atoms, 1.8)
                             for i in hits}))


def inspect_site(row, accession, policy="standard"):
    catalog_check(row, policy)
    kind, sid = row["kind"], row["sid"]
    stats, changes = metadata(kind, sid)
    metrics = dict(stats)
    if kind == "PDB":
        if not any(
            m in stats["experimental_method"]
            for m in ("X-RAY DIFFRACTION", "ELECTRON MICROSCOPY")
        ):
            raise Excluded("자동 품질 판정 대상 밖의 실험 방식")
        if stats["resolution"] is None or stats["resolution"] > MAX_RESOLUTION:
            raise Excluded("해상도 미기재 또는 3.2 Å 초과")
        if "X-RAY" in stats["experimental_method"] and (
            stats["rfree"] is None or stats["rfree"] > MAX_RFREE
        ):
            raise Excluded("R-free 미기재 또는 0.32 초과")
    resmap, targets, _, _, _ = model(kind, sid)
    tokens = sorted(set(row["residues"].split()))
    if not all(t in resmap for t in tokens):
        raise Excluded("포켓 잔기 좌표 매핑 불완전")
    target_count = sum(accession in targets[t] for t in tokens)
    if target_count * 2 < len(tokens):
        raise Excluded("표적 단백질에 매핑된 잔기가 절반 미만")
    chains = {
        TOKEN.fullmatch(t).group(1)
        for t in tokens
        if accession in targets[t] and TOKEN.fullmatch(t)
    }
    differences = sorted(
        f"{chain}:{position}"
        for acc, chain, position in changes
        if acc.split("-")[0] == accession and chain in chains
    )
    if differences:
        raise Excluded(
            "표적 체인에 UniProt 기준 서열 차이 기재 ("
            + ", ".join(differences[:4])
            + ")"
        )
    points = []
    labels = []
    confidence = []
    for i, token in enumerate(tokens):
        res = resmap[token]
        atoms = active_atoms(res)
        names = {a.name for a in atoms}
        aa = gemmi.find_tabulated_residue(res.name).one_letter_code
        if (
            not {"N", "CA", "C", "O"} <= names
            or aa not in HEAVY_COUNTS
            or len(names - {"OXT"}) < HEAVY_COUNTS[aa]
        ):
            raise Excluded("포켓 잔기 중원자 좌표 불완전 " + token)
        if any(not math.isfinite(a.occ) or a.occ < MIN_OCCUPANCY for a in atoms):
            raise Excluded("포켓 원자 점유율 0.50 미만 " + token)
        confidence.append(next(a.b_iso for a in atoms if a.name == "CA"))
        points.extend(xyz(a) for a in atoms)
        labels.extend([i] * len(atoms))
    if kind == "AF2":
        metrics.update(
            mean_plddt=round(float(np.mean(confidence)), 2),
            min_plddt=round(min(confidence), 2),
        )
        if (
            not all(math.isfinite(v) for v in confidence)
            or np.mean(confidence) < LIMITS[policy][1]
            or min(confidence) < MIN_RESIDUE_PLDDT
        ):
            raise Excluded("실제 포켓 잔기의 pLDDT가 기준 미달")
    tree = cKDTree(points)
    labels = np.array(labels)
    refs, removed, components = environment(kind, sid)
    reference = None
    if removed is not None and removed.query(points)[0].min() < 3:
        raise Excluded("포켓이 수용체 준비에서 제거되는 금속·보조인자와 접촉")
    if row["method"] == "BioLiP2":
        # Match one ligand instance in this pocket, not a ligand elsewhere in the assembly.
        count = 0
        for coords in refs.get(row["label"], []):
            contacts = {labels[j] for hits in tree.query_ball_point(coords, 5) for j in hits}
            if len(contacts) > count:
                count, reference = len(contacts), coords
        if count < 3:
            raise Excluded("관찰 리간드와 포켓의 국소 접촉 근거 부족")
        metrics["reference_contacts"] = count
    metrics["target_residues"] = target_count
    metrics["residues"] = len(tokens)
    return (
        metrics,
        tree,
        labels,
        {i for i, t in enumerate(tokens) if accession in targets[t]},
        removed,
        component_index(components, reference),
    )


def pdbqt_xyz(lines):
    return np.asarray(
        [
            [float(l[30:38]), float(l[38:46]), float(l[46:54])]
            for l in lines
            if l.startswith(("ATOM  ", "HETATM"))
            and l.split()[-1] not in ("H", "HD", "HS")
        ]
    ).reshape(-1, 3)


def prepared_environment(work, present):
    receptor = cKDTree(pdbqt_xyz((work / "receptor.pdbqt").read_text().splitlines()))
    omitted = []
    for line in (work / "structure.pdb").read_text().splitlines():
        if (
            line.startswith("ATOM  ")
            and line[16] in (" ", "A")
            and line[76:78].strip() not in ("H", "D")
        ):
            key = (line[21].strip(), int(line[22:26]), line[26].strip())
            if key not in present:
                omitted.append(
                    [float(line[30:38]), float(line[38:46]), float(line[46:54])]
                )
    return receptor, cKDTree(omitted) if omitted else None


def select_poses(work, manifest, site, prepared):
    metrics, pocket, labels, target, removed, components = site
    receptor, omitted = prepared
    expected = len(pdbqt_xyz((work / "ligand.pdbqt").read_text().splitlines()))
    output = work / "poses.pdbqt"
    original = output.read_text()
    models = re.findall(r"^MODEL\s+\d+[^\n]*\n.*?^ENDMDL[^\n]*", original, re.M | re.S)
    if len(models) != len(manifest["energies"]):
        raise Excluded("포즈와 점수 개수 불일치")
    accepted = []
    for index, (block, energy) in enumerate(zip(models, manifest["energies"]), 1):
        atoms = pdbqt_xyz(block.splitlines())
        if (
            not len(atoms)
            or len(atoms) != expected
            or not np.isfinite(atoms).all()
            or energy >= 0
        ):
            continue
        if omitted is not None and omitted.query(atoms)[0].min() < 4.5:
            continue
        if receptor.query(atoms)[0].min() < 1.8:
            continue
        if removed is not None and removed.query(atoms)[0].min() < 4:
            continue
        hits = pocket.query_ball_point(atoms, 4.5)
        coverage = sum(bool(h) for h in hits) / len(atoms)
        contacts = {labels[j] for h in hits for j in h} & target
        if coverage < 0.5 or len(contacts) < 3:
            continue
        accepted.append((energy, index, block, round(coverage, 3), len(contacts)))
    if not accepted:
        raise Excluded("리간드 포즈 중 충돌·포켓 접촉 기준을 통과한 포즈 없음")
    accepted.sort()
    energy, index, best, coverage, contacts = accepted[0]
    (work / "poses_raw.pdbqt").write_text(original)
    output.write_text(
        "".join(
            re.sub(r"^MODEL\s+\d+", "MODEL " + str(i), p[2]) + "\n"
            for i, p in enumerate(accepted, 1)
        )
    )
    manifest["energies"] = [p[0] for p in accepted]
    manifest["quality"] = dict(
        metrics,
        source_pose=index,
        removed_overlap=overlap_names(components, pdbqt_xyz(best.splitlines())),
        accepted_poses=len(accepted),
        raw_poses=len(models),
        pocket_contact_fraction=coverage,
        target_contacts=contacts,
    )
