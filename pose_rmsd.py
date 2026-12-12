"""Reconstruct stored ligand poses and compare them in the receptor frame."""

import numpy as np
from meeko import PDBQTMolecule, RDKitMolCreate
from rdkit import Chem

# Avoid reporting a minimum from a truncated symmetry search.
MAX_MAPPINGS = 4096


def first_pose_sdf(pdbqt):
    """Use the stored Meeko atom map for coordinates and the original bond graph."""
    first = pdbqt.split("ENDMDL", 1)[0].rstrip() + "\n"
    if first.startswith("MODEL"):
        first += "ENDMDL\n"  # Older saved views omit the model terminator.
    try:
        molecules = RDKitMolCreate.from_pdbqt_mol(PDBQTMolecule(first, skip_typing=True))
        if len(molecules) != 1 or molecules[0] is None:
            raise ValueError
        mol = Chem.RemoveAllHs(molecules[0])
        if not mol.GetNumAtoms() or not np.isfinite(mol.GetConformer().GetPositions()).all():
            raise ValueError
        return Chem.MolToMolBlock(mol) + "$$$$\n"
    except (ValueError, TypeError, RuntimeError, KeyError, IndexError, AttributeError) as exc:
        raise ValueError("저장된 포즈의 원자 좌표와 결합 정보를 연결할 수 없습니다.") from exc


def pose_dispersion(path, expected_poses, *, include_values=False):
    result = {
        "pose_rmsd_median_A": None,
        "pose_rmsd_n": 0,
        "pose_rmsd_status": "unavailable",
    }
    if include_values:
        result["pose_rmsd_values_A"] = None
    if expected_poses == 1 and not include_values:
        return {**result, "pose_rmsd_status": "single_pose"}
    try:
        pdbqt = PDBQTMolecule(path.read_text(), skip_typing=True)
        mols = RDKitMolCreate.from_pdbqt_mol(pdbqt)
        if len(mols) != 1 or mols[0] is None:
            return result
        mol = Chem.RemoveAllHs(mols[0])
        if (
            expected_poses < 1
            or mol.GetNumConformers() != expected_poses
            or not mol.GetNumAtoms()
        ):
            return result
        if expected_poses == 1:
            if not np.isfinite(mol.GetConformer().GetPositions()).all():
                return result
            return {
                **result,
                "pose_rmsd_status": "single_pose",
                "pose_rmsd_values_A": [0.0],
            }
        matches = mol.GetSubstructMatches(
            mol, uniquify=False, useChirality=True, maxMatches=MAX_MAPPINGS + 1
        )
        if len(matches) > MAX_MAPPINGS:
            return {**result, "pose_rmsd_status": "symmetry_limit"}
        if not matches:
            return result
        maps = np.asarray(matches)
        conformers = list(mol.GetConformers())
        reference = conformers[0].GetPositions()
        distances = []
        for conf in conformers[1:]:
            # Coordinates already share a receptor frame. Keep translations and rotations.
            delta = conf.GetPositions()[maps] - reference
            squared = np.einsum("mij,mij->m", delta, delta)
            distances.append(float(np.sqrt(squared.min() / mol.GetNumAtoms())))
        if not np.isfinite(distances).all():
            return result
    except (
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        AttributeError,
    ):
        return result
    if include_values:
        result["pose_rmsd_values_A"] = [0.0, *(round(x, 4) for x in distances)]
    return {
        **result,
        "pose_rmsd_median_A": round(float(np.median(distances)), 4),
        "pose_rmsd_n": len(distances),
        "pose_rmsd_status": "ok",
    }
