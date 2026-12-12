import hashlib
import io
import json
import sqlite3
import tempfile
import time
import uuid
import zipfile
from collections import Counter
from contextvars import ContextVar
from functools import lru_cache
from itertools import islice
from pathlib import Path
from threading import RLock
from typing import Literal

import requests
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

import library_runs as runs
from library_catalog import (
    CATEGORIES,
    DIR,
    PROFILES,
    compound_index,
    panel,
    preview_item,
    products,
    snapshot,
    structure_svg,
)
from library_excel import archive_workbook
from library_report import export_results
from library_sources import SOURCE, confirm
from library_stereo import annotation
from quality import Excluded, catalog_check, inspect_site
from runtime_paths import acquire
from screening import QUALITY_BATCH, QUICK_TRIES, candidates, quality_order, quick_order


class Batch(BaseModel):
    request_id: uuid.UUID
    version: str = Field(pattern=r"^[a-f0-9]{16}$")
    category: Literal["drug", "natural", "skin", "chembl", "cosmetic", "dermal"]
    profile: Literal["loose", "standard", "strict"]
    size: int = Field(ge=1, le=5000)
    budget: int = Field(ge=1, le=5000)
    strategy: Literal["full", "hierarchy", "diverse"]
    accession: str = Field(pattern=r"^[A-Z0-9]{6,10}$")
    pocket: int | None = Field(default=None, gt=0)
    smart: bool = False
    exhaustiveness: int = Field(default=4, ge=1, le=32)
    padding: float = Field(default=4, ge=2, le=10)
    group: int | None = Field(default=None, ge=0)


@lru_cache(maxsize=128)
def legacy(version):
    return snapshot(version).get("procurement") != "individual-sku-v1"


def catalogue(version, category, profile):
    try:
        require_skus(version)
        return panel(version, category, profile)
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(404, "패널 릴리스를 찾을 수 없습니다.") from e


def require_skus(version):
    try:
        data = snapshot(version)
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(404, "패널 릴리스를 찾을 수 없습니다.") from e
    if data.get("procurement") != "individual-sku-v1":
        raise HTTPException(
            422, "이전 재고 기준의 릴리스입니다. 현재 개별 SKU 패널을 선택하세요."
        )
    return data


def require(job):
    try:
        data = runs.getjob(job.hex)
        require_skus(json.loads(data["request"])["version"])
        return data
    except KeyError as e:
        raise HTTPException(404, "라이브러리 실행을 찾을 수 없습니다.") from e


# Only this audited ZIP is accepted. No user-supplied filenames are extracted.
LIBRARY_ZIP_SHA256 = "f508bcc2d36f7d800f679e540039d1ac98643981b86189cc76094595e057b7b2"
LIBRARY_VERSION = "a716e4fa4a4a4913"


def install_library(payload):
    if hashlib.sha256(payload).hexdigest() != LIBRARY_ZIP_SHA256:
        raise HTTPException(422, "연구팀에서 받은 PocketDock-Library-20261211.zip을 선택하세요.")
    DIR.mkdir(parents=True, exist_ok=True)
    try:
        with (DIR / ".build.lock").open("a") as handle:
            acquire(handle, wait=False)
            if (DIR / "current").exists():
                raise HTTPException(409, "이미 목록이 있습니다. 새로고침하세요.")
            with tempfile.TemporaryDirectory(dir=DIR) as tmp, zipfile.ZipFile(io.BytesIO(payload)) as z:
                staged = []
                for name in (LIBRARY_VERSION + ".json", LIBRARY_VERSION + ".stereo.json", "current"):
                    dest = DIR / name
                    content = z.read("libraries/" + name)
                    if dest.exists():
                        if dest.read_bytes() != content:
                            raise HTTPException(409, "같은 버전의 파일 내용이 다릅니다. 기존 자료를 보존했습니다.")
                        continue
                    path = Path(tmp) / name
                    path.write_bytes(content)
                    staged.append((path, dest))
                for path, dest in staged:
                    path.replace(dest)
    except BlockingIOError:
        raise HTTPException(409, "목록 생성이 끝나면 다시 시도하세요.")
    except OSError:
        raise HTTPException(507, "목록을 저장하지 못했습니다. 디스크 공간과 쓰기 권한을 확인하세요.")
    return {"version": LIBRARY_VERSION}


