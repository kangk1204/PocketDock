"""Regression checks for choosing and exporting the same physically accepted pose."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from scipy.spatial import cKDTree

from quality import Excluded, component_index, overlap_names, select_poses


def atom(i, xyz):
    x, y, z = xyz
    return f"ATOM  {i:5d}  C   LIG A   1    {x:8.3f}{y:8.3f}{z:8.3f}  1.00  0.00     0.000 C"


class PoseSelectionTests(unittest.TestCase):
    def test_skips_clashing_top_pose_and_preserves_raw_energies(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            site_xyz = [[0.0, 0.0, 0.0], [3.0, 0.0, 0.0], [1.5, 2.0, 0.0]]
            tree = cKDTree(site_xyz)
            reference = np.array([[1., 1., 3.]])
            copy = np.array([[40., 40., 40.]])
            components = component_index([("REF", reference), ("REF", copy),
                                          ("HOH", np.array([[1., 1., 3.]])),
                                          ("ION", np.array([[2., 1., 3.]]))], reference)
            self.assertEqual(overlap_names(components, copy), "REF")
            site = ({}, tree, np.array([0, 1, 2]), {0, 1, 2}, None, components)
            ligand = atom(1, (0, 0, 0)) + "\n" + atom(2, (1, 0, 0))
            (work / "ligand.pdbqt").write_text(ligand)
            good = atom(1, (1, 1, 3)) + "\n" + atom(2, (2, 1, 3))
            raw = f"MODEL 1\nREMARK VINA RESULT: -9.0 0 0\n{ligand}\nENDMDL\nMODEL 2\nREMARK VINA RESULT: -6.0 0 0\n{good}\nENDMDL\n"
            (work / "poses.pdbqt").write_text(raw)
            manifest = {"energies": [-9.0, -6.0]}
            select_poses(work, manifest, site, (tree, None))
            self.assertEqual(manifest["energies"], [-6.0])
            self.assertEqual(manifest["quality"]["source_pose"], 2)
            self.assertEqual(manifest["quality"]["removed_overlap"], "HOH, ION")
            with self.assertRaises(Excluded):
                select_poses(work, manifest, (*site[:4], cKDTree(reference), components), (tree, None))
            self.assertIn(
                "MODEL 1\nREMARK VINA RESULT: -6.0", (work / "poses.pdbqt").read_text()
            )
            self.assertEqual((work / "poses_raw.pdbqt").read_text(), raw)

            # A geometrically good pose moves into a residue removed during preparation.
            with self.assertRaises(Excluded):
                select_poses(work, manifest, site, (tree, cKDTree([[2, 1, 4]])))


if __name__ == "__main__":
    unittest.main()
