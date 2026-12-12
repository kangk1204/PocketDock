"""Local Excel + self-contained Mol* bundles, generated only from saved results."""

import hashlib
import json
import logging
import threading
from io import BytesIO
from typing import Literal
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

import library_api
import library_report
import projects
from docking import JOBS
from library_excel import append_row
from runtime_paths import DATA, VERSION

REPORTS = DATA / "exports" / "reports"
Kind = Literal["library", "workbench"]
guard = threading.Lock()
writing = set()
log = logging.getLogger(__name__)


def destination(kind, job):
    return REPORTS / f"PocketDock-{kind}-{UUID(job).hex}.zip"


def status(kind, job):
    path = destination(kind, job)
    with guard:
        if path in writing:
            return "writing"
    if path.is_file():
        return "ready"
    return "failed" if path.with_suffix(".error").exists() else "absent"


def workbench_bundle(job, view):
    folder = JOBS / job
    req = json.loads((folder / "request.json").read_text())
    info = json.loads((folder / "result.json").read_text())
    if (
        view["job"] != job
        or view["accession"] != req["accession"]
        or view["pocket_id"] != info["pocket"]["id"]
    ):
        raise ValueError("결과와 입력을 확인하세요.")
    site = info["pocket"]
    stopped = (info.get("comparison") or {}).get("stopped")
    values = [
        ("표적 단백질", req["accession"]),
        ("화합물", projects.ligand_label(req)),
        ("실행 상태", "비교 중단 · 중단 전까지의 대표 포즈" if stopped else "완료"),
        ("단백질 구조", site["sid"].upper()),
        ("포켓 ID", site["id"]),
        ("포켓", f"{site['method']} · {site['label']}"),
        ("대표 Vina 점수 (kcal/mol)", info["energies"][0]),
        ("탐색 강도", info["vina"]["exhaustiveness"]),
        ("CPU 수", info["vina"].get("cpu")),
        ("난수 시드", info["vina"].get("seed")),
        ("계산 엔진", info.get("engine")),
        ("실행 ID", job),
        ("보고서 버전", VERSION),
        ("포즈 SHA-256", info.get("pose_sha256")),
        ("단백질 SHA-256", info.get("structure_sha256")),
    ]
    book = Workbook()
    sheet = book.active
    sheet.title = "실행 정보"
    append_row(sheet, ["항목", "값"])
    for row in values:
        append_row(sheet, row)
    scores = book.create_sheet("포즈별 점수")
    append_row(scores, ["포즈 번호", "Vina (kcal/mol)"])
    for i, energy in enumerate(info["energies"], start=1):
        append_row(scores, [i, energy])
    for ws in (sheet, scores):
        ws.column_dimensions["A"].width = 32
        ws.column_dimensions["B"].width = 76
        ws.freeze_panes = "A2"
        for cell in ws[1]:
            cell.fill = PatternFill("solid", fgColor="116558")
            cell.font = Font(bold=True, color="FFFFFF")
    xlsx = BytesIO()
    book.save(xlsx)
    html = library_report.standalone(
        "workbench-report.html",
        {"view": view, "facts": values, "energies": info["energies"]},
        ["library-pose.js", "workbench-report.js"],
    )
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as bundle:
        hashes = []
        for extension, content in (("html", html), ("xlsx", xlsx.getvalue())):
            name = f"PocketDock-{req['accession']}-{job}.{extension}"
            hashes.append(f"{hashlib.sha256(content).hexdigest()}  {name}\n")
            bundle.writestr(name, content)
        bundle.writestr("SHA256SUMS.txt", "".join(hashes))
    return stream.getvalue()


def register(app, service, saved_view):
    router = APIRouter(prefix="/api/reports")

    def generate(kind, job):
        path = destination(kind, job)
        with guard:
            if path.exists() or path in writing:
                return
            writing.add(path)
        temp = path.with_suffix("." + uuid4().hex[:8] + ".tmp")
        marker = path.with_suffix(".error")
        try:
            REPORTS.mkdir(parents=True, exist_ok=True)
            if kind == "library":
                row = library_api.require(UUID(job))
                if row["status"] != "complete":
                    raise HTTPException(409, "계산이 완료된 후 저장하세요.")
                _, payload = library_report.export_results(row, "zip")
            else:
                payload = workbench_bundle(job, saved_view(UUID(job)))
            temp.write_bytes(payload)
            temp.replace(path)
            marker.unlink(missing_ok=True)
        except Exception:
            try:
                marker.touch()
            except OSError:
                pass
            raise
        finally:
            with guard:
                writing.discard(path)
            temp.unlink(missing_ok=True)

    def automatic(kind, job):
        try:
            generate(kind, job)
        except Exception:
            # Keep a completed calculation intact even on disk or rendering errors.
            log.exception("Report generation failed for %s/%s", kind, job)

    service.generate_report = automatic

    @router.post("/{kind}/{job}")
    def make(kind: Kind, job: UUID):
        try:
            generate(kind, job.hex)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                422, "보고서를 만들 수 없습니다. 저장된 결과와 여유 공간을 확인하세요."
            ) from exc
        return {"status": status(kind, job.hex)}

    @router.get("/{kind}/{job}")
    def download(kind: Kind, job: UUID):
        path = destination(kind, job.hex)
        if not path.is_file():
            raise HTTPException(404, "보고서를 먼저 만들어 주세요.")
        return FileResponse(path, filename=path.name, media_type="application/zip")

    app.include_router(router)
