import json
import re
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager, closing
from functools import lru_cache
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from typing import Literal

import requests
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from rdkit import Chem
from receptor_context import describe
from starlette.middleware.trustedhost import TrustedHostMiddleware

import analysis_reports
import library_api
import library_runs
import pocket_policy
import preflight
import projects
import repeat_api
from catalog import DB, ROOT, connect
from docking import JOBS, parse_sdf, parse_smiles, read_state, state, verified_result, vina_percent
from evaluation_queue import EvaluationQueue, startup_progress
from execution_service import ExecutionService, read_job
import panel_parallel as parallel
from execution_settings import Preferences
from interactions import contact_report
from pocket_review import review
from pose_rmsd import first_pose_sdf, pose_dispersion
from runtime_paths import DATA, VERSION, acquire
from screening import read_candidate
from structures import matches, model, site_geometry

QUEUE_CAPACITY = 100
queue = EvaluationQueue()
slots = BoundedSemaphore(QUEUE_CAPACITY)
jobs_lock = queue.lock
service = ExecutionService(queue)
pending = {}


@asynccontextmanager
async def lifespan(app):
    if not DB.is_file():
        raise RuntimeError("먼저 ./setup.sh 로 HOTPocket 데이터를 설치하세요.")
    with (DATA / "evaluations.lock").open("a") as guard:
        acquire(guard, wait=False)
        library_runs.initialize()
        JOBS.mkdir(parents=True, exist_ok=True)
        server = getattr(app.state, "server", None)
        if server:
            service.exit_callback = lambda: setattr(server, "should_exit", True)
        service.start(dispatch_job, dispatch_panel)
        try:
            yield
        finally:
            service.stop()


app = FastAPI(title="PocketDock", version=VERSION, lifespan=lifespan)
app.add_middleware(
    TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"]
)


@app.exception_handler(requests.RequestException)
def remote_error(request, error):
    return JSONResponse(
        {
            "detail": "구조 저장소에 연결하지 못했습니다. 잠시 후 다시 시도하거나 다른 구조를 선택하세요."
        },
        status_code=502,
    )


@app.exception_handler(ValueError)
def invalid(request, error):
    return JSONResponse({"detail": str(error)}, status_code=422)


@app.websocket("/api/tabs")
async def tab_presence(ws: WebSocket, registering: bool = False):
    if ws.headers.get("origin") != "http://" + ws.headers.get("host", ""):
        await ws.close(code=1008)
        return
    tab = uuid.uuid4()
    service.connect_tab(tab, registering)
    try:
        await ws.accept()
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        service.disconnect_tab(tab)


@app.get("/api/settings")
def settings():
    return service.settings()


@app.put("/api/settings")
def configure(preferences: Preferences):
    if preferences.auto_exit and not service.exit_callback:
        raise HTTPException(409, "앱 자동 종료는 PocketDock 바로가기 또는 start.sh로 실행해야 사용할 수 있습니다.")
    queue.configure(preferences)
    return service.settings()


class QueueOrder(BaseModel):
    revision: str
    tickets: list[uuid.UUID] = Field(max_length=QUEUE_CAPACITY)


class Cancellations(BaseModel):
    tickets: list[uuid.UUID] = Field(min_length=1, max_length=QUEUE_CAPACITY)


@app.put("/api/queue/order")
def reorder(order: QueueOrder):
    if not queue.reorder([t.hex for t in order.tickets], order.revision):
        raise HTTPException(409, "대기열이 바뀌었습니다. 순서를 다시 확인하세요.")
    return {"ok": True}


@app.post("/api/queue/cancel")
def cancel_many(batch: Cancellations):
    # Check each ticket at the actual transition. Never cancel a newly started job.
    return {"cancelled": [t.hex for t in batch.tickets if service.cancel(t.hex)]}


class QueueControl(BaseModel):
    action: Literal["pause", "resume"]


@app.post("/api/queue/control")
def control(command: QueueControl):
    if command.action == "pause":
        queue.pause()
    else:
        queue.resume()
    return {"paused": queue.paused}


