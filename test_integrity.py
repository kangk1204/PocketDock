"""Regression tests for input identity, source evidence and result lineage."""

import csv
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException
from openpyxl import load_workbook
from rdkit import Chem

import app
import library_runs as runs
from docking import parse_sdf, parse_smiles
from library_catalog import preview_item
from library_excel import result_workbook
from library_search import replay
from library_sources import audit_product, water_value


class IntegrityTests(TestCase):
    def test_single_sdf_preview_and_boundaries(self):
        block = Chem.MolToMolBlock(Chem.MolFromSmiles("CCO"))
        sdf = block + "> <Sample>\n1\n\n$$$$\n"
        preview = app.smiles_preview(app.Preview(format="sdf", ligand=sdf))
        self.assertEqual(preview["smiles"], "CCO")
        self.assertIn("<svg", preview["svg"])
        for invalid in (block + block, sdf + block, sdf + "$$$$\n", block + "extra", block.split("M  END")[0]):
            with self.assertRaises(ValueError):
                parse_sdf(invalid)

    def test_sku_match_and_structure_hold(self):
        row = dict(smiles="CCO", offers=[
            dict(sku="S111", name="first", smiles="OCC", url="a"),
            dict(sku="S11", name="second", smiles="CCC", url="b"),
        ])
        for query in ("s11", "second"):
            item = preview_item(row, query)
            self.assertEqual(item["matched_offer"], 1)
            self.assertEqual([o["url"] for o in item["offers"]], ["a", ""])
        self.assertEqual(row["offers"][1]["url"], "b")

    def test_saved_protein_identity_and_cache_scope(self):
        self.assertEqual(len({runs.cache_key("a", "CC"), runs.cache_key("b", "CC"), runs.cache_key("a", "CCC")}), 3)
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            key = runs.store_protein(folder, b"one")
            site = {"protein_sha256": key}
            self.assertEqual(runs.saved_protein(folder, site), "one")
            (folder / (key + ".pdb")).write_bytes(b"two")
            with self.assertRaises(ValueError):
                runs.saved_protein(folder, site)

    def test_one_smiles_only(self):
        for value in ("CCO CCC", "CCO\nCCC", "CCO\tCCC", "CCO.CCC", "CCO name"):
            with self.subTest(value=value), self.assertRaises(HTTPException) as caught:
                app.smiles_preview(app.Preview(ligand=value))
            self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(parse_smiles(" CCO ").GetNumHeavyAtoms(), 3)
        self.assertEqual(app.smiles_preview(app.Preview(ligand="CC(O)F"))["missing"], 1)

    def test_sheet_conflict_and_zero(self):
        product = {"sku": "A1", "smiles": "CCO"}
        entries = [
            {"smiles": "OCC", "water": water_value(0)},
            {"smiles": "CCO", "water": water_value(None)},
        ]

        def audit():
            return audit_product(product, {"A1": entries})

        self.assertFalse(audit()["conflict"])
        self.assertEqual(audit()["water"], "0")
        entries.reverse()
        self.assertEqual(audit()["water"], "0")
        for value in ["CCC", "CCO\nClCl", None]:
            entries[0]["smiles"] = value
            self.assertTrue(audit()["conflict"])
        self.assertTrue(audit_product(product, {})["conflict"])

    def test_sparse_reference_cannot_pass(self):
        rows = [
            {
                "id": str(i),
                "group": 0,
                "leaf": 0,
                "scaffold": str(i),
                "neighbors": [],
                "centrality": -i,
            }
            for i in range(500)
        ]
        for n in [25, 399, 400]:
            scores = {
                str(i): (-10 if i < 25 else -1) if i < n else None for i in range(500)
            }
            estimate = replay(rows, scores)
            self.assertEqual(estimate["valid"], n)
            self.assertEqual(estimate["passed"], n >= 400)
        scores["0"] = float("nan")
        self.assertIsNone(replay(rows, scores))

    def test_score_context_separates_sites_and_ignores_unverified_poses(self):
        base = dict(input_smiles="CCO", status="accepted", tier="matched",
                    result_structure="1abc", result_pocket=1, energy=-6)
        rows = [base.copy(), dict(base, energy=-3, result_structure="1ABC"),
                dict(base, result_pocket=2), dict(base, result_structure="2abc"),
                dict(base, tier="review"), dict(base, tier="quarantined"),
                dict(base, status="unsearched", energy=None),
                dict(base, result_pocket=2)]
        runs.score_context(rows)
        self.assertEqual([r["site_z"] for r in rows], [1, -1] + [None] * 6)
        self.assertEqual([r["site_n"] for r in rows], [2, 2, 2, 1, None, None, None, 2])
        self.assertEqual(rows[0]["site_mean"], -4.5)
        self.assertEqual(rows[0]["site_sd"], 1.5)
        self.assertEqual(rows[0]["vina_le"], 2)
        self.assertEqual(rows[0]["heavy_atoms"], 3)
        self.assertTrue(all(r["vina_le"] is None for r in rows[4:7]))

    def test_fixed_annotation_exports_and_rank(self):
        req = {
            "version": "old",
            "accession": "P00533",
            "pocket": 42,
            "strategy": "full",
            "category": "drug",
            "profile": "loose",
            "exhaustiveness": 4,
            "smart": True,
        }
        run = {"request": json.dumps(req), "id": "example", "status": "complete"}
        source = {
            "group": 0,
            "scaffold": "ring",
            "offers": [
                {
                    "sku": "S1",
                    "vendor": "vendor",
                    "checked": "2026-01-01",
                    "url": "url",
                    "evidence": "stock",
                    "smiles": "CCO",
                }
            ],
            "sa": 4,
            "logS": -6,
            "ro5": 0,
            "tox": {},
            "smiles": "CCO",
            "interference": ["alert"],
        }
        members = [dict(source, id=k, name=k) for k in "azbcd"]
        members[1]["offers"] = [dict(source["offers"][0], sku="Q1")]
        saved = [
            {
                "cid": k,
                "status": "accepted",
                "stage": "full",
                "detail": "",
                "metrics": "{}",
                "pose": k,
                "energy": -9 + i,
            }
            for i, k in enumerate("azbc")
        ]
        site = {"id": 42, "sid": "1xkk", "method": "test", "label": "2"}
        with (
            patch.object(runs, "getjob", return_value=run),
            patch.object(runs, "members", return_value=members),
            patch.object(runs, "panel", return_value=([], [(members[0], ["예측 수용해도"])], {})) as standard,
            patch.object(runs, "done_rows", return_value=saved),
            patch.object(runs, "property_reference", return_value=None),
            patch.object(runs, "compound_index", return_value={}),
            patch.object(runs, "fixed_metadata", return_value=site),
            patch.object(runs, "quarantine", return_value={"Q1": []}),
            patch.object(
                runs, "annotation", return_value={"unassigned": 0, "status": "ok"}
            ),
            patch.object(
                runs,
                "pose_identity",
                side_effect=lambda k: ("x" if k == "b" else k, "CCO"),
            ),
        ):
            rows = runs.result_rows("example")
        standard.assert_called_once_with("old", "drug", "standard")
        self.assertEqual(rows[0]["standard_exclusions"], ["예측 수용해도"])
        self.assertEqual([r["tier_rank"] for r in rows], [1, None, 1, 2, None])
        self.assertEqual(
            [r["tier"] for r in rows], ["matched", "quarantined", "review", "matched", "unscored"]
        )
        with (
            patch.object(runs, "getjob", return_value=run),
            patch.object(runs, "result_rows", return_value=rows),
        ):
            csv_rows = list(
                csv.DictReader(io.StringIO(runs.csv_result("example").lstrip("\ufeff")))
            )
        book = load_workbook(io.BytesIO(result_workbook(run, rows)))
        self.assertEqual(len(book.worksheets), 6)
        self.assertEqual([r["pocket_rank"] for r in rows], [1, None, 2, 3, None])
        self.assertTrue(rows[1]["offer"]["review"])
        values = iter(book.worksheets[0].values)
        headers = next(values)
        for r, line, csv_row in zip(rows, values, csv_rows, strict=True):
            x = dict(zip(headers, line, strict=True))
            if r["cid"] == "z":
                self.assertEqual(x["구조 검토 등급"], "격리 · 순위 제외")
                self.assertEqual(csv_row["tier_rank"], "")
            self.assertEqual(x["화합물 ID"], r["cid"])
            self.assertEqual(x["Vina LE"], r["vina_le"])
            self.assertEqual(x["동일 포켓 상대 점수"], r["site_z"])
            self.assertEqual(csv_row["standard_exclusions"], x["표준 필터 제외 사유"] or "")
            self.assertEqual(csv_row["site_z"], "" if r["site_z"] is None else str(r["site_z"]))
            self.assertEqual(x["대표 구조"], "1XKK")
            self.assertEqual(x["포켓 방법"], csv_row["representative_method"])
            self.assertEqual(x["PAINS 간섭 경고"], "alert")
            self.assertEqual(x["등급 내 순위"], r["tier_rank"])