def register(app, queue, slots, worker=runs.run):
    router = APIRouter(prefix="/api/library")
    lock = queue.lock if queue is not None else RLock()

    def dispatch(job, restore=False):
        if not slots.acquire(blocking=False):
            raise HTTPException(429, "작업 대기열이 가득 찼습니다.")
        try:
            task = queue.submit("library", job, worker, job, restore=restore)
            task.add_done_callback(lambda _: slots.release())
        except (RuntimeError, OSError, sqlite3.Error):
            slots.release()
            raise HTTPException(503, "작업 서버가 종료 중입니다.")

    # Track only active UI requests. Keep the recommendation cache keyed by accession.
    inspections = {}
    inspection_lock = RLock()
    inspection_id = ContextVar("inspection_id", default=None)

    @router.get("/recommended/{accession}/progress/{request_id}")
    async def inspection_progress(accession: str, request_id: uuid.UUID):
        with inspection_lock:
            return inspections.get((accession, request_id), {})

    @router.get("/recommended/{accession}")
    def recommend_site(accession: str, request_id: uuid.UUID | None = None):
        if request_id is None:
            return recommended(accession)
        key = (accession, request_id)
        with inspection_lock:
            if key in inspections:
                raise HTTPException(409, "이미 확인 중인 요청입니다.")
            inspections[key] = {}
        token = inspection_id.set(key)
        try:
            return recommended(accession)
        finally:
            inspection_id.reset(token)
            with inspection_lock:
                inspections.pop(key, None)

    @lru_cache(maxsize=128)
    def recommended(accession: str):
        eligible = []
        excluded = Counter()
        for row in candidates(accession):
            try:
                catalog_check(row)
            except Excluded as exc:
                excluded[str(exc)] += 1
                continue
            eligible.append(row)

        qualified = []
        inspected = 0
        unavailable = 0
        ordered = list(islice(quick_order(eligible), QUICK_TRIES))
        key = inspection_id.get()
        started = time.monotonic()
        for row in ordered:
            if len(qualified) >= QUALITY_BATCH:
                break
            if key is not None:
                with inspection_lock:
                    inspections[key] = {
                        "checked": inspected, "total": len(ordered),
                        "passed": len(qualified), "goal": QUALITY_BATCH,
                        "sid": row["sid"], "seconds": time.monotonic() - started,
                    }
            inspected += 1
            try:
                site = inspect_site(row, accession)
            except Excluded as exc:
                excluded[str(exc)] += 1
                continue
            except (ValueError, RuntimeError, OSError, requests.RequestException):
                unavailable += 1
                continue
            qualified.append((row, site))
        if not qualified:
            if unavailable:
                raise HTTPException(503, "일부 구조를 읽지 못했고 선택 가능한 포켓이 없습니다. 다시 시도해 주세요.")
            raise HTTPException(422, "검토한 후보 중 품질 기준을 통과한 공통 포켓이 없습니다.")

        row, site = min(qualified, key=quality_order)
        metrics = site[0]
        return {
            "kind": row["kind"], "sid": row["sid"], "pocket": row["id"],
            "method": row["method"], "label": row["label"], "score": row["score"],
            "excluded": dict(excluded), "limit": QUICK_TRIES, "quality_limit": QUALITY_BATCH,
            "inspected": inspected, "qualified": len(qualified), "unavailable": unavailable,
            "resolution": metrics["resolution"], "rfree": metrics["rfree"],
            "mean_plddt": metrics.get("mean_plddt"),
            "reference_contacts": metrics.get("reference_contacts"),
            "target_residues": metrics["target_residues"], "residues": metrics["residues"],
        }

    @router.post("/install")
    async def import_library(request: Request):
        from starlette.concurrency import run_in_threadpool

        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > 2_000_000:
                raise HTTPException(413, "설치 파일 대신 화합물 목록 ZIP을 선택하세요.")
            content.extend(chunk)
        result = await run_in_threadpool(install_library, content)
        # The first-launch collector has its own process, separate from docking.
        worker = getattr(app.state, "library_worker", None)
        if worker is not None and worker.poll() is None:
            try:
                worker.terminate()
            except ProcessLookupError:
                pass
        return result

    @router.get("/build-status")
    def build_status():
        version = (
            (DIR / "current").read_text().strip()
            if (DIR / "current").is_file()
            else None
        )
        for path, stage in [
            (SOURCE / ".collect.lock", "supplier"),
            (DIR / ".build.lock", "index"),
        ]:
            if not path.exists():
                continue
            with path.open("r") as handle:
                try:
                    acquire(handle, shared=True, wait=False)
                except BlockingIOError:
                    proofs = SOURCE / "selleck_verified.part"
                    count = None
                    if stage == "supplier":
                        try:
                            with proofs.open("rb") as stream:
                                count = sum(
                                    1 for line in stream if line.endswith(b"\n")
                                )
                        except FileNotFoundError:
                            pass
                    return {"stage": stage, "confirmed_skus": count, "version": version}
        if not version:
            worker = getattr(app.state, "library_worker", None)
            stage = "preparing" if worker is not None and worker.poll() is None else "unavailable"
            failure = DIR.parent / "library-error.txt"
            detail = None
            if stage == "unavailable" and worker is not None and failure.is_file():
                detail = failure.read_text(encoding="utf-8", errors="replace")[:100]
            return {"stage": stage, "version": None, "detail": detail}
        return {"stage": "ready", "version": version}

    @router.get("/catalog")
    def catalog():
        if not (DIR / "current").exists():
            raise HTTPException(503, "라이브러리 데이터 구축이 필요합니다.")
        v = (DIR / "current").read_text().strip()
        data = require_skus(v)
        return {
            "version": v,
            "categories": CATEGORIES,
            "profiles": PROFILES,
            "compounds": len(data["rows"]),
            "quarantined": len(data.get("quarantine", {})),
            "filter_version": data.get("filter_version", 1),
            "source_sha256": data.get("sha256", {}),
            "sources": [
                "COCONUT 2026-12 / ChEMBL 36 / EU 2025/1175",
                "Selleck Korea",
                "openFDA 피부 국소 라벨",
                "TDC Ames / Skin Reaction",
            ]
            + (["MoleculeNet ClinTox"] if "clintox" in data.get("sources", {}) else []),
        }

    @router.get("/panel")
    def preview(
        version: str,
        category: str,
        profile: str,
        size: int = Query(500, ge=1, le=5000),
        offset: int = Query(0, ge=0),
        q: str = "",
        excluded: bool = False,
    ):
        pool, removed, stats = catalogue(version, category, profile)
        rows = [dict(r, reasons=why) for r, why in removed] if excluded else pool[:size]
        if q:
            key = q.lower()
            rows = [
                r
                for r in rows
                if key in r["name"].lower()
                or any(key in a["sku"].lower() or key in (a.get("name") or "").lower() for a in r["offers"])
                or key in r["id"].lower()
            ]
        panelrows = pool[:size]
        return dict(
            **stats,
            panel=len(panelrows),
            panel_scaffolds=len({r["scaffold"] for r in panelrows}),
            panel_pharm_groups=len({r.get("pharm_group") for r in panelrows} - {None}),
            panel_without_pharm=sum(r.get("pharm_group") is None for r in panelrows),
            has_pharm_groups=require_skus(version).get("filter_version", 1) >= 3,
            matches=len(rows),
            items=[dict(preview_item(r, q.lower() if q else ""), stereo=annotation(version, r)) for r in rows[offset : offset + 25]],
            groups=sorted({r["group"] for r in panelrows}),
        )

    @router.get("/depict/{version}/{cid}")
    def depict(version: str, cid: str):
        require_skus(version)
        r = compound_index(version).get(cid)
        if not r:
            raise HTTPException(404, "화합물이 없습니다.")
        return Response(
            structure_svg(r["smiles"]),
            media_type="image/svg+xml",
            headers={"Cache-Control": "max-age=86400"},
        )

    @router.post("/stock/{version}/{cid}/{sku}")
    def stock(version: str, cid: str, sku: str):
        require_skus(version)
        row = compound_index(version).get(cid)
        offers = products(row, runs.quarantine()) if row else []
        offer = next((o for o in offers if o["sku"] == sku), None)
        if not offer:
            raise HTTPException(404, "해당 구조에 연결된 제품이 없습니다.")
        if offer["review"]:
            raise HTTPException(409, "공급 구조를 먼저 확인하세요.")
        proof = confirm(offer)
        return {
            "confirmed": bool(proof),
            "checked": proof["checked"] if proof else None,
            "evidence": proof["evidence"] if proof else None,
        }

    @router.post("/estimate")
    def estimate(req: Batch):
        p = req.model_dump(exclude={"request_id"})
        catalogue(p["version"], p["category"], p["profile"])
        p["cpu"] = queue.preferences.threads()
        rs = runs.members(p)
        n = len(rs) if p["strategy"] == "full" else min(len(rs), p["budget"])
        with runs.database() as db:
            samples = sorted(runs.comparable_times(db, p))
        return {
            "total": len(rs),
            "attempts": n,
            "range_minutes": [
                round(n * samples[len(samples) // 4] / 60, 1),
                round(n * samples[3 * len(samples) // 4] / 60, 1),
            ]
            if len(samples) >= 3
            else None,
            "samples": len(samples),
            "groups": len({r["group"] for r in rs}),
            "validated": runs.validated(p),
        }

    @router.post("/runs", status_code=202)
    def create(req: Batch):
        p = req.model_dump(exclude={"request_id", "smart"})
        if req.smart:
            p["smart"] = True
        job = req.request_id.hex
        with lock:
            with runs.database() as db:
                existing = db.execute(
                    "SELECT request FROM runs WHERE id=?", (job,)
                ).fetchone()
            if existing:
                previous = json.loads(existing[0])
                previous.pop("recommendation", None)
                previous.pop("engine", None)
                previous.pop("cpu", None)
                if previous != p:
                    raise HTTPException(409, "요청 번호가 다른 작업에 사용되었습니다.")
                return {"id": job}
        p["cpu"] = queue.preferences.threads()
        catalogue(p["version"], p["category"], p["profile"])
        eligible = runs.members(p)
        conflicts = runs.quarantine()
        if any(o["sku"] in conflicts for r in eligible for o in r["offers"]):
            raise HTTPException(422, "공급 구조 충돌이 있는 이전 패널입니다. 새 릴리스를 선택하세요.")
        if not eligible:
            raise HTTPException(422, "필터를 통과한 구매 가능 화합물이 없습니다.")
        if (
            len(eligible) > 500
            and p["strategy"] == "hierarchy"
            and not runs.validated(p)
        ):
            raise HTTPException(
                422, "이 조건의 중규모 계층 탐색은 3개 표적 검증이 필요합니다."
            )
        p["engine"] = runs.engine_signature(p["cpu"])
        if req.smart:
            choice = recommended(req.accession)
            if choice["pocket"] != req.pocket:
                raise HTTPException(409, "추천 포켓이 변경되었습니다. 다시 선정해 주세요.")
            p["recommendation"] = choice
        if p["pocket"] is not None:
            runs.fixed_site(p)
        elif not candidates(p["accession"]):
            raise HTTPException(422, "이 표적의 구조·포켓 후보가 없습니다.")
        with lock:
            with runs.database() as db:
                if db.execute("SELECT 1 FROM runs WHERE id=?", (job,)).fetchone():
                    return create(req)
                now = time.time()
                db.execute(
                    "INSERT INTO runs(id,request,status,step,created,updated) VALUES(?,?,?,?,?,?)",
                    (job, json.dumps(p, sort_keys=True), "queued", "대기", now, now),
                )
            try:
                dispatch(job)
            except HTTPException:
                with runs.database() as db:
                    db.execute("DELETE FROM runs WHERE id=?", (job,))
                raise
        return {"id": job}

    def schedule_eta(row):
        eta = row.get("eta")
        if eta and eta.get("finish_at") and queue.preferences.mode == "night":
            now = time.time()
            eta["finish_at"] = queue.preferences.finish_time(now, max(0, eta["finish_at"] - now))

    @router.get("/runs")
    def history(archive: bool = False):
        with runs.database() as db:
            db.execute("BEGIN")
            result = []
            for record in db.execute(
                """SELECT id,status,step,stop,created,request,
                          (SELECT count(*) FROM outcomes WHERE job=runs.id) processed
                   FROM runs ORDER BY created DESC"""
            ):
                row = dict(record)
                p = json.loads(row.pop("request"))
                if legacy(p["version"]) != archive:
                    continue
                row.update(
                    acc=p["accession"],
                    version=p["version"],
                    size=p["size"],
                    stop=bool(row["stop"]),
                )
                if row["status"] in ("queued", "running"):
                    row.update(runs.panel_progress(db, row, p))
                    schedule_eta(row)
                result.append(row)
            return result

    @router.get("/runs/{job}/archive")
    def archived(job: uuid.UUID):
        try:
            req = json.loads(runs.getjob(job.hex)["request"])
        except KeyError as exc:
            raise HTTPException(404, "실행 기록이 없습니다.") from exc
        if snapshot(req["version"]).get("procurement") == "individual-sku-v1":
            raise HTTPException(404, "보관 기록이 아닙니다.")
        index = compound_index(req["version"])
        return [dict(name=index[r["cid"]]["name"], **{k: r[k] for k in
                     ("cid", "status", "energy", "stage", "detail")})
                for r in runs.done_rows(job.hex)]

    @router.get("/runs/{job}/archive.xlsx")
    def download_archive(job: uuid.UUID):
        rows = archived(job)
        req = json.loads(runs.getjob(job.hex)["request"])
        return Response(
            archive_workbook(job.hex, req, rows),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="archive-{job.hex}.xlsx"'},
        )

    @router.get("/runs/{job}")
    def load(job: uuid.UUID):
        require(job)
        ticket = queue.ticket("library", job.hex)
        result = runs.summary(job.hex)
        schedule_eta(result)
        if result["status"] == "queued":
            result["ticket"] = ticket
        return result

    @router.post("/runs/{job}/pause")
    def pause(job: uuid.UUID, ticket: uuid.UUID | None = None):
        with lock:
            require(job)
            if ticket is not None:
                if not queue.cancel_waiting("library", job.hex, ticket.hex):
                    raise HTTPException(409, "작업 상태가 바뀌어 대기 취소를 적용하지 않았습니다.")
                runs.transition(job.hex, "cancelled", "대기 취소됨 · 다시 등록 가능")
                return {"ok": True}
            if queue.cancel_waiting("library", job.hex):
                runs.transition(job.hex, "paused", "대기열에서 제외 · 재개 가능")
                return {"ok": True}
            with runs.database() as db:
                db.execute(
                    "UPDATE runs SET stop=1 WHERE id=? AND status IN ('running','queued')",
                    (job.hex,),
                )
        return {"ok": True}

    @router.post("/runs/{job}/resume")
    def resume(job: uuid.UUID):
        with lock:
            prev = require(job)
            if prev["status"] in ("running", "queued"):
                return {"id": job.hex}
            if prev["status"] not in ("paused", "failed", "cancelled"):
                raise HTTPException(409, "재개할 작업이 없습니다.")
            if json.loads(prev["request"]).get("cpu", 2) > queue.preferences.threads():
                raise HTTPException(409, "기존 계산의 CPU 수가 설정 한도보다 큽니다. 한도를 높이거나 새로 실행하세요.")
            with runs.database() as db:
                db.execute(
                    "UPDATE runs SET status='queued',stop=0,step='재개 대기' WHERE id=?",
                    (job.hex,),
                )
            try:
                dispatch(job.hex)
            except HTTPException:
                runs.transition(job.hex, "paused", "대기열이 비면 재개하세요.")
                raise
        return {"id": job.hex}

    @router.get("/runs/{job}/results")
    def results(
        job: uuid.UUID, offset: int = Query(0, ge=0), scaffolds: bool = False,
        tier: Literal["matched", "review", "quarantined"] | None = None,
        pocket: int | None = Query(default=None, gt=0),
    ):
        require(job)
        rs = runs.result_rows(job.hex)
        sites = {r["result_pocket"]: r["result_structure"] for r in rs if r["result_pocket"]}
        if pocket is not None:
            rs = [r for r in rs if r["result_pocket"] == pocket]
        if tier:
            rs = [r for r in rs if r["tier"] == tier and (tier == "quarantined" or r["tier_rank"] is not None)]
        if scaffolds:
            seen = set()
            leaders = []
            for r in rs:
                key = (r["result_pocket"], r["scaffold"])
                if r["tier_rank"] is not None and key not in seen:
                    leaders.append(r)
                    seen.add(key)
            rs = leaders
        if len(sites) > 1 and pocket is None:
            rs = sorted(rs, key=lambda r: (r["name"].casefold(), r["cid"]))
        return {"count": len(rs), "items": rs[offset : offset + 40], "sites": sites}

    @router.get("/runs/{job}/results.csv")
    def export(job: uuid.UUID):
        require(job)
        return Response(
            runs.csv_result(job.hex),
            media_type="text/csv",
            headers={
                "Content-Disposition": 'attachment; filename="pocketdock-library.csv"'
            },
        )

    @router.get("/runs/{job}/results.{extension}")
    def download_results(job: uuid.UUID, extension: Literal["xlsx", "html", "zip"]):
        filename, content = export_results(require(job), extension)
        types = {
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "html": "text/html",
            "zip": "application/zip",
        }
        return Response(content, media_type=types[extension], headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        })

    @router.get("/runs/{job}/view/{cid}")
    def view(job: uuid.UUID, cid: str, pocket: int | None = Query(default=None, gt=0)):
        require(job)
        with runs.database() as db:
            r = db.execute(
                "SELECT pose,metrics FROM outcomes WHERE job=? AND cid=? AND status='accepted'",
                (job.hex, cid),
            ).fetchone()
        if not r:
            raise HTTPException(404, "저장된 도킹 포즈가 없습니다.")
        directory = runs.RUNS / job.hex
        try:
            metrics = json.loads(r["metrics"] or "{}")
            site = metrics.get("representative")
            pose = r["pose"]
            if pocket is not None and (not site or pocket != site["pocket"]):
                if not site or not any(c["id"] == pocket for c in site.get("candidates", [])):
                    raise HTTPException(404, "이 화합물에서 저장한 후보 포켓이 아닙니다.")
                site = json.loads((directory / (cid + ".views.json")).read_text())[str(pocket)]
                pose = site["pose"]
                metrics = {}
            protein = runs.saved_protein(directory, site)
            selection = site["selection"] if site else json.loads(
                (directory / "site.json").read_text()
            )["geometry"]["selection"]
            sdf = runs.checked_pose(metrics, site, pose, cid, pocket if pocket is not None else (site or {}).get("pocket"))
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
            raise HTTPException(409, "저장된 수용체 또는 포즈를 검증할 수 없습니다.") from exc
        return {"protein": protein, "selection": selection, "pose": pose, "pose_sdf": sdf}

    app.include_router(router)
    return dispatch, create, recommended