@app.get("/api/queue")
def evaluations():
    with queue.lock:
        snapshot = queue.snapshot()
        revision, paused, prefs = queue.revision, queue.paused, queue.preferences
        active = queue.active
        started = queue.started(active)
    items = []
    now = time.time()
    history = {}
    threads = prefs.threads()
    with library_runs.database() as db, closing(connect()) as catalog:
        db.execute("BEGIN")
        for kind, job, running, ticket in snapshot:
            try:
                seconds = None
                if kind == "library":
                    record = db.execute("SELECT * FROM runs WHERE id=?", (job,)).fetchone()
                    if record is None:
                        raise KeyError(job)
                    req = json.loads(record["request"])
                    if not isinstance(req, dict):
                        raise ValueError("패널 입력을 읽을 수 없습니다.")
                    cpu = req.get("cpu", 2)
                    if running:
                        progress = library_runs.panel_progress(db, record, req)
                        eta = progress.get("eta") or {}
                        if eta.get("finish_at"):
                            seconds = max(0, eta["finish_at"] - now)
                    else:
                        total = len(library_runs.members(req))
                        n = total if req["strategy"] == "full" else min(total, req["budget"])
                        done, failed = db.execute(
                            "SELECT count(*),count(CASE WHEN status='failed' THEN 1 END) FROM outcomes WHERE job=?",
                            (job,),
                        ).fetchone()
                        retries = failed if req["strategy"] != "hierarchy" else 0
                        if not done and not record["context"] and "cpu" in req:
                            if "execution" in req:
                                parallel.assign(req, prefs, n)
                            else:
                                req["cpu"] = threads
                            cpu = req["cpu"]
                        progress = {"target": n, "processed": done, "execution": req.get("execution"),
                                    "retrying": bool(retries and done == n)}
                        key = (req["accession"], req.get("pocket"), req["padding"], req["exhaustiveness"], cpu, parallel.width(req))
                        if key not in history:
                            history[key] = library_runs.comparable_times(db, dict(req, cpu=cpu))
                        if len(history[key]) >= 3:
                            seconds = median(history[key]) * (n - done + retries)
                    detail = projects.panel_label(req)
                    submitted = record["created"]
                    stopping = bool(record["stop"])
                else:
                    req = read_job(job)
                    cpu = req.get("cpu", 2) if running else threads
                    record = read_job(job, "state")
                    detail = projects.ligand_label(req)
                    submitted = record.get("submitted_at")
                    progress = {}
                    stopping = (JOBS / job / "cancel").exists()
                    seconds = service.estimate_job(dict(req, cpu=cpu), started if running else 0)
                progress["step"] = record["step"]
                if running and record["status"] == "queued":
                    progress.update(startup_progress(started, now))
                    seconds = None
                elif running and record["status"] == "complete":
                    # The worker still owns this slot while handing off its result.
                    progress["step"] = "결과 정리 중"
                    seconds = None
                elif record["status"] not in ("running", "queued"):
                    continue
                acc = req["accession"]
                if not isinstance(acc, str) or not acc:
                    raise ValueError("표적 정보가 없습니다.")
                row = catalog.execute("SELECT genes FROM proteins WHERE acc=?", (acc,)).fetchone()
                items.append(dict(kind=kind, id=job, ticket=ticket, acc=acc, detail=detail,
                                  date=library_runs.timestamp(submitted) * 1000 if submitted is not None else None,
                                  mode=req.get("strategy") if kind == "library" else req.get("mode", "manual"),
                                  pocket=req.get("pocket"), quality_caption=pocket_policy.caption(req),
                                  **pocket_policy.fields(req),
                                  gene=(row[0] if row else None) or acc, cpu=cpu, running=running,
                                  seconds=seconds, stopping=stopping, **progress))
            except (OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError):
                # Keep the slot and ticket visible so a single broken input cannot
                # hide the rest of the queue or shift another job into its place.
                items.append(dict(
                    kind=kind, id=job, ticket=ticket, running=running, unavailable=True,
                    acc=None, gene=None, seconds=None, cpu=None, stopping=False,
                    detail="저장된 작업 정보를 읽을 수 없습니다.", step="작업 정보 확인 필요",
                ))
    finish = None
    if items and not paused and all(x["seconds"] is not None for x in items):
        finish = prefs.finish_time(now, sum(x["seconds"] for x in items))
    return dict(items=items, capacity=QUEUE_CAPACITY, revision=revision, paused=paused,
                completed=service.completed, night_wait=not prefs.allowed(), finish_at=finish, usage=service.usage.sample(),
                **service.settings())


