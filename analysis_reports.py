"""Local Excel + self-contained Mol* bundles, generated only from saved results."""

import hashlib
import json
import pocket_policy
import logging
import threading
from io import BytesIO
from typing import Literal
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

import library_api
import library_report
import projects
from docking import JOBS
from library_excel import append_row, review_rows, review_sheet
from runtime_paths import DATA, VERSION

REPORTS = DATA / "exports" / "reports"
Kind = Literal["library", "workbench"]
guard = threading.Lock()
writing = set()
log = logging.getLogger(__name__)


def destination(kind, job, *, original=False):
    # Keep old downloads available when a user requests an annotated copy.
    variant = "" if original else "review1-"
    return REPORTS / f"PocketDock-{kind}-{variant}{UUID(job).hex}.zip"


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
    mode = req.get("mode", "auto" if info.get("comparison") else "manual")
    vina = info.get("vina")
    if not isinstance(vina, dict):
        vina = {}

    def parameter(key):
        return vina[key] if vina.get(key) is not None else "미기록"

    values = [
        ("표적 단백질", req["accession"]),
        ("화합물", projects.ligand_label(req)),
        ("포켓 검사", pocket_policy.caption(req)),
        ("검사 기준 ID", req.get("quality_policy", "미기록")),
        ("기준 버전", req.get("quality_version", "미기록")),
        ("사전 통과", (info.get("comparison") or {}).get("catalog_passed", "미기록")),
        ("탐색 방식", {"manual": "포켓 지정", "auto": "자동 비교", "all": "전체 비교"}.get(mode, "미기록")),
        ("대표 포즈 선정", "지정한 포켓의 첫 포즈입니다. 자동 비교의 접촉·충돌 기준은 적용하지 않았습니다."
         if mode == "manual" else "계산한 후보 중 품질 기준을 통과한 포즈에서 Vina 점수가 가장 낮은 포즈입니다."),
        ("실행 상태", "비교 중단 · 중단 전까지의 대표 포즈" if stopped else "완료"),
        ("단백질 구조", site["sid"].upper()),
        ("포켓 ID", site["id"]),
        ("포켓", f"{site['method']} · {site['label']}"),
        ("대표 Vina 점수 (kcal/mol)", info["energies"][0]),
        ("탐색 강도", parameter("exhaustiveness")),
        ("CPU 수", parameter("cpu")),
        ("난수 시드", parameter("seed")),
        ("계산 엔진", info.get("engine")),
        ("실행 ID", job),
        ("보고서 버전", VERSION),
        ("포즈 SHA-256", info.get("pose_sha256")),
        ("단백질 SHA-256", info.get("structure_sha256")),
    ]
    if (info.get("quality") or {}).get("removed_overlap"):
        values.append(("대표 포즈와 위치가 겹치는 제거 성분", info["quality"]["removed_overlap"]))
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
    review = review_sheet(book)
    review_rows(review, projects.ligand_label(req), job, site["sid"], site["id"], view.get("receptor_context"))
    review.auto_filter.ref = review.dimensions
    for ws in (sheet, scores, review):
        ws.column_dimensions["A"].width = 32
        if ws is not review:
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


def render(kind, job, saved_view):
    """Only the parent can publish the temporary bundle."""
    if kind == "library":
        row = library_api.require(UUID(job))
        if row["status"] != "complete":
            raise HTTPException(409, "계산이 완료된 후 저장하세요.")
        _, payload = library_report.export_results(row, "zip")
    else:
        payload = workbench_bundle(job, saved_view(UUID(job)))
    destination(kind, job).with_suffix(".tmp").write_bytes(payload)


def reserve(path):
    with guard:
        if path in writing:
            return False
        writing.add(path)
        return True


def register(app, service, saved_view):
    router = APIRouter(prefix="/api/reports")

    def generate(kind, job, path, background=False):
        temp = path.with_suffix(".tmp")
        marker = path.with_suffix(".error")
        try:
            if path.is_file():
                return
            REPORTS.mkdir(parents=True, exist_ok=True)
            temp.unlink(missing_ok=True)
            if background:
                service.report_tree.run(
                    "report-" + kind, job, path.with_suffix(".log"), timeout=900
                )
                if service.report_tree.stopped:
                    return
            else:
                render(kind, job, saved_view)
            temp.replace(path)
            marker.unlink(missing_ok=True)
        except Exception:
            try:
                marker.touch()
            except OSError:
                pass
            if not background:
                raise
            log.exception("Report generation failed for %s/%s", kind, job)
        finally:
            temp.unlink(missing_ok=True)

    def automatic(kind, job):
        path = destination(kind, job)
        queue = service.queue

        def release():
            with queue.lock:
                queue.registrations.discard(path)
                with guard:
                    writing.discard(path)

        def process():
            try:
                generate(kind, job, path, True)
            finally:
                release()

        with queue.lock:
            if not reserve(path):
                return
            # Hold automatic shutdown, not an evaluation slot. Also free cancelled
            # reservations when shutdown drops work that has not started yet.
            queue.registrations.add(path)
            try:
                future = service.report_pool.submit(process)
            except Exception:
                release()
                raise
            future.add_done_callback(lambda done: release() if done.cancelled() else None)
            return future

    service.generate_report = automatic

    @router.post("/{kind}/{job}")
    def make(kind: Kind, job: UUID):
        try:
            path = destination(kind, job.hex)
            if reserve(path):
                try:
                    generate(kind, job.hex, path)
                finally:
                    with guard:
                        writing.discard(path)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                422, "보고서를 만들 수 없습니다. 저장된 결과와 여유 공간을 확인하세요."
            ) from exc
        return {"status": status(kind, job.hex)}

    @router.get("/{kind}/{job}")
    def download(kind: Kind, job: UUID, original: bool = False):
        path = destination(kind, job.hex, original=original)
        if not path.is_file() and not original:
            path = destination(kind, job.hex, original=True)
        if not path.is_file():
            raise HTTPException(404, "보고서를 먼저 만들어 주세요.")
        return FileResponse(path, filename=path.name, media_type="application/zip")

    app.include_router(router)
