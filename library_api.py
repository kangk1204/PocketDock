import hashlib
import io
import json
import shutil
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

import library_curation as curation
import library_sources
import library_runs as runs
import panel_parallel as parallel
import pocket_policy
import preflight
from library_catalog import (
    CATEGORIES,
    DIR,
    PROFILES,
    compound_index,
    member_list,
    panel,
    preview_item,
    products,
    snapshot,
    structure_svg,
)
from library_excel import archive_workbook, member_workbook
from library_report import export_results
from library_sources import SOURCE, confirm
from library_stereo import annotation, records as stereo_records
from quality import Excluded, catalog_check, inspect_site
from runtime_paths import (
    acquire, LIBRARY_VERSION, LIBRARY_ZIP_LIMIT, LIBRARY_ZIP_NAME,
    LIBRARY_ZIP_SHA256, V3_VERSION,
)
from screening import QUALITY_BATCH, QUICK_TRIES, candidates, quality_order, quick_order


class Batch(BaseModel):
    request_id: uuid.UUID
    quality_policy: Literal["standard"] = "standard"
    quality_version: Literal[pocket_policy.VERSION] = pocket_policy.VERSION
    version: str = Field(pattern=r"^[a-f0-9]{16}$")
    category: Literal["drug", "human", "natural", "skin", "chembl", "cosmetic", "dermal"]
    route: Literal["systemic", "dermal"] | None = None
    profile: Literal["loose", "standard", "strict"]
    size: int = Field(ge=1, le=100000)
    budget: int = Field(ge=1, le=100000)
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


def catalogue(version, category, profile, route=None):
    try:
        require_skus(version)
        return panel(version, category, profile, route)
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
    except KeyError as e:
        raise HTTPException(404, "라이브러리 실행을 찾을 수 없습니다.") from e
    try:
        req = json.loads(data["request"])
        version = req["version"]
        if not isinstance(version, str):
            raise ValueError("Invalid panel version")
    except (ValueError, KeyError, TypeError) as e:
        raise HTTPException(422, "저장된 패널 입력을 읽을 수 없습니다.") from e
    require_skus(version)
    return data


# The two releases share an identical stereo file.
STEREO_DIGESTS = dict.fromkeys(
    (V3_VERSION, LIBRARY_VERSION),
    "8c6c8f208eb24b50223283d4e91957a28e06af278a09918b56378ed381358dc4",
)


