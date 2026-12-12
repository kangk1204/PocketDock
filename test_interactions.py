from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from interactions import contact_report


def atom(serial, name, kind, x, res="LIG", chain="A", ins=" "):
    return f"ATOM  {serial:5} {name:4s} {res:3s} {chain}   1{ins}   {x:8.3f}{0.0:8.3f}{0.0:8.3f}  1.00  0.00    +0.000 {kind}\n"


class ContactTests(unittest.TestCase):
    def test_cross_chain_contacts_polar_pairs_and_recurrence(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            # Only chain A has a donor. The close C atom of chain B creates a clash.
            rec = atom(1, "N", "N", 0, "ALA") + atom(2, "H", "HD", 1, "ALA")
            rec += atom(3, "CA", "C", 4, "ALA", "B", "A") + atom(
                4, "N", "N", 0, "ALA", "C"
            )
            lig = atom(1, "O", "OA", 3) + atom(2, "C", "C", 7.5)
            second = atom(1, "O", "OA", 8.5) + atom(2, "C", "C", 20)
            (folder / "receptor.pdbqt").write_text(rec)
            (folder / "ligand.pdbqt").write_text(lig)
            (folder / "poses.pdbqt").write_text(
                f"MODEL 1\n{lig}ENDMDL\nMODEL 2\n{second}ENDMDL\n"
            )
            r = contact_report(folder)
            self.assertEqual(r["min_distance_A"], 1.0)
            self.assertEqual(r["median_nearest_A"], 2.25)
            self.assertEqual(r["clash_pairs"], 1)
            self.assertEqual(
                [
                    (p["residue"], p["distance_A"], p["donor_sides"])
                    for p in r["polar_pairs"]
                ],
                [("A:ALA 1", 3.0, ["protein"])],
            )
            self.assertEqual(
                {row["residue"]: row["contact_poses"] for row in r["residues"]},
                {"A:ALA 1": 1, "B:ALA 1A": 2, "C:ALA 1": 1},
            )

    def test_polar_hydrogen_typing_from_input_and_empty_contacts(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "receptor.pdbqt").write_text(atom(1, "O", "OA", 0))
            lig = atom(1, "N", "N", 3) + atom(2, "H", "HD", 4)
            (folder / "ligand.pdbqt").write_text(lig)
            (folder / "poses.pdbqt").write_text("MODEL 1\n" + lig + "ENDMDL\n")
            self.assertEqual(
                contact_report(folder)["polar_pairs"][0]["donor_sides"], ["ligand"]
            )
            (folder / "receptor.pdbqt").write_text(atom(1, "O", "OA", 10))
            r = contact_report(folder)
            self.assertEqual(r["residues"], [])
            self.assertEqual(r["min_distance_A"], 7.0)
            (folder / "poses.pdbqt").write_text(
                "MODEL 1\n" + atom(7, "N", "N", 3) + "ENDMDL\n"
            )
            with self.assertRaises(ValueError):
                contact_report(folder)
