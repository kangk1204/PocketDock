"""The browser page and the workbook must contain the same products in the same order."""
import io
import unittest
from datetime import date
from unittest.mock import Mock, patch

from openpyxl import load_workbook

import library_api
from library_catalog import member_list


def compound(i, **overrides):
    return dict({
        "id": f"ID{i:03}", "name": f"Compound {i:03}", "smiles": "CCO",
        "sa": i % 7, "logS": -i, "qed": i / 100, "group": 0, "scaffold": "ring",
        "offers": [dict(vendor="Vendor", sku=f"{i:03}", name="A", checked="2026-12-11",
                        smiles="CCO", url="https://example.org/")],
    }, **overrides)


class MemberTableTests(unittest.TestCase):
    def setUp(self):
        router = Mock()
        library_api.register(router, None, None)
        self.endpoint = next(r.endpoint for r in router.include_router.call_args.args[0].routes
                             if r.path == "/api/library/panel")
        self.pool = [compound(i) for i in range(62)]
        self.removed = [(compound(70), ["Z", "B"]), (compound(71), ["A"])]
        self.enterContext(patch.object(library_api, "catalogue", return_value=(self.pool, self.removed, {})))
        self.enterContext(patch.object(library_api, "annotation", return_value={}))
        self.enterContext(patch.object(library_api, "require_skus", return_value={}))

    def preview(self, **args):
        return self.endpoint(**dict(dict(version="a"*16, category="drug", profile="standard",
                                         size=60, offset=0, limit=25), **args))

    def book(self, **args):
        response = self.preview(export="xlsx", **args)
        self.assertIn("attachment", response.headers["Content-Disposition"])
        return load_workbook(io.BytesIO(response.body))

    def test_sort_before_pagination_but_after_panel_selection(self):
        original = list(self.pool)
        result = self.preview(sort="logS")
        self.assertEqual(result["matches"], 60)
        self.assertEqual([r["logS"] for r in result["items"]], list(range(-59, -34)))
        second = self.preview(sort="logS", offset=25)
        self.assertEqual(second["items"][0]["logS"], -34)
        self.assertEqual(self.preview(sort="qed", direction="desc", limit=50, offset=50)["items"][0]["id"], "ID009")
        book = self.book(sort="logS", offset=25)
        rows = list(book["화합물 목록"].values)[1:]
        self.assertEqual([r[12] for r in rows], [r["id"] for r in reversed(original[:60])])
        self.assertEqual(rows[0][3].date(), date(2026, 12, 11))
        self.assertEqual(rows[-1][6], 0)
        self.assertEqual(self.pool, original)
        self.assertEqual(self.preview()["items"][0]["id"], "ID000")

    def test_quarantined_matching_sku_is_withheld_in_preview_and_workbook(self):
        self.pool[0]["offers"].append(dict(self.pool[0]["offers"][0], sku="HOLD"))
        with patch.object(library_api.runs, "quarantine", return_value={"HOLD": []}):
            item = self.preview(q="HOLD")["items"][0]
            self.assertEqual(item["matched_offer"], 1)
            self.assertTrue(item["offers"][1]["review"])
            self.assertFalse(item["offers"][1]["url"])
            self.assertTrue(item["offers"][0]["url"])
            sheet = self.book(q="HOLD")["화합물 목록"]
            self.assertEqual(sheet["K2"].value, "구매 보류")
            self.assertIsNone(sheet["L2"].value)

    def test_missing_last_and_stable_ties_in_both_directions(self):
        rows = [compound(i, qed=qed) for i, qed in enumerate([None, .5, 0, .5, None])]
        for direction, expected in [("asc", [2,1,3,0,4]), ("desc", [1,3,2,0,4])]:
            self.assertEqual(member_list(rows, [], False, "", "qed", direction), [rows[i] for i in expected])

    def test_matching_offer_and_literal_spreadsheet_text(self):
        for i, sku in enumerate(["Z005", "Z003"]):
            r = self.pool[i]
            r["name"] = "=1+1"
            r["offers"].append(dict(r["offers"][0], sku=sku, smiles="CCC", name="=SUM(1,2)"))
        opts = dict(q=" z00 ", sort="supplier")
        page = self.preview(**opts)
        self.assertEqual(page["matches"], 2)
        self.assertEqual(page["items"][0]["matched_offer"], 1)
        sheet = self.book(**opts)["화합물 목록"]
        self.assertEqual([sheet["C2"].value, sheet["C3"].value], ["Z003", "Z005"])
        self.assertEqual(sheet["A2"].data_type, "s")
        self.assertEqual(sheet["J2"].data_type, "s")
        self.assertEqual(sheet["K2"].value, "구매 보류")
        self.assertIsNone(sheet["L2"].value)
        self.assertEqual(self.preview(q="NO_MATCH")["matches"], 0)

    def test_exclusions_use_distinct_source_and_keep_reasons(self):
        opts = dict(excluded=True, sort="decision", size=1)
        page = self.preview(**opts)
        self.assertEqual([r["id"] for r in page["items"]], ["ID071", "ID070"])
        book = self.book(**opts)
        self.assertEqual(book["화합물 목록"]["I3"].value, "Z, B")
        self.assertEqual(book["화합물 목록"]["C2"].value, "071")
        self.assertEqual(dict(book["목록 조건"].values)["저장한 화합물 수"], 2)
        self.assertEqual(self.preview(q="id071", **opts)["matches"], 1)
        self.assertEqual(self.preview(q="id071")["matches"], 0)