@app.get("/api/health")
def health():
    return {"app": "PocketDock", "version": VERSION, "catalog": DB.is_file()}


@app.get("/")
def home():
    return FileResponse(ROOT / "static/index.html")


@app.get("/library")
def library_home():
    return FileResponse(ROOT / "static/library.html")


@app.get("/api/proteins")
def search(q: str = Query(min_length=1, max_length=100)):
    term = q.strip()
    if not term:
        return []
    with closing(connect()) as db:
        hits = []
        if re.fullmatch(r"[1-9][a-zA-Z0-9]{3}", term):
            hits = [dict(r) for r in db.execute(
                """SELECT p.acc,p.genes,p.name,s.sid AS pdb FROM structures s
                   JOIN proteins p ON p.acc=s.acc WHERE s.kind='PDB' AND s.sid=?
                   ORDER BY p.acc""", (term.lower(),)
            )]
        # Keep exact hits even when our local catalog lacks a structure. Otherwise
        # an alias of another protein can silently take the primary symbol's place.
        rows = db.execute(
            """
         WITH matches AS (
           SELECT acc,genes,name,EXISTS(SELECT 1 FROM structures s WHERE s.acc=p.acc) AS available,
             CASE WHEN acc=:term THEN 0
               WHEN upper(substr(genes||' ',1,instr(genes||' ',' ')-1))=:term THEN 1
               WHEN instr(' '||upper(genes)||' ',' '||:term||' ') THEN 2
               WHEN upper(substr(name||' (',1,instr(name||' (',' (')-1))=:term THEN 3
               WHEN instr(upper(genes),:term)=1 THEN 4
               WHEN instr(upper(name),:term)=1 THEN 5 ELSE 6 END AS priority
           FROM proteins p
           WHERE instr(upper(genes),:term) OR instr(upper(name),:term) OR instr(acc,:term)
         )
         SELECT * FROM matches WHERE available OR priority < 4
         ORDER BY priority,length(name),acc LIMIT 24
        """,
            {"term": term.upper()},
        )
        match_types = ("accession", "symbol", "alias", "name")
        for row in rows:
            hit = dict(row)
            priority = hit.pop("priority")
            hit["match"] = match_types[priority] if priority < len(match_types) else "partial"
            hit["available"] = bool(hit["available"])
            hits.append(hit)
        for hit in hits:
            hit.setdefault("match", "pdb")
            hit.setdefault("available", True)
            hit["symbol"] = (hit["genes"] or "").partition(" ")[0]
            hit["protein"] = (hit["name"] or "").partition(" (")[0]
        # A unique accession is definitive. A symbol shared with an alias, a
        # substring, or a multi-protein PDB always needs an explicit choice.
        exact = [h for h in hits if h["match"] != "partial"]
        for hit in hits:
            hit["auto_select"] = hit["available"] and (
                hit["match"] == "accession" or
                (hit["match"] in ("symbol", "pdb") and len(exact) == 1)
            )
        return hits


@app.get("/api/structures/{accession}")
def structures(accession: str):
    with closing(connect()) as db:
        return [
            dict(r)
            for r in db.execute(
                """SELECT s.kind,s.sid,(o.sid IS NOT NULL) AS observed FROM structures s
                   LEFT JOIN observed o ON s.acc=o.acc AND s.sid=o.sid
                   WHERE s.acc=? ORDER BY observed DESC,s.kind DESC,s.sid""",
                (accession,),
            )
        ]


