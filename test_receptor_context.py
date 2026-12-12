"""Small synthetic coordinates exercise annotation without the live catalog."""

import hashlib
from unittest import TestCase

import gemmi
from openpyxl import Workbook

from library_excel import review_rows, review_sheet
from library_runs import pose_context
from receptor_context import columns, describe
from test_quality import atom


def record(
    serial, name, number, x, element="C", *, chain="A", insertion=" ", alt=" ", occ=1.0
):
    tag = "ATOM" if name == "ALA" else "HETATM"
    return (
        f"{tag:<6}{serial:5} {element:>4}{alt}{name:>3} {chain}{number:4}{insertion}   "
        f"{x:8.3f}{0:8.3f}{0:8.3f}{occ:6.2f} 12.00          {element:>2}\n"
    )


BASE = "".join(record(i, "ALA", i, i - 1) for i in range(1, 4))
SITE = {"id": 34, "sid": "TEST", "method": "BioLiP2", "label": "LIG", "kind": "PDB"}
PICK = [{"chain": "A", "resi": i} for i in range(1, 4)]
POSE = atom(1, (0, 0, 0))
REF = record(4, "LIG", 4, 1.1) + record(5, "LIG", 4, 2.2, "O")


class ReceptorTests(TestCase):
    def test_same_label_distinct_chain_insertion_and_ambiguous_assignment(self):
        other = record(6, "LIG", 4, 6.5, chain="B", insertion="Z")
        ctx = describe(BASE + REF + other, PICK, SITE, POSE)
        self.assertEqual(ctx["reference"], "matched")
        self.assertEqual(ctx["components"][0]["atoms"], [0, 1])
        self.assertEqual(ctx["components"][1]["icode"], "Z")
        self.assertEqual(columns(ctx)[1:], ["LIG A 4", "LIG A 4"])
        ambiguous = describe(
            BASE + REF + record(6, "LIG", 4, 1.1, chain="B"), PICK, SITE, POSE
        )
        self.assertEqual(ambiguous["reference"], "ambiguous")
        self.assertFalse(columns(ambiguous)[1])
        self.assertIn("LIG B 4", columns(ambiguous)[2])

    def test_thresholds_missing_atoms_first_pose_and_nonoverlapping_nearby(self):
        pdb = (
            BASE
            + record(4, "HOH", 4, 1.8, "O", occ=0.50)
            + record(5, "HOH", 5, 1.801, "O", alt="A")
            + record(6, "HOH", 6, 0, "O", alt="B")
            + record(7, "HOH", 7, 1, "O", occ=0.49)
            + record(8, "HOH", 8, 7, "O")
            + record(9, "HOH", 9, 7.001, "O")
        )
        site = dict(SITE, method="prank")
        ctx = describe(pdb, PICK, site, POSE + "\nENDMDL\n" + atom(1, (7, 0, 0)))
        rows = ctx["components"]
        self.assertEqual([r["resi"] for r in rows], [4, 5, 8])
        self.assertEqual([r["overlap"] for r in rows], [True, False, False])
        self.assertEqual(rows[2]["pocket_A"], 5)
        self.assertEqual(rows[0]["distance_A"], 1.8)
        self.assertEqual(
            ctx["structure_sha256"], hashlib.sha256(pdb.encode()).hexdigest()
        )
        moved = describe(pdb, PICK, site, atom(1, (7, 0, 0)))
        self.assertIn("HOH A 9", columns(moved)[2])
        self.assertNotEqual(ctx["pose_sha256"], moved["pose_sha256"])
        self.assertEqual(
            describe(pdb, PICK, site, atom(1, (10, 0, 0)))["summary"], "겹침 없음"
        )

    def test_preview_unknown_and_unverifiable_archives(self):
        ctx = describe(BASE + REF, PICK, SITE)
        self.assertEqual(ctx["status"], "preview")
        self.assertIsNone(ctx["components"][0]["overlap"])
        for source, selection, site, pose in [
            (BASE, PICK, SITE, POSE),
            (BASE + REF, PICK, dict(SITE, kind="AF2"), POSE),
            (BASE + REF, PICK, SITE, ""),
            (BASE + REF, [{"chain": "B", "resi": 1}], SITE, POSE),
        ]:
            self.assertEqual(
                describe(source, selection, site, pose)["summary"], "미평가"
            )
        self.assertEqual(
            pose_context(BASE + REF, PICK, POSE, {}, None, {"pocket": SITE})["summary"],
            "미평가",
        )

    def test_original_covalent_link_is_not_a_reference(self):
        pdb = BASE + REF
        s = gemmi.read_pdb_string(pdb)
        bond = gemmi.Connection()
        bond.type = gemmi.ConnectionType.Covale
        for addr, res in [(bond.partner1, s[0][0][0]), (bond.partner2, s[0][0][3])]:
            addr.chain_name = "A"
            addr.res_id.seqid = res.seqid
            addr.res_id.name = res.name
            addr.atom_name = "C"
        s.connections.append(bond)
        ctx = describe(s.make_pdb_string(), PICK, SITE, POSE)
        self.assertEqual(ctx["components"][0]["category"], "linked")
        self.assertEqual(ctx["reference"], "ambiguous")

    def test_metals_cofactors_and_excel_fields(self):
        pdb = (
            BASE
            + record(4, "ZN", 4, 2, "Zn")
            + record(5, "HEM", 5, 1, "Fe")
            + record(6, "GOL", 6, 3)
        )
        ctx = describe(pdb, PICK, SITE, POSE)
        self.assertEqual(
            [c["category"] for c in ctx["components"]], ["cofactor", "metal", "other"]
        )
        sheet = review_sheet(Workbook())
        review_rows(sheet, "=x", "mol", "TEST", 34, ctx)
        self.assertEqual(sheet["A2"].data_type, "s")
        self.assertEqual(sheet["G2"].value, "HEM")
        self.assertEqual(sheet["L2"].value, 1)
        self.assertEqual(sheet["M2"].value, "예")
        self.assertEqual(sheet["M3"].value, "아니요")

    def test_previous_report_is_preserved_when_an_annotated_copy_is_requested(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        import analysis_reports as reports

        with TemporaryDirectory() as tmp, patch.object(reports, "REPORTS", Path(tmp)):
            job = "a" * 32
            original = reports.destination("workbench", job, original=True)
            original.write_bytes(b"archive")
            self.assertEqual(reports.status("workbench", job), "absent")
            reports.destination("workbench", job).write_bytes(b"copy")
            self.assertEqual(reports.status("workbench", job), "ready")
            self.assertEqual(original.read_bytes(), b"archive")

    def test_windows_validation_detects_modified_installer(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from windows.verify_windows import check_package

        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            exe = folder / "PocketDock-Setup.exe"
            exe.write_bytes(b"example")
            checksum = hashlib.sha256(exe.read_bytes()).hexdigest()
            (folder / "SHA256SUMS.txt").write_text(f"{checksum}  {exe.name}\n")
            self.assertEqual(check_package(folder), checksum)
            exe.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                check_package(folder)
