"""Resource planning and per-panel progress. Only the coordinator writes SQLite."""

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import psutil

GIB = 1024**3


def memory_slots():
    try:
        mem = psutil.virtual_memory()
        return max(0, int((mem.available - max(2 * GIB, mem.total / 5)) // GIB))
    except (OSError, psutil.Error):
        return 1


def plan(req, budget, mode, count):
    workers = 1
    if (
        mode == "auto"
        and req.get("pocket") is not None
        and req["strategy"] in ("full", "diverse")
        and budget >= 4
    ):
        slots = 4 if budget >= 8 else 2
        # Short panels regressed when splitting Vina's available search threads.
        if count <= 10:
            slots = min(slots, budget // req["exhaustiveness"])
        workers = max(1, min(slots, count, memory_slots()))
    cpu = min(budget // workers, req["exhaustiveness"]) if workers > 1 else budget
    return {"mode": mode, "budget": budget, "workers": workers, "threads": cpu}


def assign(req, preferences, count):
    layout = plan(req, preferences.threads(), preferences.panel_mode, count)
    req.update(cpu=layout["threads"], execution=layout)


def width(req):
    return req.get("execution", {}).get("workers", 1)


def needed(req):
    return width(req) * req.get("cpu", 2)


def check(req):
    layout = req.get("execution")
    if layout is None:
        return
    if (
        not isinstance(layout, dict)
        or layout.get("mode") not in ("auto", "serial")
        or any(
            type(layout.get(k)) is not int or layout[k] < 1
            for k in ("threads", "workers", "budget")
        )
        or layout["threads"] != req.get("cpu")
        or needed(req) > layout["budget"]
        or width(req) > 4
        or (
            width(req) > 1
            and (
                layout["mode"] != "auto"
                or req.get("pocket") is None
                or req.get("strategy") not in ("full", "diverse")
            )
        )
    ):
        raise ValueError("저장된 동시 실행 설정을 확인하세요.")


@dataclass
class Attempt:
    row: dict
    stage: str
    folder: Path
    started: float = field(default_factory=time.monotonic)
    phase: str = "구조 준비"
    log_start: float = 0
    cache_key: str | None = None

    @property
    def cid(self):
        return self.row["id"]

    def view(self):
        return dict(
            cid=self.cid,
            name=self.row["name"],
            phase=self.phase,
            path=self.folder.name,
            since=self.log_start,
        )


class Runtime:
    def __init__(self, db, job):
        self.job = job
        self.active = {}
        self.started = time.monotonic()
        row = db.execute(
            "SELECT elapsed FROM panel_runtime WHERE job=?", (job,)
        ).fetchone()
        self.previous = row[0] if row else 0
        self.save(db)

    def save(self, db):
        elapsed = self.previous + time.monotonic() - self.started
        active = json.dumps([x.view() for x in self.active.values()])
        db.execute(
            "INSERT OR REPLACE INTO panel_runtime(job,elapsed,active,updated) VALUES(?,?,?,?)",
            (self.job, elapsed, active, time.time()),
        )


def stats(db, job, running=False):
    row = db.execute(
        "SELECT elapsed,active,updated FROM panel_runtime WHERE job=?", (job,)
    ).fetchone()
    if not row:
        return None, []
    extra = max(0, time.time() - row[2]) if running else 0
    return row[0] + extra, json.loads(row[1]) if running else []