def require_structure(db, accession, kind, sid):
    if not db.execute(
        "SELECT 1 FROM structures WHERE acc=? AND kind=? AND sid=?",
        (accession, kind, sid),
    ).fetchone():
        raise HTTPException(404, "HOTPocket에 해당 표적 구조가 없습니다.")


@app.get("/api/pockets/{accession}/{kind}/{sid}")
def pockets(accession: str, kind: str, sid: str):
    with closing(connect()) as db:
        require_structure(db, accession, kind, sid)
        resmap, targets, _, _, ligands = model(kind, sid)
        rows = db.execute(
            "SELECT * FROM pockets WHERE kind=? AND sid=? ORDER BY (method='BioLiP2') DESC,score DESC,id",
            (kind, sid),
        )
        return [
            dict(r, exclusion=preflight.reason(r))
            for r in rows if matches(r, resmap, targets, accession, ligands)
        ]


@app.get("/api/structure/{accession}/{kind}/{sid}")
def structure(accession: str, kind: str, sid: str):
    with closing(connect()) as db:
        require_structure(db, accession, kind, sid)
    return PlainTextResponse(model(kind, sid)[2])


def pocket_row(accession, pocket):
    with closing(connect()) as db:
        row = db.execute("SELECT * FROM pockets WHERE id=?", (pocket,)).fetchone()
        if not row:
            raise HTTPException(404, "포켓을 찾을 수 없습니다.")
        require_structure(db, accession, row["kind"], row["sid"])
        return dict(row)


@app.get("/api/geometry/{accession}/{pocket}")
def geometry(accession: str, pocket: int):
    return site_geometry(pocket_row(accession, pocket), accession)[0]


@app.get("/api/review/{accession}/{pocket}")
def pocket_review(accession: str, pocket: int):
    row = pocket_row(accession, pocket)
    resmap, targets, _, _, ligands = model(row["kind"], row["sid"])
    if not matches(row, resmap, targets, accession, ligands):
        raise HTTPException(404, "이 단백질의 포켓 잔기를 확인할 수 없습니다.")
    return review(row, accession)


class Run(BaseModel):
    request_id: uuid.UUID | None = None
    accession: str = Field(pattern=r"^[A-Z0-9]{6,10}$")
    mode: Literal["manual", "auto", "all"] = "manual"
    quality_policy: pocket_policy.Policy = "standard"
    quality_version: Literal[pocket_policy.VERSION] = pocket_policy.VERSION
    pocket: int | None = Field(default=None, gt=0)
    format: Literal["smiles", "sdf"]
    ligand: str = Field(min_length=1, max_length=150000)
    padding: float = Field(default=4, ge=2, le=10, allow_inf_nan=False)
    exhaustiveness: int = Field(default=8, ge=1, le=32)


def worker(folder, mode):
    service.workbench(folder, mode)


def dispatch_job(folder, mode, restore=False):
    if restore and not slots.acquire(blocking=False):
        raise RuntimeError("Too many saved jobs")
    try:
        args = ("workbench", folder.name, worker, folder, mode)
        task = queue.submit(*args, restore=True) if restore else queue.submit(*args)
    except (RuntimeError, OSError, sqlite3.Error):
        slots.release()
        if restore:
            raise
        state(folder, "failed", "작업을 시작하지 못했습니다. 다시 실행하세요.")
    else:
        pending[folder.name] = task
        task.add_done_callback(lambda _: release_job(folder))


def release_job(folder):
    with jobs_lock:
        pending.pop(folder.name, None)
        slots.release()


def existing_request(folder, payload):
    if not folder.exists():
        return False
    previous = json.loads((folder / "request.json").read_text())
    previous.pop("cpu", None)
    pocket_policy.normalize_previous(previous)
    if previous != payload:
        raise HTTPException(409, "같은 요청 번호로 다른 작업이 접수되었습니다.")
    return True


