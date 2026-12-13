"""Repeat a saved evaluation, revalidating the target and all inputs at submission."""

import json
from typing import Literal
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import library_api
import pocket_policy
import projects
from execution_service import read_job


class Source(BaseModel):
    kind: Literal["library", "workbench", "template"]
    id: UUID


class Template(Source):
    name: str = Field(min_length=1, max_length=80)


class Repeat(Source):
    request_id: UUID
    accession: str = Field(pattern=r"^[A-Z0-9]{6,10}$")


def retarget(kind, original, accession, recommend):
    req = dict(original, accession=accession)
    if original["accession"] != accession:
        if req.get("quality_policy", "standard") != "standard":
            raise HTTPException(422, "탐색용 비교는 새 표적의 사전 검사를 확인한 뒤 워크벤치에서 선택하세요.")
        req["pocket"] = None
        if kind == "workbench":
            if req.get("mode", "manual") == "manual":
                req["mode"] = "auto"
        elif original.get("pocket") or original.get("smart"):
            req["smart"] = True
            req["pocket"] = recommend(accession)["pocket"]
    return req


def register(app, queue, workbench, submit, create_panel, recommend):
    router = APIRouter(prefix="/api")

    def inputs(source):
        job = source.id.hex
        if source.kind == "template":
            with queue.db() as db:
                row = db.execute(
                    "SELECT kind,request FROM templates WHERE id=?", (job,)
                ).fetchone()
                if row is None:
                    raise HTTPException(404, "삭제된 템플릿입니다.")
                return row[0], json.loads(row[1])
        if source.kind == "workbench":
            try:
                req = read_job(job)
            except FileNotFoundError:
                raise HTTPException(404, "워크벤치 실행을 찾을 수 없습니다.")
            except (OSError, ValueError) as exc:
                raise HTTPException(409, "원본 입력과 실행 기록을 확인할 수 없습니다.") from exc
            model = workbench
        else:
            req = json.loads(library_api.require(source.id)["request"])
            model = library_api.Batch
        # Never carry over job IDs, runtime settings, engine hashes, or old recommendations.
        return source.kind, {
            k: req[k] for k in model.model_fields if k != "request_id" and k in req
        }

    @router.get("/templates")
    def templates():
        with queue.db() as db:
            rows = db.execute(
                "SELECT id,name,kind,request FROM templates ORDER BY rowid DESC"
            )
            return [
                dict(id=job, name=name, kind=kind, **describe(kind, json.loads(raw)))
                for job, name, kind, raw in rows
            ]

    def describe(kind, req):
        if kind == "workbench":
            detail = projects.ligand_label(req)
        else:
            detail = (
                f"{library_api.CATEGORIES[req['category']]} · 패널 최대 {req['size']}종"
            )
        return {
            "accession": req["accession"],
            "detail": detail,
            "quality_caption": pocket_policy.caption(req),
            **pocket_policy.fields(req),
            "pocket": req.get("pocket"),
            "exhaustiveness": req["exhaustiveness"],
            "mode": req.get("strategy") or req.get("mode", "manual"),
        }

    @router.post("/templates")
    def save(source: Template):
        kind, req = inputs(source)
        name = source.name.strip()
        if not name:
            raise HTTPException(422, "이름을 입력하세요.")
        key = uuid4().hex
        with queue.db() as db:
            if not db.execute(
                "INSERT OR IGNORE INTO templates VALUES(?,?,?,?)",
                (key, name, kind, json.dumps(req)),
            ).rowcount:
                raise HTTPException(409, "같은 이름의 템플릿이 있습니다.")
        return {"id": key}

    @router.delete("/templates/{key}")
    def remove(key: UUID):
        with queue.db() as db:
            db.execute("DELETE FROM templates WHERE id=?", (key.hex,))
        return {"ok": True}

    @router.post("/repeats/preview")
    def preview(source: Source):
        kind, req = inputs(source)
        return dict(kind=kind, **describe(kind, req))

    @router.post("/repeats", status_code=202)
    def repeat(source: Repeat):
        kind, original = inputs(source)
        req = retarget(kind, original, source.accession, recommend)
        key = uuid5(source.request_id, f"{source.kind}/{source.id}/{source.accession}")
        if kind == "library":
            result = create_panel(library_api.Batch(request_id=key, **req))
        else:
            result = submit(workbench(request_id=key, **req))
        return dict(kind=kind, **result)

    app.include_router(router)
