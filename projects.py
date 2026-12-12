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

import library_runs
from library_api import legacy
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


def workbench(folder: Path):
    req = json.loads((folder / "request.json").read_text())
    state = json.loads((folder / "state.json").read_text())
    site = state.get("winner") or {}
    if req.get("pocket") and (folder / "result.json").is_file():
        site = json.loads((folder / "result.json").read_text())["pocket"]
    return dict(kind="workbench", ligand_label=ligand_label(req), id=folder.name, name=req["accession"], acc=req["accession"],
                mode=req.get("mode", "manual"), status=state["status"], date=1000 * (state.get("submitted_at")
                or (folder / "request.json").stat().st_mtime), sid=site.get("sid") or "—",
                pocket=req.get("pocket") or site.get("id"), version=None)


@router.get("")
def records():
    from analysis_reports import status as report_status
    with closing(connect()) as db:
        notes = {(k, j): json.loads(note) for k, j, note in db.execute("SELECT * FROM notes")}
    items = []
    skipped = 0
    with library_runs.database() as db:
        for r in db.execute("SELECT id, request, created, status FROM runs"):
            try:
                req = json.loads(r["request"])
                archived = legacy(req["version"])
            except (OSError, ValueError, KeyError, TypeError):
                skipped += 1
                continue
            items.append(dict(kind="library", archive=archived, id=r["id"], acc=req.get("accession", "미기록"), mode=req.get("strategy", "미기록"),
                              date=r["created"] * 1000, pocket=req.get("pocket"),
                              status=r["status"], version=req["version"]))
    for path in (DATA / "jobs").glob("*/request.json"):
        if re.fullmatch("[0-9a-f]{32}", path.parent.name):
            try:
                items.append(workbench(path.parent))
            except (OSError, ValueError, KeyError, TypeError):
                skipped += 1
    for item in items:
        if item["status"] == "complete" and not item.get("archive"):
            item["report"] = report_status(item["kind"], item["id"])
        item.update(notes.get((item["kind"], item["id"]), Note().model_dump()))
    return dict(version=VERSION, skipped=skipped, items=sorted(items, key=lambda x: -x["date"]))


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
        if (json.loads(row[0])["revision"] if row else 0) != note.revision:
            raise HTTPException(409, "다른 창에서 수정했습니다. 작성한 내용을 복사한 후 새로고침하세요.")
        saved = note.model_copy(update={"revision": note.revision + 1})
        db.execute("INSERT OR REPLACE INTO notes VALUES (?,?,?)", (kind, job.hex, saved.model_dump_json()))
        return saved