class Preview(BaseModel):
    format: Literal["smiles", "sdf"] = "smiles"
    ligand: str = Field(min_length=1, max_length=150000)


@app.post("/api/smiles-preview")
def smiles_preview(req: Preview):
    try:
        mol = parse_sdf(req.ligand) if req.format == "sdf" else parse_smiles(req.ligand)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "svg": library_api.structure_svg(Chem.MolToSmiles(mol)),
        "smiles": Chem.MolToSmiles(mol),
        "atoms": mol.GetNumHeavyAtoms(),
        "missing": sum(s.specified != Chem.StereoSpecified.Specified for s in Chem.FindPotentialStereo(mol)),
    }


@app.post("/api/jobs", status_code=202)
def submit(req: Run):
    folder = JOBS / (req.request_id or uuid.uuid4()).hex
    payload = req.model_dump(exclude={"request_id"})
    with jobs_lock:
        if existing_request(folder, payload):
            return {"id": folder.name}
    policy = pocket_policy.check(payload)
    smiles_preview(Preview(ligand=req.ligand, format=req.format))
    if req.mode == "manual":
        if req.pocket is None:
            raise HTTPException(422, "수동 도킹에는 포켓이 필요합니다.")
        geometry(req.accession, req.pocket)
    elif req.pocket is not None:
        raise HTTPException(422, "자동 도킹에서는 포켓을 시스템이 선택합니다.")
    else:
        info = coverage(req.accession)
        if policy == "standard":
            preflight.require_pass(info)
        elif info["passed"] or not any(arm["id"] == policy for arm in info["exploratory"]):
            raise HTTPException(422, "표준 사전 통과가 0개이고 탐색용 후보가 있는 표적을 선택하세요.")
    with jobs_lock:
        if existing_request(folder, payload):
            return {"id": folder.name}
        if not slots.acquire(blocking=False):
            raise HTTPException(429, "대기열이 가득 찼습니다. 잠시 후 다시 시도하세요.")
        try:
            with TemporaryDirectory(dir=JOBS) as tmp:
                staged = Path(tmp) / "job"
                staged.mkdir()
                (staged / "request.json").write_text(json.dumps(dict(payload, cpu=service.queue.preferences.threads())))
                state(staged, "queued", "실행 대기")
                staged.rename(folder)
        except OSError as error:
            slots.release()
            raise HTTPException(
                507, "서버에 작업을 저장할 수 없습니다. 저장 공간과 권한을 확인하세요."
            ) from error
        dispatch_job(folder, req.mode)
    return {"id": folder.name}


def job_file(job: uuid.UUID, name):
    f = JOBS / job.hex / name
    if not f.is_file():
        raise HTTPException(404, "작업 또는 파일을 찾을 수 없습니다.")
    return f


# Completed job files are immutable. Older comparisons retained only winner coordinates.
@lru_cache(maxsize=64)
def legacy_pose_dispersion(folder, count, include_values=False):
    return pose_dispersion(folder / "poses.pdbqt", count, include_values=include_values)


def job_state(job):
    try:
        return read_state(job_file(job, "state.json"))
    except (ValueError, OSError) as exc:
        raise HTTPException(422, "저장된 워크벤치 진행 정보를 읽을 수 없습니다.") from exc


def completed_result(job, progress):
    try:
        return verified_result(JOBS / job.hex, progress)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(409, "저장된 입력과 결과를 대조할 수 없습니다. 원본 실행 파일을 확인하세요.") from exc


