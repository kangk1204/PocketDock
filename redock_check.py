"""Re-dock FABP4 3P6D/ZGB from connectivity alone, in the crystal receptor frame."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import gemmi
from rdkit import Chem
from rdkit.Chem.rdMolAlign import CalcRMS

from docking import dock_site, prepare_ligand, prepare_receptor
from library_runs import fixed_site
from pose_rmsd import first_pose_sdf
from quality import prepared_environment, select_poses
from structures import coordinates


def reference():
    block = gemmi.cif.read(str(coordinates("PDB", "3p6d")[0])).sole_block()
    residue = gemmi.make_structure_from_block(block)[0]["A"]["133"][0]
    if residue.name != "ZGB":
        raise ValueError("3P6D ZGB residue missing")
    mol = Chem.RWMol()
    positions = {}
    for atom in residue:
        if atom.altloc in ("A", "\x00") and not atom.element.is_hydrogen:
            index = mol.AddAtom(Chem.Atom(atom.element.name))
            positions[atom.name] = (index, atom.pos.tolist())
    orders = {"sing": Chem.BondType.SINGLE, "doub": Chem.BondType.DOUBLE}
    for code, a, b, order in block.find(
        "_chem_comp_bond.", ["comp_id", "atom_id_1", "atom_id_2", "value_order"]
    ):
        if code == "ZGB" and a in positions and b in positions:
            mol.AddBond(positions[a][0], positions[b][0], orders[order])
    Chem.SanitizeMol(mol)
    conf = Chem.Conformer(mol.GetNumAtoms())
    for index, xyz in positions.values():
        conf.SetAtomPosition(index, xyz)
    mol.AddConformer(conf)
    if mol.GetNumAtoms() != 14 or len(Chem.GetMolFrags(mol)) != 1:
        raise ValueError("Incomplete ZGB reference")
    return mol


def check():
    ref = reference()
    req = {
        "accession": "P15090",
        "pocket": 2485376,
        "padding": 4,
        "exhaustiveness": 8,
        "format": "smiles",
        "ligand": Chem.MolToSmiles(ref),
    }
    row, site, geo, pdb, size = fixed_site(req)
    if row["sid"] != "3p6d" or row["label"] != "ZGB":
        raise ValueError("Catalog pocket changed")
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        diameter = prepare_ligand(req, work)
        present = prepare_receptor(work, pdb)
        manifest = dock_site(
            work, req, row, geo, diameter, present, pdb, fixed_size=size
        )
        select_poses(work, manifest, site, prepared_environment(work, present))
        blocks = (work / "poses.pdbqt").read_text().split("ENDMDL")
        # CalcRMS preserves the receptor frame and considers symmetry-equivalent matches.
        values = [
            CalcRMS(Chem.MolFromMolBlock(first_pose_sdf(b.strip())), ref)
            for b in blocks
            if b.strip()
        ]
        return {
            "reference": "3P6D ZGB A133 alt A",
            "top_A": values[0],
            "best_A": min(values),
            "accepted": len(values),
            "energies": manifest["energies"],
        }


if __name__ == "__main__":
    print(json.dumps(check(), indent=2))