def current_version():
    """Recheck on file replacement, including recovery without restarting the app."""
    try:
        pointer = DIR / "current"
        if pointer.is_symlink() or pointer.stat().st_size > 128:
            return None
        version = pointer.read_text().strip()
        if len(version) != 16 or any(c not in "0123456789abcdef" for c in version):
            return None
        signature = []
        for suffix in (".json", ".stereo.json"):
            path = DIR / (version + suffix)
            stat = path.stat()
            if not path.is_file() or path.is_symlink():
                return None
            signature.append((stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
        return _checked_version(DIR, version, tuple(signature))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


@lru_cache(maxsize=4)
def _checked_version(folder, version, signature):
    raw = (folder / (version + ".json")).read_bytes()
    if hashlib.sha256(raw).hexdigest()[:16] != version:
        return None
    stereo = (folder / (version + ".stereo.json")).read_bytes()
    expected = STEREO_DIGESTS.get(version)
    if expected and hashlib.sha256(stereo).hexdigest() != expected:
        return None
    data = json.loads(raw)
    records = json.loads(stereo)
    rows = data["rows"]
    if not rows or data.get("procurement") != "individual-sku-v1":
        return None
    if not isinstance(records, dict) or len(records) != len(rows):
        return None
    for row in rows:
        entry = records.get(row["id"])
        if not isinstance(entry, dict) or not isinstance(entry.get("status"), str):
            return None
    return version


def _publish_library(staged):
    # Leave other releases and research data untouched. Back up corrupted files
    # before publishing either payload, and switch the pointer last.
    backup = DIR / ("recovery-" + uuid.uuid4().hex)
    changes = []
    for src, dest in staged:
        old = None
        if dest.is_symlink() or (dest.exists() and not dest.is_file()):
            raise HTTPException(409, "목록 파일 경로를 확인하세요.")
        if dest.exists():
            if dest.read_bytes() == src.read_bytes():
                continue
            backup.mkdir(exist_ok=True)
            old = backup / dest.name
            shutil.copyfile(dest, old)
        changes.append((src, dest, old))
    published = []
    try:
        for src, dest, old in changes:
            src.replace(dest)
            published.append((dest, old))
        if current_version() != LIBRARY_VERSION:
            raise HTTPException(422, "화합물 목록과 입체구조 자료를 확인하세요.")
    except Exception:
        for dest, old in reversed(published):
            if old:
                old.replace(dest)
            else:
                dest.unlink(missing_ok=True)
        raise
    finally:
        for cached in (snapshot, panel, compound_index, stereo_records, legacy):
            cached.cache_clear()


def install_library(payload):
    if hashlib.sha256(payload).hexdigest() != LIBRARY_ZIP_SHA256:
        raise HTTPException(422, f"연구팀에서 받은 {LIBRARY_ZIP_NAME}을 선택하세요.")
    DIR.mkdir(parents=True, exist_ok=True)
    try:
        with (DIR / ".build.lock").open("a") as handle:
            acquire(handle, wait=False)
            if current_version() not in (None, V3_VERSION):
                raise HTTPException(409, "이미 목록이 있습니다. 새로고침하세요.")
            with tempfile.TemporaryDirectory(dir=DIR) as tmp, zipfile.ZipFile(io.BytesIO(payload)) as z:
                staged = []
                for name in (LIBRARY_VERSION + ".json", LIBRARY_VERSION + ".stereo.json", "current"):
                    path = Path(tmp) / name
                    path.write_bytes(z.read("libraries/" + name))
                    staged.append((path, DIR / name))
                _publish_library(staged)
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

        if not eligible:
            preflight.require_pass(preflight.coverage(accession))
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
            if len(content) + len(chunk) > LIBRARY_ZIP_LIMIT:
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
        version = current_version()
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
            if (DIR / "current").exists():
                detail = "화합물 목록 또는 입체구조 파일이 손상되었거나 없습니다."
            elif stage == "unavailable" and worker is not None and failure.is_file():
                detail = failure.read_text(encoding="utf-8", errors="replace")[:100]
            return {"stage": stage, "version": None, "detail": detail}
        return {"stage": "ready", "version": version}

    @router.get("/catalog")
    def catalog():
        v = current_version()
        if not v:
            raise HTTPException(503, "라이브러리에서 연구팀 화합물 목록 ZIP을 열어 주세요.")
        data = require_skus(v)
        v4 = data.get("filter_version", 1) >= 4
        return {
            "version": v,
            "team_upgrade": v == V3_VERSION,
            "categories": {k: title for k, title in CATEGORIES.items() if v4 or k != "human"},
            "routes": curation.ROUTES if v4 else {},
            "grades": curation.GRADES if v4 else {},
            "models": data.get("models"),
            "validation": data.get("validation", {}),
            "references": data.get("sources", {}),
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
            + (["MoleculeNet ClinTox"] if "clintox" in data.get("sources", {}) else [])
            + (["TDC hERG Karim / DILI / Carcinogens / CYP Veith", "FDA DILIrank 2.0 (이름 대조)",
                "NICEATM HPPT", "ToxCast ATG XTT", "Duy & Srisongkram 2025 (피부 자극성)"] if v4 else []),
        }

    @router.get("/panel")
    def preview(
        version: str,
        category: str,
        profile: str,
        size: int = Query(500, ge=1, le=100000),
        offset: int = Query(0, ge=0),
        q: str = "",
        excluded: bool = False,
        sort: Literal["default", "name", "supplier", "checked", "sa", "logS", "qed", "decision"] = "default",
        direction: Literal["asc", "desc"] = "asc",
        limit: int = Query(25, ge=1, le=100),
        export: Literal["xlsx"] | None = None,
        route: Literal["systemic", "dermal"] | None = None,
        grade: Literal["A", "B", "C", "U", "D", "E"] | None = None,
        held: bool = False,
    ):
        pool, removed, stats = catalogue(version, category, profile, route)
        panelrows = pool[:size]
        key = q.strip().casefold()
        rows = member_list(panelrows, removed, excluded, key, sort, direction)
        if grade:
            rows = [r for r in rows if r.get("assessment", {}).get("grade") == grade]
        if held:
            if not excluded:
                raise HTTPException(422, "보류 목록에는 제외 범위를 선택하세요.")
            rows = [r for r in rows if r.get("assessment") and not r["assessment"]["exclude"]]
        conflicts = runs.quarantine()
        if export:
            content = member_workbook(
                (preview_item(r, key, conflicts) for r in rows), version=version, category=category,
                profile=profile, panel_size=len(panelrows), excluded=excluded,
                query=q.strip(), sort=sort, direction=direction, route=stats.get("route"), grade=grade, held=held,
            )
            scope = "excluded" if excluded else "included"
            name = f"PocketDock-{category}-{profile}-{scope}-{len(rows)}.xlsx"
            return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            headers={"Content-Disposition": f'attachment; filename="{name}"'})
        return dict(
            **stats,
            panel=len(panelrows),
            panel_grades=Counter(r["assessment"]["grade"] for r in panelrows if "assessment" in r),
            stale_count=sum(not any(library_sources.fresh(o) for o in r["offers"]) for r in panelrows),
            held_count=sum("assessment" in r and not r["assessment"]["exclude"] for r, _ in removed),
            panel_scaffolds=len({r["scaffold"] for r in panelrows}),
            panel_pharm_groups=len({r.get("pharm_group") for r in panelrows} - {None}),
            panel_without_pharm=sum(r.get("pharm_group") is None for r in panelrows),
            has_pharm_groups=require_skus(version).get("filter_version", 1) >= 3,
            matches=len(rows),
            items=[dict(preview_item(r, key, conflicts), stereo=annotation(version, r)) for r in rows[offset : offset + limit]],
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
    def stock(version: str, cid: str, sku: str, vendor: str | None = None):
        require_skus(version)
        row = compound_index(version).get(cid)
        offers = products(row, runs.quarantine()) if row else []
        matches = [o for o in offers if o["sku"] == sku and (vendor is None or vendor == o["vendor"])]
        if len(matches) > 1:
            raise HTTPException(409, "제품번호와 공급사를 함께 지정하세요.")
        offer = matches[0] if matches else None
        if not offer:
            raise HTTPException(404, "해당 구조에 연결된 제품이 없습니다.")
        if offer["review"]:
            raise HTTPException(409, "공급 구조를 먼저 확인하세요.")
        proof = confirm(offer)
        return {
            "confirmed": bool(proof),
            "checked": proof["checked"] if proof else None,
            "evidence": proof["evidence"] if proof else None,
            "purity": proof.get("purity") if proof else None,
        }

    def new_members(p):
        catalogue(p["version"], p["category"], p["profile"], p.get("route"))
        eligible = runs.members(p)
        conflicts = runs.quarantine()
        if any(library_sources.quarantined(o, conflicts) for r in eligible for o in r["offers"]):
            raise HTTPException(422, "공급 구조 충돌이 있는 이전 패널입니다. 새 릴리스를 선택하세요.")
        if any("assessment" in r and not any(library_sources.fresh(o) for o in r["offers"]) for r in eligible):
            raise HTTPException(409, "재고 확인 후 30일이 지났습니다. 재고 자료를 갱신하고 라이브러리를 다시 생성하세요.")
        return eligible

    @router.post("/estimate")
    def estimate(req: Batch):
        p = req.model_dump(exclude={"request_id"})
        rs = new_members(p)
        if p["pocket"] is None:
            preflight.require_pass(preflight.coverage(p["accession"]))
        else:
            catalog_check(runs.site_row(p["accession"], p["pocket"]))
        n = len(rs) if p["strategy"] == "full" else min(len(rs), p["budget"])
        parallel.assign(p, queue.preferences, n)
        with runs.database() as db:
            samples = sorted(runs.comparable_times(db, p))
        return {
            "total": len(rs),
            "attempts": n,
            "execution": p["execution"],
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
        if req.route is None:
            p.pop("route", None)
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
                previous.pop("execution", None)
                pocket_policy.normalize_previous(previous)
                if previous != p:
                    raise HTTPException(409, "요청 번호가 다른 작업에 사용되었습니다.")
                return {"id": job}
        eligible = new_members(p)
        count = len(eligible) if p["strategy"] == "full" else min(len(eligible), p["budget"])
        parallel.assign(p, queue.preferences, count)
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
        else:
            preflight.require_pass(preflight.coverage(p["accession"]))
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
                try:
                    if not runs.valid_job(row["id"]):
                        continue
                    runs.timestamp(row["created"])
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
                except (OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError):
                    # Other runs remain available even if a saved release is missing.
                    continue
                result.append(row)
            return result

    @router.get("/runs/{job}/archive")
    def archived(job: uuid.UUID, context: bool = False):
        try:
            run = runs.getjob(job.hex)
            req = json.loads(run["request"])
        except KeyError as exc:
            raise HTTPException(404, "실행 기록이 없습니다.") from exc
        if snapshot(req["version"]).get("procurement") == "individual-sku-v1":
            raise HTTPException(404, "보관 기록이 아닙니다.")
        index = compound_index(req["version"])
        items = [dict(name=index[r["cid"]]["name"], **{k: r[k] for k in
                      ("cid", "status", "energy", "stage", "detail")})
                 for r in runs.done_rows(job.hex)]
        if context:
            return dict(acc=req.get("accession"), version=req["version"], created=run["created"],
                        status=run["status"], items=items)
        return items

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
        with lock:
            if ticket != queue.ticket("library", job.hex):
                raise HTTPException(409, "실행 상태가 바뀌었습니다. 다시 확인하세요.")
            queue.describe_dispatch("library", job.hex, result)
            if queue.active == ("library", job.hex) and result["status"] == "running":
                result["active_ticket"] = ticket
        return result

    @router.post("/runs/{job}/pause")
    def pause(job: uuid.UUID, ticket: uuid.UUID | None = None, active_ticket: uuid.UUID | None = None):
        with lock:
            require(job)
            if active_ticket is not None and (
                ticket is not None or queue.active != ("library", job.hex)
                or queue.ticket("library", job.hex) != active_ticket.hex
            ):
                raise HTTPException(409, "이전 실행에 대한 중단 요청입니다. 현재 작업은 그대로 유지됩니다.")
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
            req = json.loads(prev["request"])
            with runs.database() as db:
                failed = db.execute(
                    "SELECT count(*) FROM outcomes WHERE job=? AND status='failed'", (job.hex,)
                ).fetchone()[0]
            if failed and req["strategy"] == "hierarchy" and runs.needs_restart(
                req, failed, min(len(runs.members(req)), req["budget"])
            ):
                raise HTTPException(409, "계층 탐색이 모두 실패했습니다. 새 실행을 시작하세요.")
            retry = prev["status"] == "complete" and failed and req["strategy"] != "hierarchy"
            if not retry and prev["status"] not in ("paused", "failed", "cancelled"):
                raise HTTPException(409, "재개할 작업이 없습니다.")
            if queue.ticket("library", job.hex):
                raise HTTPException(409, "직전 실행을 정리하고 있습니다. 잠시 후 다시 시도하세요.")
            if parallel.needed(req) > queue.preferences.threads() and runs.cpu_frozen(prev, req):
                raise HTTPException(409, "기존 계산의 CPU 수가 설정 한도보다 큽니다. 한도를 높이거나 새로 실행하세요.")
            with runs.database() as db:
                db.execute(
                    "UPDATE runs SET status='queued',stop=0,step='재개 대기' WHERE id=?",
                    (job.hex,),
                )
            try:
                dispatch(job.hex)
            except HTTPException:
                with runs.database() as db:
                    db.execute(
                        "UPDATE runs SET status=?,stop=?,step=? WHERE id=?",
                        (prev["status"], prev["stop"], prev["step"], job.hex),
                    )
                raise
        return {"id": job.hex}

    @router.get("/runs/{job}/results")
    def results(
        job: uuid.UUID, offset: int = Query(0, ge=0), scaffolds: bool = False,
        tier: Literal["matched", "review", "quarantined"] | None = None,
        pocket: int | None = Query(default=None, gt=0),
        toxicity: bool = False,
    ):
        require(job)
        rs = runs.result_rows(job.hex)
        has_toxicity = any(r.get("assessment") for r in rs)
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
        if toxicity:
            rs = sorted((r for r in rs if r.get("tox_rank")),
                        key=lambda r: (r["result_structure"] or "", r["result_pocket"] or 0, r["tier"], r["tox_rank"]))
        elif len(sites) > 1 and pocket is None:
            rs = sorted(rs, key=lambda r: (r["name"].casefold(), r["cid"]))
        return {"count": len(rs), "items": rs[offset : offset + 40], "sites": sites, "has_toxicity": has_toxicity}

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
        run = require(job)
        try:
            views = runs.views_path(runs.RUNS / job.hex, cid)
        except ValueError as exc:
            raise HTTPException(422, "화합물 ID를 확인하세요.") from exc
        with runs.database() as db:
            r = db.execute(
                "SELECT pose,metrics,energy FROM outcomes WHERE job=? AND cid=? AND status='accepted'",
                (job.hex, cid),
            ).fetchone()
        if not r:
            raise HTTPException(404, "저장된 도킹 포즈가 없습니다.")
        directory = runs.RUNS / job.hex
        try:
            metrics = json.loads(r["metrics"] or "{}")
            site = metrics.get("representative")
            req = json.loads(run["request"])
            energy = r["energy"]
            selected = runs.validate_representative(req, metrics, cid, energy)
            meta = site or json.loads((directory / "site.json").read_text())
            if not site:
                runs.check_fixed_site(req, meta)
            pose = r["pose"]
            candidate = None
            if pocket is not None and pocket != selected:
                candidate = next((c for c in (site or {}).get("candidates", []) if c["id"] == pocket), None)
                if not candidate:
                    raise HTTPException(404, "이 화합물에서 저장한 후보 포켓이 아닙니다.")
                selected = pocket
                energy = candidate["energy"]
                site = json.loads(views.read_text())[str(pocket)]
                pose = site["pose"]
                metrics = {}
            protein = runs.saved_protein(directory, site)
            selection = (site or meta["geometry"])["selection"]
            sdf = runs.checked_pose(metrics, site, pose, cid, selected, energy)
            legacy = candidate is not None and runs.validate_alternative(
                site, candidate, protein, job.hex, cid, r["pose"])
            context = runs.pose_context(protein, selection, pose, metrics, site, meta)
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
            raise HTTPException(409, "저장된 수용체 또는 포즈를 검증할 수 없습니다.") from exc
        return {"protein": protein, "selection": selection, "pose": pose, "pose_sdf": sdf,
                "receptor_context": context, "legacy": legacy}

    app.include_router(router)
    return dispatch, create, recommended