@app.get("/api/jobs/{job}")
def status(job: uuid.UUID):
    data = job_state(job)
    if data["status"] == "complete":
        request_data = completed_result(job, data)[0]
    else:
        try:
            request_data = json.loads((JOBS / job.hex / "request.json").read_text())
        except (OSError, ValueError):
            request_data = {}
    data["ligand_label"] = projects.ligand_label(request_data if isinstance(request_data, dict) else {})
    if isinstance(request_data, dict):
        data["accession"] = request_data.get("accession")
        data.update(pocket_policy.fields(request_data), quality_caption=pocket_policy.caption(request_data))
    if data["status"] in ("running", "queued"):
        data["cancel_requested"] = (JOBS / job.hex / "cancel").exists()
    queue.describe_dispatch("workbench", job.hex, data)
    if data["status"] == "queued" and (library_runs.RUNS / "runs.sqlite").is_file():
        with library_runs.database() as db:
            if db.execute("SELECT 1 FROM runs WHERE status='running' LIMIT 1").fetchone():
                data["step"] = "패널 도킹이 진행 중입니다. 패널 작업이 끝나면 순서대로 시작합니다."
    if data["status"] == "queued" and queue.paused:
        data["step"] = "실행 관리에서 전체 재개를 누르세요."
    elif data["status"] == "queued" and not queue.preferences.allowed():
        data["step"] = f"야간 실행 · {queue.preferences.start}부터 순서대로 시작합니다."
    if data["status"] == "complete" and data.get("winner"):
        for row in data.get("top", []):
            if row["id"] == data["winner"]["id"] and "pose_rmsd_status" not in row:
                row.update(
                    legacy_pose_dispersion(JOBS / job.hex, len(data["energies"]))
                )
    elif data["status"] == "complete" and "pose_rmsd_values_A" not in data:
        data.update(legacy_pose_dispersion(JOBS / job.hex, len(data["energies"]), True))
    log = data.pop("vina_log", None)
    if log and data.get("phase") == "dock":
        percent = vina_percent(JOBS / job.hex / log)
        if percent is not None:
            data["vina_percent"] = percent
    return data


preflight.register(app)


@app.get("/api/coverage/{accession}")
def coverage(accession: str):
    return preflight.coverage(accession)


@app.post("/api/jobs/{job}/cancel")
def cancel(job: uuid.UUID, ticket: uuid.UUID | None = None):
    req = json.loads(job_file(job, "request.json").read_text())
    with jobs_lock:
        if ticket is not None:
            if not queue.cancel_waiting("workbench", job.hex, ticket.hex):
                raise HTTPException(409, "작업 상태가 바뀌어 대기 취소를 적용하지 않았습니다.")
            state(JOBS / job.hex, "cancelled", "대기 취소됨")
            return {"requested": True}
        if req.get("mode", "manual") == "manual":
            task = pending.get(job.hex)
            if task and task.cancel():
                state(JOBS / job.hex, "cancelled", "대기 중인 작업을 중단했습니다.")
            elif status(job)["status"] != "cancelled":
                raise HTTPException(409, "이미 시작된 개별 도킹은 대기열에서 취소할 수 없습니다.")
            return {"requested": True}
        if status(job)["status"] in ("queued", "running"):
            folder = JOBS / job.hex
            (folder / "cancel").touch()
            task = pending.get(job.hex)
            if task and task.cancel():
                state(folder, "cancelled", "대기 중인 작업을 중단했습니다.")
    return {"requested": True}


@app.get("/api/jobs/{job}/saved-view")
def saved_view(job: uuid.UUID):
    state_data = job_state(job)
    if state_data["status"] != "complete":
        raise HTTPException(409, "완료된 작업만 표시할 수 있습니다.")
    req, info, protein, pose = completed_result(job, state_data)
    site = info["pocket"]
    return {"job": job.hex, "accession": req["accession"], "sid": site["sid"],
            "pocket_id": site["id"], "structure": protein, "selection": info["geometry"]["selection"],
            "receptor_context": describe(protein, info["geometry"]["selection"], site, pose)
            if info.get("pose_sha256") else describe(None, None, site),
            "vina": info.get("vina"), "pose_sdf": first_pose_sdf(pose)}


