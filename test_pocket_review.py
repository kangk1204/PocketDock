import hashlib
import sqlite3
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

import gemmi

import app
import docking
import library_report
from pocket_review import summarize


class ReviewTests(TestCase):
    def test_pdb_lookup_keeps_multiple_targets_and_matching_gene(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.executescript("""
          CREATE TABLE structures(acc,kind,sid);
          CREATE TABLE proteins(acc,genes,name);
          INSERT INTO proteins VALUES('A','X','x'),('B','Y','y'),('C','1ABC','z');
          INSERT INTO structures VALUES('A','PDB','1abc'),('B','PDB','1abc'),('C','PDB','2xyz');
        """)
        with patch("app.connect", return_value=db):
            hits = app.search(" 1AbC ")
        self.assertEqual(
            [(r["acc"], r.get("pdb")) for r in hits],
            [("A", "1abc"), ("B", "1abc"), ("C", None)],
        )
        self.assertFalse(any(h["auto_select"] for h in hits))

    def test_symbol_and_other_proteins_alias_are_never_interchangeable(self):
        def search(term, with_structure=False):
            db = sqlite3.connect(":memory:")
            db.row_factory = sqlite3.Row
            db.executescript("""
              CREATE TABLE structures(acc,kind,sid);
              CREATE TABLE proteins(acc,genes,name);
              INSERT INTO proteins VALUES
                ('P10451','SPP1 BNSP OPN PSEC0156','Osteopontin (OPN)'),
                ('Q9BX95','SGPP1 SPP1','Sphingosine-1-phosphate phosphatase 1 (Spp1)'),
                ('Q1MSJ5','CSPP1 CSPP','Centrosome protein');
              INSERT INTO structures VALUES ('Q9BX95','AF','x'),('Q1MSJ5','AF','y');
            """)
            if with_structure:
                db.execute("INSERT INTO structures VALUES ('P10451','AF','z')")
            with patch("app.connect", return_value=db):
                return app.search(term)

        for available in (False, True):
            hits = search("  spp1 ", available)
            self.assertEqual(
                [(h["symbol"], h["acc"], h["match"]) for h in hits],
                [
                    ("SPP1", "P10451", "symbol"),
                    ("SGPP1", "Q9BX95", "alias"),
                    ("CSPP1", "Q1MSJ5", "partial"),
                ],
            )
            self.assertEqual(hits[0]["available"], available)
            self.assertFalse(any(h["auto_select"] for h in hits))
        for term in ("OPN", "Osteopontin", "P10451"):
            hit = search(term)[0]
            self.assertEqual((hit["acc"], hit["protein"]), ("P10451", "Osteopontin"))
            self.assertFalse(hit["available"] or hit["auto_select"])
        for term in ("sgpp1", "q9bx95"):
            hit = search(term)[0]
            self.assertEqual(hit["acc"], "Q9BX95")
            self.assertTrue(hit["auto_select"])
        self.assertFalse(search("SGPP")[0]["auto_select"])
        self.assertFalse(search("CSPP")[0]["auto_select"])
        self.assertFalse(search("%"))

    def test_metrics_do_not_mix_chains_or_confidence_types(self):
        def residue(index):
            res = gemmi.Residue()
            res.name = "GLY"
            res.label_seq = index
            for name in ["N", "CA", "C", "O"]:
                atom = gemmi.Atom()
                atom.name = name
                atom.element = gemmi.Element(name[0])
                atom.b_iso = 82
                atom.occ = 0.25 if name == "O" else 1
                res.add_atom(atom)
            return res

        coords = {"A-G1": residue(1), "A-G3": residue(3), "B-G9": residue(9)}
        targets = {"A-G1": {"P"}, "A-G3": {"P"}, "B-G9": {"Q"}}
        for predicted in (True, False):
            r = summarize(coords, targets, ["A-G1", "B-G9"], "P", predicted)
            self.assertEqual(r["target_count"], 1)
            self.assertEqual(r["ca_mean"], 82)
            self.assertEqual(r["min_occupancy"], None if predicted else 0.25)
            self.assertEqual(r["incomplete"], [])
            self.assertEqual(len(r["gaps"]), 1)

    def check_sums(self, archive):
        with ZipFile(archive) as z:
            names = set(z.namelist()) - {"SHA256SUMS.txt"}
            self.assertTrue(names)
            for line in z.read("SHA256SUMS.txt").decode().splitlines():
                digest, name = line.split("  ", 1)
                names.remove(name)
                self.assertEqual(hashlib.sha256(z.read(name)).hexdigest(), digest)
            self.assertFalse(names)

    def test_download_integrity(self):
        with (
            TemporaryDirectory() as tmp,
            patch("docking.state"),
            patch("docking.contact_report", return_value={}),
        ):
            folder = Path(tmp)
            (folder / "poses.pdbqt").write_bytes(b"example")
            (folder / "worker.log").write_bytes(b"local paths")
            docking.finish(
                folder,
                dict(
                    energies=[0],
                    geometry={"center": [0] * 3},
                    vina={"size_" + a: 1 for a in "xyz"},
                ),
                completed=1,
            )
            self.check_sums(folder / "result.zip")
            with ZipFile(folder / "result.zip") as archive:
                self.assertNotIn("worker.log", archive.namelist())
        with (
            patch("library_report.runs.result_rows", return_value=[]),
            patch("library_report.html_report", return_value=b"html"),
            patch("library_report.result_workbook", return_value=b"excel"),
        ):
            _, content = library_report.export_results(
                dict(id="example", request='{"engine":"test","accession":"sample"}'),
                "zip",
            )
            self.check_sums(BytesIO(content))
