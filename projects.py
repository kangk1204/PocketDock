"""Local annotations, separate from immutable docking inputs and results."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import catalog
import pocket_policy
import library_runs
from docking import read_input, read_state
from library_api import CATEGORIES, PROFILES, legacy
from runtime_paths import DATA, VERSION

router = APIRouter(prefix="/api/projects")


class Note(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    project: str = Field(default="", max_length=100)
    purpose: str = Field(default="", max_length=300)
    memo: str = Field(default="", max_length=5000)
    favorite: bool = False
    revision: int = Field(default=0, ge=0)


def connect():
    db = sqlite3.connect(DATA / "notes.sqlite", timeout=5)
    db.execute("CREATE TABLE IF NOT EXISTS notes(kind TEXT,job TEXT,note TEXT,PRIMARY KEY(kind,job))")
    return db


def ligand_label(req):
    """Short input preview plus a fingerprint of the full submitted text."""
    raw = req.get("ligand")
    if not isinstance(raw, str) or not raw.strip():
        return "리간드 미기록"
    sdf = req.get("format") == "sdf"
    title = raw.splitlines()[0] if sdf else raw
    title = " ".join(title.split())
    if len(title) > 36:
        title = title[:33] + "…"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return f'{"SDF" if sdf else "SMILES"} {title} · #{digest}'


def panel_label(req):
    category = CATEGORIES.get(req.get("category"), "패널")
    profile = PROFILES.get(req.get("profile"))
    return " · ".join(filter(None, (category, profile)))


def workbench(folder: Path):
    state = read_state(folder / "state.json")
    info = None
    site = state.get("winner") or {}
    review = False
    if (folder / "result.json").is_file():
        info = json.loads((folder / "result.json").read_text())
        if not isinstance(info, dict):
            raise ValueError("저장된 결과 형식을 확인하세요.")
        context = info.get("receptor_context")
        review = isinstance(context, dict) and bool(context.get("review"))
        site = info["pocket"]
        if not isinstance(site, dict):
            raise ValueError("저장된 포켓 정보를 읽을 수 없습니다.")
    req = read_input(folder, info)
    submitted = state.get("submitted_at")
    if submitted is None:
        submitted = (folder / "request.json").stat().st_mtime
    if not isinstance(site, dict):
        raise ValueError("저장된 포켓 정보를 읽을 수 없습니다.")
    screen = state.get("screen")
    counts = {k: screen.get(k) for k in ("catalog_passed", "docked", "completed")} if isinstance(screen, dict) else None
    return dict(kind="workbench", screen=counts, quality_caption=pocket_policy.caption(req), **pocket_policy.fields(req),
                context_review=int(review), ligand_label=ligand_label(req), id=folder.name, name=req["accession"], acc=req["accession"],
                mode=req.get("mode", "manual"), status=state["status"], date=1000 * library_runs.timestamp(submitted), sid=site.get("sid") or "—",
                pocket=req.get("pocket") or site.get("id"), version=None)


@router.get("")
def records(summary: bool = False):
    items = []
    skipped = 0
    with library_runs.database() as db:
        for r in db.execute(
            """SELECT id, request, created, status,
                      (SELECT count(*) FROM outcomes WHERE job=runs.id) processed
               FROM runs"""
        ):
            try:
                req = json.loads(r["request"])
                if not library_runs.valid_job(r["id"]) or not isinstance(req, dict):
                    raise ValueError("패널 기록을 읽을 수 없습니다.")
                library_runs.timestamp(r["created"])
                archived = legacy(req["version"])
                detail = panel_label(req)
            except (OSError, ValueError, KeyError, TypeError):
                skipped += 1
                continue
            items.append(dict(kind="library", quality_caption=pocket_policy.caption(req), **pocket_policy.fields(req),
                              archive=archived, id=r["id"], acc=req.get("accession", "미기록"), mode=req.get("strategy", "미기록"),
                              date=r["created"] * 1000, pocket=req.get("pocket"), detail=detail,
                              status=r["status"], processed=r["processed"], version=req["version"]))
    for folder in (DATA / "jobs").glob("*/"):
        if re.fullmatch("[0-9a-f]{32}", folder.name):
            try:
                items.append(workbench(folder))
            except (OSError, ValueError, KeyError, TypeError):
                skipped += 1
    items.sort(key=lambda item: -item["date"])
    result = dict(version=VERSION, skipped=skipped, items=items)
    if items and catalog.DB.is_file():
        # Keep saved results readable while the optional name lookup is unavailable.
        try:
            with closing(catalog.connect()) as proteins:
                genes = {}
                for item in items:
                    acc = item["acc"]
                    if not isinstance(acc, str):
                        continue
                    if acc not in genes:
                        row = proteins.execute("SELECT genes FROM proteins WHERE acc=?", (acc,)).fetchone()
                        genes[acc] = (row[0] if row else None) or acc
                    item["gene"] = genes[acc]
        except sqlite3.Error:
            result["names_unavailable"] = True
    if summary:
        # Direct links do not need private notes or a report file check per job.
        return result
    from analysis_reports import destination, status as report_status
    with library_runs.database() as db:
        counts = dict(db.execute("""
            SELECT job, count(*) FROM outcomes
            WHERE status='accepted' AND CASE WHEN json_valid(metrics)
                THEN json_extract(metrics,'$.context_review') END = 1 GROUP BY job
        """))
    for item in items:
        if item["kind"] == "library":
            item["context_review"] = counts.get(item["id"], 0)
    with closing(connect()) as db:
        notes = {}
        for k, j, note in db.execute("SELECT * FROM notes"):
            try:
                notes[k, j] = Note.model_validate_json(note).model_dump()
            except ValueError:
                notes[k, j] = {"note_unavailable": True}
    for item in items:
        if item["status"] == "complete" and not item.get("archive"):
            item["report"] = report_status(item["kind"], item["id"])
            item["original_report"] = destination(item["kind"], item["id"], original=True).is_file()
        item.update(Note().model_dump())
        item.update(notes.get((item["kind"], item["id"]), {}))
    return result


@router.post("/{kind}/{job}")
def save(kind: Literal["library", "workbench"], job: UUID, note: Note):
    if kind == "library":
        try:
            library_runs.getjob(job.hex)
        except KeyError:
            raise HTTPException(404, "실행 기록을 찾지 못했습니다.")
    elif not (DATA / "jobs" / job.hex / "request.json").is_file():
        raise HTTPException(404, "실행 기록을 찾지 못했습니다.")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT note FROM notes WHERE kind=? AND job=?", (kind, job.hex)).fetchone()
        try:
            revision = Note.model_validate_json(row[0]).revision if row else 0
        except ValueError as exc:
            raise HTTPException(409, "저장된 메모를 읽을 수 없어 원본을 유지했습니다.") from exc
        if revision != note.revision:
            raise HTTPException(409, "다른 창에서 수정했습니다. 작성한 내용을 복사한 후 새로고침하세요.")
        saved = note.model_copy(update={"revision": note.revision + 1})
        db.execute("INSERT OR REPLACE INTO notes VALUES (?,?,?)", (kind, job.hex, saved.model_dump_json()))
        return saved
