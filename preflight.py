"""Read-only pocket triage. No structure downloads, ligand preparation or jobs."""

import csv
import io
from collections import Counter
from contextlib import closing
from functools import lru_cache
from typing import Literal

from fastapi import HTTPException, Query
from fastapi.responses import StreamingResponse

import pocket_policy
from catalog import DB, connect
from quality import Excluded, catalog_check
from screening import csv_cell

SOURCE = " FROM structures s JOIN pockets p USING(kind,sid) WHERE s.acc=?"
SORTS = {"id": "p.id", "structure": "p.sid", "method": "p.method",
         "score": "p.score", "confidence": "p.confidence"}
FIELDS = ("accession", "kind", "sid", "id", "method", "label", "score", "confidence",
          "residue_count", "status", "reason", "residues")


def reason(row, policy="standard"):
    try:
        catalog_check(row, policy)
    except Excluded as exc:
        return str(exc)
    return ""


def coverage(accession):
    info = DB.stat()
    return _summary(accession, (DB, info.st_ino, info.st_size, info.st_mtime_ns), pocket_policy.RELEASED)


@lru_cache(maxsize=256)
def _summary(accession, revision, released):
    # Only keep the small aggregate. Large targets have tens of thousands of sites.
    with closing(connect()) as db:
        hit = db.execute("SELECT genes,name FROM proteins WHERE acc=?", (accession,)).fetchone()
        structures = set()
        counts = Counter()
        arms = Counter()
        for row in db.execute("SELECT p.*" + SOURCE, (accession,)):
            structures.add((row["kind"], row["sid"]))
            counts[reason(row)] += 1
            if row["kind"] == "AF2":
                for arm in released:
                    if not reason(row, arm):
                        arms[arm] += 1
    total = sum(counts.values())
    passed = counts.pop("", 0)
    return dict(accession=accession, symbol=(hit[0] or "").partition(" ")[0] if hit else "",
                protein=(hit[1] or "").partition(" (")[0] if hit else "",
                structures=len(structures), kinds=sorted({k for k, _ in structures}),
                pockets=total, passed=passed, excluded=total-passed,
                quality_version=pocket_policy.VERSION,
                exploratory=[] if passed else [
                    dict(id=arm, label=pocket_policy.NAMES[arm], passed=arms[arm])
                    for arm in sorted(arms)
                ],
                reasons=[dict(reason=k, count=n) for k, n in counts.most_common()])


def require_pass(info):
    if not info["pockets"]:
        raise HTTPException(404, "이 표적에 등록된 포켓이 없습니다.")
    if "passed" not in info:
        raise HTTPException(503, "사전 검사 결과를 확인할 수 없습니다. 표적을 다시 선택하세요.")
    if not info["passed"]:
        why = " · ".join(f"{r['reason']} {r['count']}개" for r in info["reasons"])
        raise HTTPException(422, f"후보 {info['pockets']}개 중 사전 통과 0개. 도킹을 시작하지 않았습니다. {why}")


def rows(accession, q, status, sort, direction, exclusion):
    # Only whitelisted columns enter the query. Stream even when exporting all rows.
    col = SORTS[sort]
    order = "DESC" if direction == "desc" else "ASC"
    sql = "SELECT p.*" + SOURCE + f" ORDER BY {col} IS NULL, {col} {order}, p.id"
    needle = q.strip().casefold().removeprefix("#")
    with closing(connect()) as db:
        for row in db.execute(sql, (accession,)):
            why = reason(row)
            if status == "passed" and why or status == "excluded" and not why:
                continue
            if exclusion and why != exclusion:
                continue
            if needle and not any(needle in str(row[k]).casefold()
                                  for k in ("kind", "sid", "id", "method", "label", "residues")):
                continue
            yield dict(row, accession=accession, residue_count=len(set(row["residues"].split())),
                       status="excluded" if why else "passed", reason=why)


def export(records):
    out = io.StringIO()
    out.write("\ufeff")
    writer = csv.writer(out)
    writer.writerow(FIELDS)
    for row in records:
        writer.writerow([csv_cell(row[k]) for k in FIELDS])
        if out.tell() >= 65536:
            yield out.getvalue()
            out.seek(0)
            out.truncate()
    yield out.getvalue()


def register(app):
    @app.get("/api/preflight/{accession}")
    def page(accession: str, q: str = Query("", max_length=100),
             status: Literal["all", "passed", "excluded"] = "all",
             sort: Literal["structure", "id", "method", "score", "confidence"] = "score",
             direction: Literal["asc", "desc"] = "desc",
             exclusion: str = Query("", max_length=100),
             offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
             download: bool = False):
        records = rows(accession, q, status, sort, direction, exclusion)
        if download:
            return StreamingResponse(export(records), media_type="text/csv", headers={
                "Content-Disposition": 'attachment; filename="PocketDock-preflight.csv"'})
        items = []
        count = 0
        for record in records:
            if offset <= count < offset + limit:
                items.append(record)
            count += 1
        return dict(accession=accession, offset=offset, matches=count, items=items)
