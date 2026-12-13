"""Exercise printed labels, typed values and internal links after XLSX round trips."""

import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from openpyxl import load_workbook

import analysis_reports as reports
from library_excel import archive_workbook, member_workbook, result_workbook


class ExcelGuideTests(TestCase):
    def read(self, payload, data_sheets):
        book = load_workbook(BytesIO(payload))
        # Excel repairs conflicting pane selections even if openpyxl reads them.
        with ZipFile(BytesIO(payload)) as archive:
            for index, ws in enumerate(book, 1):
                xml = ET.fromstring(archive.read(f"xl/worksheets/sheet{index}.xml"))
                pane = xml.find(".//{*}pane")
                if pane is None:
                    continue
                expected = (["topRight", "bottomLeft", "bottomRight"]
                            if pane.get("xSplit") else ["bottomLeft"])
                selections = [node.get("pane") for node in xml.findall(".//{*}selection")]
                self.assertCountEqual(selections, expected, ws.title)
        guide = book.active
        self.assertEqual(book.sheetnames[0], "지표 설명")
        self.assertEqual(guide.title, "지표 설명")
        self.assertEqual(guide.freeze_panes, "A4")
        self.assertEqual(guide.auto_filter.ref, f"A3:D{guide.max_row}")
        entries = {}
        for field, meaning, reading, tab in guide.iter_rows(min_row=4):
            self.assertTrue(meaning.value and reading.value)
            self.assertIsNone(tab.hyperlink.target)
            title, address = tab.hyperlink.location.split("!")
            self.assertEqual(title, f"'{tab.value}'")
            self.assertEqual(book[tab.value][address].value, field.value)
            entries[tab.value, field.value] = (meaning.value, reading.value)
        for title in data_sheets:
            self.assertEqual(
                [name for sheet, name in entries if sheet == title],
                [cell.value for cell in book[title][1]],
            )
        return entries

    def test_empty_panel_and_conditional_settings(self):
        req = dict(accession="TEST", exhaustiveness=4, strategy="full", category="drug", profile="standard",
                   version="sample", recommendation={"excluded": {"sample": 2}})
        payload = result_workbook(dict(id="sample", request=json.dumps(req)), [])
        fields = self.read(payload, ["화합물별 결과", "구조 검토", "구조·포켓 비교", "공급사별 제품", "제외 사유"])
        self.assertIn(("실행 정보", "평균 pLDDT"), fields)
        self.assertIn("표준편차", fields["화합물별 결과", "동일 포켓 상대 점수"][1])
        self.assertIn("상충", fields["화합물별 결과", "clinical_failure · 기록"][1])

    def test_member_and_archive_only_explain_included_fields(self):
        payload = member_workbook([], version="example", category="drug", profile="standard",
                                  panel_size=10, excluded=False, query="", sort="default", direction="asc")
        fields = self.read(payload, ["화합물 목록"])
        self.assertIn("1 µM", fields["화합물 목록", "예측 logS"][1])
        self.assertNotIn(("화합물 목록", "Vina LE"), fields)
        fields = self.read(archive_workbook("job", dict(version="old", accession="ACC"), []), ["보관 기록"])
        self.assertIn("failed", fields["보관 기록", "상태"][1])

    def test_workbench_zip_with_and_without_comparison(self):
        job = "a" * 32
        view = dict(job=job, accession="TEST", pocket_id=8, sid="pdb")
        info = dict(pocket=dict(id=8, sid="pdb", method="test", label="site"), energies=[-6.2])
        candidate = dict(winner=True, sid="pdb", pocket_id=8, label="site", method="test", energy=-6.2)
        with TemporaryDirectory() as tmp, patch.object(reports, "JOBS", Path(tmp)), \
                patch.object(reports.library_report, "standalone", return_value=b"html"):
            folder = Path(tmp) / job
            folder.mkdir()
            (folder / "request.json").write_text(json.dumps(dict(accession="TEST", format="smiles", ligand="CC")))
            (folder / "result.json").write_text(json.dumps(info))
            for candidates in ([], [candidate]):
                with patch.object(reports, "comparison_views", return_value=candidates):
                    payload = reports.workbench_bundle(job, view)
                with ZipFile(BytesIO(payload)) as z:
                    data = z.read(next(n for n in z.namelist() if n.endswith(".xlsx")))
                tabs = ["포즈별 점수", "구조 검토"] + (["후보별 결과"] if candidates else [])
                fields = self.read(data, tabs)
                self.assertIn("실행 ID", fields["구조 검토", "화합물 ID"][0])
                self.assertEqual(("후보별 결과", "구분") in fields, bool(candidates))

    def test_refresh_only_workbench_zips_with_conflicting_views(self):
        job = "c" * 32
        with TemporaryDirectory() as tmp, patch.object(reports, "REPORTS", Path(tmp)):
            for kind in ("library", "workbench"):
                old = Path(tmp) / f"PocketDock-{kind}-review3-{job}.zip"
                old.write_bytes(b"saved")
            self.assertEqual(reports.status("library", job), "ready")
            self.assertEqual(reports.status("workbench", job), "absent")
            reports.destination("workbench", job).write_bytes(b"new")
            self.assertEqual(reports.destination("workbench", job, original=True).read_bytes(), b"saved")

    def test_previous_zip_stays_available_without_hiding_new_guide(self):
        job = "b" * 32
        with TemporaryDirectory() as tmp, patch.object(reports, "REPORTS", Path(tmp)):
            old = Path(tmp) / f"PocketDock-library-review2-{job}.zip"
            old.write_bytes(b"before")
            self.assertEqual(reports.status("library", job), "absent")
            reports.destination("library", job).write_bytes(b"after")
            self.assertEqual(reports.destination("library", job, original=True).read_bytes(), b"before")