@app.get("/api/jobs/{job}/candidates/{pocket}/view")
def candidate_view(job: uuid.UUID, pocket: int):
    data = status(job)
    if data["status"] != "complete":
        raise HTTPException(409, "비교 완료 후 구조를 확인할 수 있습니다.")
    entry = next((r for r in data.get("top", []) if r["id"] == pocket), None)
    if not entry:
        raise HTTPException(404, "이 작업의 상위 후보에 없는 포켓입니다.")
    saved = JOBS / job.hex / "candidate_views" / f"{pocket}.json"
    if saved.is_file() or "view_sha256" in entry:
        try:
            req = json.loads(job_file(job, "request.json").read_text())
            view = read_candidate(saved.parents[1], req["accession"], entry)
            view["pose_sdf"] = first_pose_sdf(view["pose"])
            view["receptor_context"] = describe(
                view["structure"] if entry.get("view_sha256") else None,
                view["selection"], entry, view["pose"])
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise HTTPException(409, "후보 포즈와 실행 기록을 확인할 수 없습니다.") from exc
        return view
    info = json.loads(job_file(job, "result.json").read_text())
    if pocket == data["winner"]["id"]:
        verified = saved_view(job)
        pose = job_file(job, "poses.pdbqt").read_text().split("ENDMDL", 1)[0]
        return {
            "pocket_id": pocket,
            "structure": verified["structure"],
            "receptor_context": verified["receptor_context"],
            "selection": info["geometry"]["selection"],
            "vina": info.get("vina"),
            "pose": pose,
            "pose_sdf": first_pose_sdf(pose),
            "source": "original",
        }
    row = pocket_row(info["accession"], pocket)
    if (row["kind"], row["sid"]) != (entry["kind"], entry["sid"]):
        raise HTTPException(409, "저장 기록과 카탈로그의 구조가 일치하지 않습니다.")
    geometry, pdb = site_geometry(row, info["accession"])
    return {
        "pocket_id": pocket,
        "structure": pdb,
        "selection": geometry["selection"],
        "pose": None,
        "source": "catalog",
    }


@app.get("/api/jobs/{job}/pose.sdf", response_class=PlainTextResponse)
def ligand_view(job: uuid.UUID):
    if status(job)["status"] != "complete":
        raise HTTPException(409, "도킹 완료 후 포즈를 확인할 수 있습니다.")
    return first_pose_sdf(job_file(job, "poses.pdbqt").read_text())


@app.get("/api/jobs/{job}/interactions.json")
def interactions(job: uuid.UUID):
    if status(job)["status"] != "complete":
        raise HTTPException(409, "도킹 완료 후 잔기 접촉을 계산할 수 있습니다.")
    manifest = json.loads(job_file(job, "result.json").read_text())
    if "interactions" in manifest:
        return manifest["interactions"]
    if "interaction_error" in manifest:
        raise HTTPException(422, manifest["interaction_error"])
    # Existing runs can be analyzed from the exact exported coordinates.
    try:
        return contact_report(JOBS / job.hex)
    except (OSError, ValueError) as exc:
        raise HTTPException(
            422, "저장된 도킹 좌표에서 잔기 접촉을 계산할 수 없습니다."
        ) from exc


@app.get("/api/jobs/{job}/{filename}")
def download(
    job: uuid.UUID,
    filename: Literal[
        "poses.pdbqt", "result.zip", "result.json", "comparison.csv", "structure.pdb"
    ],
):
    stage = status(job)["status"]
    if stage != "complete" and not (
        filename == "comparison.csv" and stage in ("failed", "cancelled", "no_match")
    ):
        raise HTTPException(409, "작업이 아직 완료되지 않았습니다.")
    return FileResponse(job_file(job, filename), filename=filename)


@app.get("/projects")
def project_page():
    return FileResponse(ROOT / "static/projects.html")


app.include_router(projects.router)
analysis_reports.register(app, service, saved_view)
dispatch_panel, create_panel, recommend = library_api.register(app, queue, slots, service.panel)

repeat_api.register(app, queue, Run, submit, create_panel, recommend)

app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


if __name__ == "__main__":
    import os

    import uvicorn

    app.state.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=int(os.getenv("PORT", "8078"))))
    try:
        app.state.server.run()
    except KeyboardInterrupt:
        pass
