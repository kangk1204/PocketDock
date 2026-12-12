import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rdkit import Chem

from pose_rmsd import first_pose_sdf, pose_dispersion


def ethane_pose(index, left, right):
    lines = [f"MODEL {index}", "REMARK SMILES CC", "REMARK SMILES IDX 1 1 2 2", "ROOT"]
    for serial, x in enumerate([left, right], 1):
        lines.append(
            f"ATOM  {serial:5}  C   UNL     1    {x:8.3f}{0.0:8.3f}{0.0:8.3f}  1.00  0.00    +0.000 C"
        )
    return "\n".join([*lines, "ENDROOT", "TORSDOF 0", "ENDMDL", ""])


class PoseRmsdTests(unittest.TestCase):
    def test_view_preserves_ring_bonds_and_mapped_coordinates_in_legacy_pose(self):
        lines = ["MODEL 1", "REMARK SMILES C1CC1", "REMARK SMILES IDX 2 1 3 2 1 3", "ROOT"]
        points = [(18.2, 3.0, -8.0), (19.6, 3.0, -8.0), (18.9, 4.2, -8.0)]
        for i, (x, y, z) in enumerate(points, 1):
            lines.append(f"ATOM  {i:5}  C   UNL     1    {x:8.3f}{y:8.3f}{z:8.3f}  1.00  0.00    +0.000 C")
        first = "\n".join([*lines, "ENDROOT", "TORSDOF 0", ""])
        for record in (first, first + "ENDMDL\n" + ethane_pose(2, 0, 1.5)):
            mol = Chem.MolFromMolBlock(first_pose_sdf(record))
            self.assertEqual(Chem.MolToSmiles(mol), "C1CC1")
            self.assertEqual(mol.GetNumBonds(), 3)
            self.assertEqual(mol.GetConformer().GetPositions().tolist(),
                             [list(points[i]) for i in (2, 0, 1)])

    def test_symmetry_translation_and_exclusion_of_reference(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "poses.pdbqt"
            path.write_text(
                ethane_pose(1, 0, 1.5) + ethane_pose(2, 1.5, 0) + ethane_pose(3, 3, 4.5)
            )
            report = pose_dispersion(path, 3)
            self.assertEqual(report["pose_rmsd_n"], 2)
            self.assertEqual(report["pose_rmsd_median_A"], 1.5)
            per_pose = pose_dispersion(path, 3, include_values=True)
            self.assertEqual(per_pose["pose_rmsd_values_A"], [0.0, 0.0, 3.0])
            self.assertIsNone(
                pose_dispersion(path, 4, include_values=True)["pose_rmsd_values_A"]
            )
            with patch("pose_rmsd.MAX_MAPPINGS", 1):
                self.assertEqual(
                    pose_dispersion(path, 3)["pose_rmsd_status"], "symmetry_limit"
                )
            self.assertIsNone(pose_dispersion(path, 4)["pose_rmsd_median_A"])
            path.write_text(ethane_pose(1, 0, 1.5))
            self.assertEqual(
                pose_dispersion(path, 1, include_values=True)["pose_rmsd_values_A"],
                [0.0],
            )
            self.assertEqual(
                pose_dispersion(path, 1)["pose_rmsd_status"], "single_pose"
            )
