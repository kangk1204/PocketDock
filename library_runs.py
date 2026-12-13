"""Checkpointed library docking with per-ligand comparison or a shared binding site."""

import csv
import hashlib
import io
import json
import math
import re
import shutil
import sqlite3
import subprocess
import time
from collections import Counter
from contextlib import closing, contextmanager
from functools import lru_cache
from importlib.metadata import version as package_version
from pathlib import Path
from statistics import fmean, pstdev
from tempfile import NamedTemporaryFile, mkdtemp
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait

import panel_parallel as parallel

from rdkit import Chem

from catalog import DATA, connect
from docking import dock_site, pose_energies, prepare_ligand, prepare_receptor, vina_percent
from interactions import contact_report
from library_sources import quarantined
from library_curation import priority
from library_catalog import (
    DIR,
    compound_index,
    panel,
    products,
    property_reference,
    snapshot,
)
from library_search import hierarchy_plan, replay, replay_times, reportable_replay
from library_stereo import annotation
from pose_rmsd import first_pose_sdf, pose_dispersion
from quality import Excluded, inspect_site, overlap_names, pdbqt_xyz, prepared_environment, select_poses
import pocket_policy
import preflight
from runtime_paths import VINA, acquire
from screening import candidates, csv_cell, read_candidate, screen
from structures import site_geometry
from receptor_context import describe, columns as context_columns

RUNS = DATA / "library_runs"
ENGINE = "vina-1.2.7-meeko-0.8-rdkit-2024.09.6-v2"


@lru_cache(maxsize=1)
def base_signature():
    with VINA.open("rb") as executable:
        binary_sha = hashlib.file_digest(executable, "sha256").hexdigest()
    return {
        "pipeline": ENGINE,
        "vina_sha256": binary_sha,
        "dependencies": {p: package_version(p) for p in ["rdkit", "meeko", "gemmi"]},
    }


def engine_signature(cpu=None):
    # Preserve the exact pre-RC18 signature for previously checkpointed runs.
    base = base_signature()
    return base if cpu is None else {**base, "cpu": cpu}


@contextmanager
def database():
    db = sqlite3.connect(RUNS / "runs.sqlite", timeout=30)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def valid_job(job):
    return isinstance(job, str) and re.fullmatch(r"[0-9a-f]{32}", job) is not None


def timestamp(value):
    if type(value) not in (int, float) or not 0 <= value < 253402300800:
        raise ValueError("실행 시간을 읽을 수 없습니다.")
    return value


def initialize():
    RUNS.mkdir(exist_ok=True)
    with database() as db:
        db.executescript("""PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,request TEXT NOT NULL,status TEXT,step TEXT,created REAL,updated REAL,stop INTEGER DEFAULT 0,validation TEXT,context TEXT);
        CREATE TABLE IF NOT EXISTS outcomes(job TEXT,cid TEXT,stage TEXT,status TEXT,energy REAL,detail TEXT,metrics TEXT,pose TEXT,seconds REAL,PRIMARY KEY(job,cid));
        CREATE TABLE IF NOT EXISTS cached(context TEXT,cid TEXT,status TEXT,energy REAL,detail TEXT,metrics TEXT,pose TEXT,PRIMARY KEY(context,cid));
        CREATE TABLE IF NOT EXISTS panel_runtime(
            job TEXT PRIMARY KEY, elapsed REAL NOT NULL, active TEXT NOT NULL, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS run_timing(job TEXT PRIMARY KEY,
            checkpoint REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0));
        CREATE TRIGGER IF NOT EXISTS time_panel_start AFTER UPDATE OF status ON runs
        WHEN OLD.status='queued' AND NEW.status='running'
        BEGIN INSERT OR REPLACE INTO run_timing(job) VALUES (NEW.id); END;
        CREATE TRIGGER IF NOT EXISTS time_panel_outcome AFTER INSERT ON outcomes
        BEGIN INSERT OR REPLACE INTO run_timing(job) VALUES (NEW.job); END;""")
        for row in db.execute(
            "SELECT id FROM runs WHERE status IN ('running','queued')"
        ).fetchall():
            if not valid_job(row[0]):
                continue
            with (RUNS / (row[0] + ".lock")).open("a") as handle:
                try:
                    acquire(handle, wait=False)
                except BlockingIOError:
                    continue
                db.execute(
                    "UPDATE runs SET status='paused',step='완료분에서 재개 가능' WHERE id=?",
                    (row[0],),
                )
        # A worker already executing during an upgrade will write its next checkpoint normally.
        db.execute("INSERT OR IGNORE INTO run_timing(job) SELECT id FROM runs WHERE status='running'")


def getjob(job):
    with database() as db:
        r = db.execute("SELECT * FROM runs WHERE id=?", (job,)).fetchone()
    if not r:
        raise KeyError(job)
    return dict(r)


def members(req):
    items = panel(req["version"], req["category"], req["profile"], req.get("route"))[0][: req["size"]]
    return [r for r in items if req.get("group") is None or r["group"] == req["group"]]


def site_row(acc, pocket):
    with closing(connect()) as db:
        row = db.execute(
            "SELECT p.* FROM pockets p JOIN structures s USING(kind,sid) WHERE s.acc=? AND p.id=?",
            (acc, pocket),
        ).fetchone()
    if row is None:
        raise ValueError("표적 단백질과 포켓이 일치하지 않습니다.")
    return dict(row)


def fixed_site(req):
    row = site_row(req["accession"], req["pocket"])
    site = inspect_site(row, req["accession"])
    geo, pdb = site_geometry(row, req["accession"])
    size = [round(max(24, s + 2 * req["padding"]), 3) for s in geo["span"]]
    return row, site, geo, pdb, size


def transition(job, status, step):
    with database() as db:
        db.execute(
            "UPDATE runs SET status=?,step=?,updated=? WHERE id=?",
            (status, step, time.time(), job),
        )


def done_rows(job, *, with_pose=False):
    columns = "cid,status,energy,detail,stage,metrics,seconds" + (",pose" if with_pose else "")
    with database() as db:
        return [
            dict(r)
            for r in db.execute(
                f"SELECT {columns} FROM outcomes WHERE job=? ORDER BY energy IS NULL,energy,cid",
                (job,),
            )
        ]


def cpu_frozen(record, req):
    """Preserve legacy settings and the exact CPU count of checkpointed panels."""
    if record["context"] or "cpu" not in req:
        return True
    with database() as db:
        return db.execute(
            "SELECT 1 FROM outcomes WHERE job=? LIMIT 1", (record["id"],)
        ).fetchone() is not None


def run(job):
    with (RUNS / (job + ".lock")).open("a") as handle:
        try:
            acquire(handle, wait=False)
        except BlockingIOError:
            return
        _run(job)


def bind_context(job, context, *, missing_site=False):
    old = getjob(job)["context"]
    if old and old != context:
        raise ValueError("재개 전 구조 또는 엔진 설정이 달라졌습니다.")
    with database() as db:
        if missing_site and db.execute("SELECT 1 FROM outcomes WHERE job=? LIMIT 1", (job,)).fetchone():
            raise ValueError("이전 결과의 포켓 정보를 찾을 수 없습니다. 새 실행을 시작하세요.")
        db.execute("UPDATE runs SET context=? WHERE id=?", (context, job))


def check_fixed_site(req, meta):
    """Older site files only recorded the structure, not the accession or pocket."""
    site = meta.get("pocket") or {}
    if (not req.get("pocket") or site.get("id", req["pocket"]) != req["pocket"]
            or meta.get("accession", req.get("accession")) != req.get("accession")
            or (site.get("sid") and meta.get("structure")
                and site["sid"].lower() != meta["structure"].lower())):
        raise ValueError("저장된 수용체와 실행 표적 또는 포켓이 다릅니다.")


def prepare_fixed_run(job, req, folder):
    row, site, geo, pdb, size = fixed_site(req)
    context = hashlib.sha256(
        json.dumps(
            [
                engine_signature(req.get("cpu")),
                req["accession"],
                row["id"],
                hashlib.sha256(pdb.encode()).hexdigest(),
                geo["center"],
                size,
                req["exhaustiveness"],
                42,
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    missing_site = not (folder / "site.json").is_file()
    bind_context(job, context, missing_site=missing_site)
    receptor = folder / "receptor.pdbqt"
    if missing_site:
        present = prepare_receptor(folder, pdb)
        meta = {
            "accession": req["accession"],
            "geometry": geo,
            "size": size,
            "structure": row["sid"],
            "protein_sha256": hashlib.sha256(pdb.encode()).hexdigest(),
            "receptor_sha256": hashlib.sha256(receptor.read_bytes()).hexdigest(),
            "pocket": {k: row[k] for k in ("id", "sid", "method", "label", "kind")},
            "present": sorted(present),
            "engine": engine_signature(req.get("cpu")),
            "seed": 42,
        }
        tmp = folder / "site.tmp"
        tmp.write_text(json.dumps(meta))
        tmp.replace(folder / "site.json")
    else:
        meta = json.loads((folder / "site.json").read_text())
        check_fixed_site(req, meta)
        if not receptor.is_file():
            raise ValueError("이전 수용체 파일을 찾을 수 없습니다. 새 실행을 시작하세요.")
        if (meta["structure"].lower() != row["sid"].lower()
                or saved_protein(folder, None) != pdb
                or ("receptor_sha256" in meta and
                    hashlib.sha256(receptor.read_bytes()).hexdigest() != meta["receptor_sha256"])):
            raise ValueError("저장된 수용체가 달라져 재개할 수 없습니다. 새 실행을 시작하세요.")
        present = {tuple(x) for x in meta["present"]}
    prepared = prepared_environment(folder, present)
    return context, (row, site, geo, pdb, size, present, prepared)


def validate_pose(metrics, source, pose, cid, pocket, energy=None):
    """Old views have no binding metadata. Check every available field."""
    if not pose or not pose.strip():
        raise ValueError("포즈 좌표가 없습니다.")
    for record in (metrics, source or {}):
        if record.get("cid", cid) != cid or record.get("pocket", pocket) != pocket:
            raise ValueError("저장된 포즈의 화합물 또는 포켓이 다릅니다.")
        if "pose_sha256" in record and hashlib.sha256(pose.encode()).hexdigest() != record["pose_sha256"]:
            raise ValueError("저장된 포즈 해시가 다릅니다.")
    if energy is not None and pose_energies(pose)[0] != energy:
        raise ValueError("저장된 포즈와 점수가 일치하지 않습니다.")


def validate_representative(req, metrics, cid, energy):
    site = metrics.get("representative") or {}
    automatic = req.get("pocket") is None
    if (not isinstance(site, dict) or metrics.get("accession", req.get("accession")) != req.get("accession")
            or site.get("cid", cid) != cid or bool(site) != automatic):
        raise ValueError("대표 포즈와 표적 또는 화합물이 다릅니다.")
    if type(energy) not in (float, int) or not math.isfinite(energy):
        raise ValueError("대표 포즈의 점수를 확인할 수 없습니다.")
    if site.get("candidates"):
        ids = [c["id"] for c in site["candidates"]]
        if len(ids) != len(set(ids)):
            raise ValueError("동일 포켓이 후보 목록에 중복되어 있습니다.")
        winners = [c for c in site["candidates"] if c["id"] == site["pocket"]]
        if (len(winners) != 1 or winners[0]["energy"] != energy
                or winners[0]["sid"].lower() != site["structure"].lower()):
            raise ValueError("대표 포즈와 후보 목록이 일치하지 않습니다.")
    return site["pocket"] if automatic else req["pocket"]


def archive_digest(view):
    return hashlib.sha256(json.dumps(view, sort_keys=True).encode()).hexdigest()


def validate_alternative(view, candidate, protein, job, cid, representative):
    """Check archive binding after checked_pose and saved_protein. Return True for legacy views."""
    if "archive_sha256" in candidate or "job" in view:
        if (view.get("job") != job or view.get("sid") != candidate.get("sid")
                or candidate.get("archive_sha256") != archive_digest(view)):
            raise ValueError("비교 포즈가 이 실행의 저장 기록과 다릅니다.")
    if all(field in view for field in ("pocket", "cid", "pose_sha256")):
        return False
    # Early snapshots only stored a receptor digest, residues and SDF keyed by pocket.
    # The PDB header and the representative's exact pose key must both agree.
    key = pose_identity(view["pose"])[0]
    if (set(view) != {"protein_sha256", "selection", "pose"}
            or not protein.startswith("HEADER") or not candidate.get("sid")
            or protein.splitlines()[0][62:66].strip().upper() != candidate["sid"].upper()
            or not key or key != pose_identity(representative)[0]
            or key.split("-")[0] != cid.split("-")[0]):
        raise ValueError("이전 비교 포즈의 구조 또는 화합물을 확인할 수 없습니다.")
    return True


def checked_pose(metrics, source, pose, cid, pocket, energy=None):
    validate_pose(metrics, source, pose, cid, pocket, energy)
    return first_pose_sdf(pose)


def views_path(folder, cid):
    # Legacy IDs can be shorter than an InChIKey. Permit only a single safe stem.
    if (not isinstance(cid, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", cid)
            or re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])", cid)):
        raise ValueError("화합물 ID를 확인하세요.")
    path = folder / (cid + ".views.json")
    if path.is_symlink():
        raise ValueError("포즈 경로를 확인하세요.")
    return path


def saved_protein(folder, site):
    if site:
        key = site["protein_sha256"]
        if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
            raise ValueError("수용체 파일 ID를 확인하세요.")
        path = folder / (key + ".pdb")
    else:
        key = json.loads((folder / "site.json").read_text()).get("protein_sha256")
        path = folder / "structure.pdb"
    if path.is_symlink():
        raise ValueError("수용체 경로를 확인하세요.")
    data = path.read_bytes()
    if key and hashlib.sha256(data).hexdigest() != key:
        raise ValueError("저장된 수용체의 해시가 일치하지 않습니다.")
    return data.decode()


def store_protein(folder, protein):
    key = hashlib.sha256(protein).hexdigest()
    path = folder / (key + ".pdb")
    if not path.exists():
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(protein)
        tmp.replace(path)
    return key


def store_representative(folder, work, manifest, cid):
    path = views_path(folder, cid)
    winner = manifest["pocket"]
    comparison = manifest["comparison"]
    key = store_protein(folder, (work / "structure.pdb").read_bytes())
    if comparison["top"][1:]:
        views = {}
        for candidate in comparison["top"][1:]:
            pid = candidate["id"]
            v = read_candidate(work, manifest["accession"], candidate)
            views[str(pid)] = {
                "job": folder.name, "sid": candidate.get("sid"), "cid": cid, "pocket": pid,
                "pose_sha256": hashlib.sha256(v["pose"].encode()).hexdigest(),
                "protein_sha256": store_protein(folder, v["structure"].encode()),
                "selection": v["selection"],
                "pose": v["pose"],
            }
            candidate["archive_sha256"] = archive_digest(views[str(pid)])
        with NamedTemporaryFile("w", dir=folder, delete=False) as stream:
            json.dump(views, stream)
        Path(stream.name).replace(path)
    return {
        "cid": cid,
        "structure": winner["sid"].upper(),
        "kind": winner["kind"],
        "pocket": winner["id"],
        "method": winner["method"],
        "label": winner["label"],
        "compared": comparison["completed"],
        "candidates": comparison["top"],
        "protein_sha256": key,
        "selection": manifest["geometry"]["selection"],
    }


def cache_key(context, smiles):
    return hashlib.sha256(json.dumps(["cache-v2", context, smiles]).encode()).hexdigest()


def _cached(key, cid, req, site, pdb, geo, row):
    with database() as db:
        saved = db.execute(
            "SELECT status,energy,detail,metrics,pose FROM cached WHERE context=? AND cid=?",
            (key, cid),
        ).fetchone()
    if not saved or saved["status"] == "failed":
        return None
    if saved["status"] != "accepted":
        if saved["status"] == "excluded" and saved["energy"] is None and not saved["pose"]:
            return tuple(saved)
        return None
    try:
        fields = json.loads(saved["metrics"] or "{}")
        if req.get("execution") and not bound_metrics(fields):
            return None
        pose, val = saved["pose"], saved["energy"]
        validate_representative(req, fields, cid, val)
        validate_pose(fields, None, pose, cid, req["pocket"], val)
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if "removed_overlap" not in fields:
        fields["removed_overlap"] = overlap_names(site[5], pdbqt_xyz(pose.splitlines()))
    if fields.get("pose_sha256") == hashlib.sha256(pose.encode()).hexdigest():
        ctx = describe(pdb, geo["selection"], row, pose)
        fields.update(context_review=ctx["review"], context_summary=ctx["summary"])
    return "accepted", val, saved["detail"], json.dumps(fields), pose


def _accepted(task, req, manifest, representative, fixed=None):
    if manifest.get("accession", req["accession"]) != req["accession"]:
        raise ValueError("도킹 결과의 표적이 요청과 다릅니다.")
    if fixed:
        expected, actual = fixed[2], manifest["pocket"]
        if any(expected.get(k) != actual.get(k) for k in ("id", "sid", "kind")):
            raise ValueError("도킹 결과의 구조 또는 포켓이 요청과 다릅니다.")
    work = task.folder
    report = contact_report(work)
    energies = manifest["energies"]
    metrics = dict(
        **pose_dispersion(work / "poses.pdbqt", len(energies)),
        removed_overlap=manifest["quality"]["removed_overlap"],
        poses=len(energies), contacts=len(report["residues"]), clashes=report["clash_pairs"],
        polar=len(report["polar_pairs"]), min_A=report["min_distance_A"],
    )
    if representative is not None:
        metrics["representative"] = representative
    pose = (work / "poses.pdbqt").read_text().split("ENDMDL", 1)[0]
    ctx = manifest.get("receptor_context")
    if not ctx:
        pdb, geo, row = fixed or ((work / "structure.pdb").read_text(), manifest["geometry"], manifest["pocket"])
        ctx = describe(pdb, geo["selection"], row, pose)
    metrics.update(accession=req["accession"], cid=task.cid, pocket=manifest["pocket"]["id"],
                   pose_sha256=hashlib.sha256(pose.encode()).hexdigest(),
                   context_review=ctx["review"], context_summary=ctx["summary"])
    expected = validate_representative(req, metrics, task.cid, energies[0])
    validate_pose(metrics, representative, pose, task.cid, expected, energies[0])
    return "accepted", energies[0], "", json.dumps(metrics), pose


def bound_metrics(fields):
    return isinstance(fields, dict) and all(
        key in fields for key in ("pose_sha256", "accession", "cid", "pocket")
    )


def check_outcomes(req, items, rows):
    allowed = items[:req["budget"]] if req["strategy"] == "diverse" else items
    ids = {item["id"] for item in allowed}
    if (not ids or len(ids) != len(allowed) or len({row["cid"] for row in rows}) != len(rows)
            or any(row["cid"] not in ids for row in rows)):
        raise ValueError("저장된 결과와 선택한 패널의 화합물이 다릅니다.")
    if req["strategy"] != "full" and len(rows) > req["budget"]:
        raise ValueError("저장된 결과가 탐색할 화합물 수를 초과합니다.")
    for row in rows:
        if row["status"] == "accepted":
            fields = json.loads(row.get("metrics") or "{}")
            if not isinstance(fields, dict) or (req.get("execution") and not bound_metrics(fields)):
                raise ValueError("저장된 대표 포즈의 식별 정보가 누락되었습니다.")
            pocket = validate_representative(req, fields, row["cid"], row["energy"])
            pose = row.get("pose")
            if req.get("execution") or "pose_sha256" in fields or (pose and "REMARK VINA RESULT:" in pose):
                validate_pose(fields, fields.get("representative"), pose, row["cid"], pocket, row["energy"])
        elif row["status"] not in ("failed", "excluded") or row["energy"] is not None or row.get("pose"):
            raise ValueError("저장된 처리 상태와 점수 또는 포즈가 일치하지 않습니다.")


def _run(job):
    try:
        with database() as db:
            if not db.execute(
                "UPDATE runs SET status='running',step='도킹 준비',validation=NULL WHERE id=? AND status='queued'",
                (job,),
            ).rowcount:
                return
            runtime = parallel.Runtime(db, job)
        req = json.loads(getjob(job)["request"])
        parallel.check(req)
        pocket_policy.check(req, panel=True)
        if req.get("engine") and req["engine"] != engine_signature(req.get("cpu")):
            raise ValueError("접수 시점과 계산 환경이 달라졌습니다. 새 실행을 시작하세요.")
        items = members(req)
        if len({r["id"] for r in items}) != len(items):
            raise ValueError("패널 화합물 ID가 중복되었습니다.")
        budget = min(len(items), req["budget"])
        checkpoint = done_rows(job, with_pose=True)
        check_outcomes(req, items, checkpoint)
        folder = RUNS / job
        folder.mkdir(exist_ok=True)
        automatic = req.get("pocket") is None
        if automatic:
            candidate_rows = candidates(req["accession"])
            if not candidate_rows:
                raise ValueError("표적의 구조·포켓 후보가 없습니다.")
            if all(preflight.reason(row) for row in candidate_rows):
                raise ValueError("사전 검사를 통과한 포켓이 없어 패널 도킹을 시작하지 않았습니다.")
            context = hashlib.sha256(
                json.dumps(
                    [
                        "auto",
                        engine_signature(req.get("cpu")),
                        req["accession"],
                        candidate_rows,
                        req["padding"],
                        req["exhaustiveness"],
                    ],
                    sort_keys=True,
                ).encode()
            ).hexdigest()
            bind_context(job, context)
        else:
            context, (row, site, geo, pdb, size, present, prepared) = prepare_fixed_run(
                job, req, folder
            )
            if not all((folder / name).is_file() for name in ("receptor.pdbqt", "structure.pdb")):
                raise ValueError("저장된 수용체 또는 구조 파일이 없습니다. 새 실행을 시작하세요.")
        adaptive = req["strategy"] == "hierarchy"
        # A hierarchy replays earlier decisions, including failed observations.
        # Fixed sequences can retry failures without changing the sample.
        prior = {
            r["cid"]: r["energy"] for r in checkpoint
            if adaptive or r["status"] != "failed"
        }
        del checkpoint
        visited = set()
        conflicts = quarantine()
        policy = hierarchy_plan(items, budget) if adaptive else None
        sequence = iter(items if req["strategy"] == "full" else items[:budget])
        val = None
        workers = parallel.width(req)

        def publish(db, step=None):
            runtime.save(db)
            if step is None:
                n = len(runtime.active)
                step = f"화합물 {n}종 동시 처리 중" if n > 1 else ("화합물 1종 처리 중" if n else "다음 화합물 준비")
            db.execute("UPDATE runs SET step=?,updated=? WHERE id=?", (step, time.time(), job))

        def phase(task, label, step):
            task.phase = label
            with database() as db:
                publish(db, step if workers == 1 else None)

        def start(task, pool):
            r, cid, work = task.row, task.cid, task.folder
            if any(quarantined(o, conflicts) for o in r["offers"]):
                return "excluded", None, "공급 구조 격리", None, None
            if not automatic:
                key = cache_key(context, r["smiles"])
                saved = _cached(key, cid, req, site, pdb, geo, row)
                if saved:
                    task.stage += " · 캐시"
                    return saved
                task.cache_key = key
                for name in ("receptor.pdbqt", "structure.pdb"):
                    shutil.copyfile(folder / name, work / name)

            diameter = prepare_ligand({"format": "smiles", "ligand": r["smiles"]}, work)
            if automatic:
                def progress(step, **kwargs):
                    transition(job, "running", r["name"] + " · " + step)

                manifest = screen(work, {**req, "mode": "auto"}, diameter,
                                  candidate_rows=candidate_rows, batch_progress=progress)
                representative = store_representative(folder, work, manifest, cid)
                return _accepted(task, req, manifest, representative)
            task.log_start = time.time()
            phase(task, "Vina 도킹 중", f"{r['name']} · {row['sid'].upper()} · {row['method']} {row['label']} · Vina 도킹 중")
            return pool.submit(dock_site, work, req, row, geo, diameter, present, pdb, fixed_size=size)

        def handle(task, pool, done=None):
            nonlocal val
            try:
                if done is None:
                    result = start(task, pool)
                    if isinstance(result, Future):
                        pending[result] = task
                        return
                else:
                    manifest = done.result()
                    phase(task, "포즈 검사", task.row["name"] + " · 도킹 포즈 접촉 검사")
                    select_poses(task.folder, manifest, site, prepared)
                    result = _accepted(task, req, manifest, None, (pdb, geo, row))
            except Excluded as exc:
                result = ("excluded", None, str(exc), None, None)
            except (ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                result = ("failed", None, str(exc)[:600], None, None)
            status, val, detail, metrics, pose = result
            with database() as db:
                # Replace a failure only within the same transaction as its new result.
                db.execute("DELETE FROM outcomes WHERE job=? AND cid=? AND status='failed'", (job, task.cid))
                db.execute("INSERT INTO outcomes VALUES(?,?,?,?,?,?,?,?,?)",
                           (job, task.cid, task.stage, *result, time.monotonic() - task.started))
                if task.cache_key and status != "failed":
                    db.execute("INSERT OR REPLACE INTO cached VALUES(?,?,?,?,?,?,?)",
                               (task.cache_key, task.cid, *result))
                del runtime.active[task.cid]
                publish(db)
            prior[task.cid] = val
            # A Windows progress reader can still hold the just-finished log.
            for retry in range(4):
                try:
                    shutil.rmtree(task.folder)
                    break
                except PermissionError:
                    if retry == 3:
                        raise
                    time.sleep(0.05)

        pending = {}
        exhausted = stopped = False
        try:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="vina") as pool:
                while True:
                    # Never prequeue an entire panel. Drain completions before refilling slots.
                    for future in list(pending):
                        if future.done():
                            handle(pending.pop(future), pool, future)
                    if not exhausted and not stopped:
                        stopped = bool(getjob(job)["stop"])
                    if not exhausted and not stopped and len(pending) < workers:
                        if not pending or len(pending) < parallel.memory_slots():
                            try:
                                if adaptive:
                                    r, stage = policy.send(val)
                                else:
                                    r = next(sequence)
                                    stage = "전수 도킹" if req["strategy"] == "full" else "다양성 표본 도킹"
                            except StopIteration:
                                exhausted = True
                                continue
                            cid = r["id"]
                            visited.add(cid)
                            if cid in prior:
                                val = prior[cid]
                                continue
                            task = parallel.Attempt(r, stage, Path(mkdtemp(dir=folder)))
                            runtime.active[cid] = task
                            phase(task, "구조 준비", r["name"] + " · 리간드 3D 구조 준비")
                            handle(task, pool)
                            continue
                    if not pending:
                        break
                    wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
        finally:
            for task in runtime.active.values():
                shutil.rmtree(task.folder, ignore_errors=True)
            runtime.active.clear()
            with database() as db:
                runtime.save(db)
        if stopped and len(prior) < (budget if req["strategy"] != "full" else len(items)):
            transition(job, "paused", "일시 중단 · 완료된 화합물 보관")
            return
        target = len(items) if req["strategy"] == "full" else budget
        if len(prior) != target or (not stopped and visited != prior.keys()):
            raise ValueError("저장된 결과와 탐색 순서가 다릅니다. 새 실행을 시작하세요.")
        completed = done_rows(job)
        if completed and all(r["status"] == "failed" for r in completed):
            hint = "계층 탐색은 새로 실행하세요. " if adaptive else ""
            raise ValueError("모든 화합물 계산에 실패했습니다. " + hint + (completed[0]["detail"] or "실행 기록을 확인하세요."))
        transition(job, "running", "패널 결과 정리 중")
        validation = (
            replay(items, prior, replay_times(req, completed))
            if req["strategy"] == "full" and len(prior) == len(items)
            else None
        )
        with database() as db:
            db.execute(
                "UPDATE runs SET validation=?,status='complete',stop=0,step='계산 완료',updated=? WHERE id=?",
                (json.dumps(validation), time.time(), job),
            )
    except Exception as exc:  # noqa: BLE001 - record terminal state at the worker boundary
        transition(job, "failed", str(exc)[:700])


def validated(req):
    accs = set()
    match = False
    with database() as db:
        for r in db.execute(
            "SELECT request,validation FROM runs WHERE status='complete' AND validation IS NOT NULL"
        ):
            v = json.loads(r["validation"])
            p = json.loads(r["request"])
            if (
                reportable_replay(v)
                and v.get("passed") is True
                and all(row["recall"] >= 0.8 for row in v["runs"])
                and (p.get("pocket") is None) == (req.get("pocket") is None)
                and p.get("cpu", 2) == req.get("cpu", 2)
                and p["strategy"] == "full"
                and p["size"] == 500
                and p.get("route") == req.get("route")
                and p.get("group") is None
                and all(
                    req[k] == p[k]
                    for k in (
                        "version",
                        "category",
                        "profile",
                        "exhaustiveness",
                        "padding",
                    )
                )
            ):
                accs.add(p["accession"])
                match |= (
                    p["accession"] == req["accession"] and p["pocket"] == req["pocket"]
                )
    return match and len(accs) >= 3


def current_vina_percent(folder, automatic, started):
    # In multi-pocket runs the outer directory keeps a copy of the winning pose's log.
    pattern = "tmp*/tmp*/vina.log" if automatic else "tmp*/vina.log"
    for log in folder.glob(pattern):
        percent = vina_percent(log, since=started)
        if percent is not None:
            return percent
    return None


def comparable_times(db, req, exclude_job=""):
    """Recent uncached docking times for the same target and search settings."""
    rows = db.execute(
        """SELECT CASE WHEN coalesce(json_extract(r.request,'$.execution.workers'),1)>1
             THEN t.elapsed * 1.0 / count(*) ELSE o.seconds END AS seconds
           FROM outcomes o JOIN runs r ON r.id=o.job LEFT JOIN panel_runtime t ON t.job=o.job
           WHERE r.id!=?
             AND json_valid(r.request) AND json_extract(r.request,'$.accession')=?
             AND json_extract(r.request,'$.pocket') IS ?
             AND json_extract(r.request,'$.exhaustiveness')=?
             AND coalesce(json_extract(r.request,'$.padding'),4)=?
             AND coalesce(json_extract(r.request,'$.cpu'),2)=?
             AND coalesce(json_extract(r.request,'$.execution.workers'),1)=?
           GROUP BY r.id, CASE WHEN coalesce(json_extract(r.request,'$.execution.workers'),1)=1
                               THEN o.rowid ELSE 0 END
           HAVING count(*)=count(CASE WHEN o.stage NOT LIKE '%캐시%' AND o.status!='failed'
                      AND typeof(o.seconds) IN ('integer','real') AND o.seconds>0 THEN 1 END)
              AND max(o.status='accepted')=1
              AND (coalesce(json_extract(r.request,'$.execution.workers'),1)=1
                   OR (r.status='complete' AND t.elapsed>0))
           ORDER BY r.created DESC, max(o.rowid) DESC LIMIT 200""",
        (
            exclude_job,
            req["accession"],
            req.get("pocket"),
            req["exhaustiveness"],
            req.get("padding", 4),
            req.get("cpu", 2),
            parallel.width(req),
        ),
    )
    return [r["seconds"] for r in rows if r["seconds"] and math.isfinite(r["seconds"])]


def panel_eta(db, run, req, outcomes, remaining):
    """Estimate remaining work from timed outcomes and the current compound's age."""
    if (
        run["status"] != "running"
        or run["stop"]
        or remaining <= 0
        or run["step"] == "패널 결과 정리 중"
    ):
        return None
    samples = [
        r["seconds"] for r in outcomes
        if isinstance(r["seconds"], (int, float)) and r["seconds"] > 0
        and math.isfinite(r["seconds"]) and "캐시" not in (r["stage"] or "")
    ]
    if parallel.width(req) > 1:
        elapsed, active = parallel.stats(db, run["id"], True)
        if len(samples) >= max(3, parallel.width(req)) and elapsed:
            per_item = elapsed / len(samples)
            source = "run"
        else:
            samples = comparable_times(db, req, run["id"])
            if len(samples) < 3:
                return {"state": "measuring"}
            per_item, source = fmean(samples), "history"
        # Use elapsed throughput, not the sum of overlapping ligand durations.
        return {"state": "estimated", "finish_at": time.time() + per_item * remaining,
                "source": source, "samples": len(samples),
                "unit": "panel" if source == "history" else "compound"}
    source = "run"
    if not samples:
        history = comparable_times(db, req, run["id"])
        if len(history) >= 3:
            samples = history
            source = "history"
    if not samples:
        return {"state": "measuring"}

    stamp = db.execute(
        "SELECT checkpoint FROM run_timing WHERE job=?", (run["id"],)
    ).fetchone()
    now = time.time()
    checkpoint = min(stamp["checkpoint"], now) if stamp else now
    age = now - checkpoint
    # For the current compound only, use observations that lasted at least this long.
    longer = [seconds for seconds in samples if seconds > age]
    later_seconds = (remaining - 1) * fmean(samples)
    if not longer:
        return {
            "state": "overrun",
            "later_count": remaining - 1,
            "later_seconds": later_seconds,
        }
    finish = checkpoint + fmean(longer) + later_seconds
    return {
        "state": "estimated",
        "finish_at": finish,
        "source": source,
        "samples": len(samples),
    }


def panel_progress(db, run, req):
    total = len(members(req))
    target = total if req["strategy"] == "full" else min(total, req["budget"])
    outcomes = db.execute(
        "SELECT status,stage,seconds FROM outcomes WHERE job=?", (run["id"],)
    ).fetchall()
    processed = len(outcomes)
    counts = Counter(r["status"] for r in outcomes)
    elapsed, active = parallel.stats(db, run["id"], run["status"] == "running")
    for item in active:
        directory = item.pop("path")
        since = item.pop("since")
        item["vina_percent"] = None
        if since and item["phase"] == "Vina 도킹 중" and re.fullmatch(r"tmp[a-zA-Z0-9_-]+", directory):
            item["vina_percent"] = vina_percent(RUNS / run["id"] / directory / "vina.log", since=since)
    return {
        "execution": req.get("execution"),
        "active_compounds": active,
        "elapsed_seconds": elapsed,
        "total": total,
        "target": target,
        "processed": processed,
        "retrying": (run["status"] in ("running", "queued") and req["strategy"] != "hierarchy"
                     and counts["failed"] > 0 and processed == target and run["step"] != "패널 결과 정리 중"),
        "accepted": counts["accepted"],
        "failed": counts["failed"],
        "excluded": counts["excluded"],
        "eta": panel_eta(db, run, req, outcomes, target - processed),
    }


def needs_restart(req, failed, target):
    return req["strategy"] == "hierarchy" and failed > 0 and failed == target


def activity_binding(run):
    # Reused job ids may have new outcomes after retrying individual compounds.
    values = [run["id"], run["request"], run["context"], run["updated"]]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def cached_activity(run):
    if run["status"] != "complete":
        return {}
    try:
        saved = json.loads((RUNS / run["id"] / "activity.json").read_bytes())
    except (OSError, ValueError):
        return {}
    if not isinstance(saved, dict) or saved.get("binding") != activity_binding(run):
        return {}
    return saved


def summary(job):
    with database() as db:
        # Read the outcome count and its timing checkpoint together.
        db.execute("BEGIN")
        data = db.execute("SELECT * FROM runs WHERE id=?", (job,)).fetchone()
        if data is None:
            raise KeyError(job)
        req = json.loads(data["request"])
        progress = panel_progress(db, data, req)
    docking_progress = {}
    if parallel.width(req) == 1 and data["status"] == "running" and data["step"].endswith(" · Vina 도킹 중"):
        percent = current_vina_percent(
            RUNS / job, req.get("pocket") is None, data["updated"]
        )
        # The worker may have switched to another pocket while the log was being read.
        if percent is not None and getjob(job)["updated"] == data["updated"]:
            docking_progress["vina_percent"] = percent
    validation = json.loads(data["validation"] or "null")
    activity = cached_activity(data)
    return {
        **docking_progress,
        **progress,
        "activity": {k: v for k, v in activity.items() if k not in ("records", "binding")},
        "can_retry": data["status"] == "complete" and progress["failed"] > 0 and req["strategy"] != "hierarchy",
        "restart_required": needs_restart(req, progress["failed"], progress["target"]),
        "id": job,
        "request": req,
        "property_reference": property_reference(req["version"]),
        "status": data["status"],
        "step": data["step"],
        "stop": bool(data["stop"]),
        "validation": validation,
        "show_replay": reportable_replay(validation),
        "created": data["created"],
    }


@lru_cache(maxsize=6000)
def pose_identity(pose):
    if not pose:
        return None, None
    try:
        mol = Chem.MolFromMolBlock(first_pose_sdf(pose))
        if mol is not None:
            return Chem.MolToInchiKey(mol), Chem.MolToSmiles(mol)
    except (ValueError, RuntimeError):
        pass
    return None, None


def fixed_metadata(job, req):
    if not req.get("pocket"):
        return {}
    try:
        meta = json.loads((RUNS / job / "site.json").read_text())
    except (ValueError, OSError):
        meta = {}
    check_fixed_site(req, meta)
    if meta.get("pocket", {}).get("id") == req["pocket"]:
        return meta["pocket"]
    fallback = {"id": req["pocket"], "sid": meta.get("structure")}
    try:
        row = site_row(req["accession"], req["pocket"])
    except (ValueError, sqlite3.Error):
        return fallback
    if meta.get("structure") and row["sid"].lower() != meta["structure"].lower():
        raise ValueError("저장된 구조와 지정된 포켓이 다릅니다.")
    return {k: row[k] for k in ("id", "sid", "method", "label", "kind")}


def quarantine():
    path = DIR / "current"
    return snapshot(path.read_text().strip()).get("quarantine", {}) if path.exists() else {}


@lru_cache(maxsize=10000)
def heavy_atom_count(smiles):
    mol = Chem.MolFromSmiles(smiles)
    return (mol.GetNumHeavyAtoms() or None) if mol is not None else None


def score_context(rows):
    """Compare representative scores within this run before pagination or filtering."""
    groups = {}
    for row in rows:
        row.update(heavy_atoms=heavy_atom_count(row["input_smiles"]), vina_le=None,
                   site_n=None, site_mean=None, site_sd=None, site_z=None)
        energy = row["energy"]
        if (row.get("status") != "accepted" or row["tier"] != "matched"
                or energy is None or not math.isfinite(energy)):
            continue
        if row["heavy_atoms"]:
            row["vina_le"] = round(-energy / row["heavy_atoms"], 3)
        if row["result_structure"] and row["result_pocket"]:
            key = (row["result_structure"].upper(), row["result_pocket"])
            groups.setdefault(key, []).append(row)
    for group in groups.values():
        scores = [row["energy"] for row in group]
        mean, sd = fmean(scores), pstdev(scores)
        for row in group:
            row.update(site_n=len(group), site_mean=round(mean, 4), site_sd=round(sd, 4),
                       site_z=round((mean - row["energy"]) / sd, 3) if sd else None)


def pose_context(protein, selection, pose, metrics, site, metadata):
    """Only annotate archived poses that can be tied to both original files."""
    verified = (site or metadata).get("protein_sha256") and (
        (site or {}).get("pose_sha256") or metrics.get("pose_sha256"))
    if site and "pocket" not in site:
        return describe(None, None, {})
    row = metadata.get("pocket", {})
    if site:
        row = next((c for c in metadata.get("candidates", []) if c["id"] == site["pocket"]), None)
        if row is None:
            row = {"id": site["pocket"], "sid": site.get("structure"), "kind": site.get("kind"),
                   "method": site.get("method"), "label": site.get("label")}
    return describe(protein if verified else None, selection, row, pose)


def result_rows(job, *, annotate=False):
    req = json.loads(getjob(job)["request"])
    panel_items = members(req)
    results = done_rows(job, with_pose=True)
    check_outcomes(req, panel_items, results)
    items = {r["id"]: r for r in panel_items}
    # Use the original panel's frozen exclusion reasons, never the current catalog.
    standard = {}
    if req.get("profile") == "loose":
        args = (req["version"], req["category"], "standard")
        if req.get("route"):
            args += (req["route"],)
        standard = {item["id"]: reasons for item, reasons in panel(*args)[1]}
    version = req["version"]
    reference = property_reference(version)
    supplement = compound_index(reference) if reference and reference != version else {}
    fixed = fixed_metadata(job, req)
    directory = RUNS / job
    fixed_meta = {}
    if annotate and fixed:
        try:
            fixed_meta = json.loads((directory / "site.json").read_text())
        except (OSError, ValueError):
            pass

    @lru_cache(maxsize=6)
    def archived_protein(key):
        return saved_protein(directory, {"protein_sha256": key} if key else None)

    conflicts = quarantine()
    current_file = DIR / "current"
    current = current_file.read_text().strip() if current_file.exists() else version
    source_index = compound_index(current) if current != version else {}
    ranks = Counter()
    pockets = Counter()
    processed = {r["cid"] for r in results}
    for cid in items:
        if cid not in processed:
            results.append(
                {
                    "cid": cid,
                    "status": "unsearched",
                    "stage": "",
                    "energy": None,
                    "detail": "",
                    "metrics": None,
                }
            )
    for result in results:
        r = items[result["cid"]]
        annotated = supplement.get(result["cid"], r)
        if annotated["smiles"] != r["smiles"]:
            annotated = r
        tox = dict(r["tox"])
        if "clinical_failure" in annotated["tox"]:
            tox["clinical_failure"] = annotated["tox"]["clinical_failure"]
        offers = products(r, conflicts)
        offer = offers[0]
        water_version = version
        source_row = source_index.get(result["cid"])
        if source_row and source_row["smiles"] == r["smiles"] and not offer.get("observations"):
            for product in source_row.get("offers", []):
                if (product.get("vendor") == offer.get("vendor") and product.get("sku") == offer.get("sku") and product.get("observations")
                        and product["smiles"] == offer.get("smiles")):
                    offer = {**offer, "water": product["water"], "observations": product["observations"]}
                    water_version = current
                    break
        stereo = annotation(version, r)
        pose = result.pop("pose", None)
        key, smiles = pose_identity(pose)
        flags = []
        isolated = any(quarantined(o, conflicts) for o in r["offers"])
        if isolated:
            flags.append("공급 구조 충돌 또는 원본 미확인 · 격리")
        if stereo.get("unassigned") or r.get("unspecified"):
            flags.append("입체정보 미지정")
        if result.get("status") == "accepted":
            if not key:
                flags.append("포즈 구조 확인 불가")
            elif key != r["id"]:
                flags.append("포즈 식별자 차이")
        if stereo.get("unassigned") is None:
            flags.append("입체 검토 미완료")
        tier = "review" if flags else "matched" if key else "unscored"
        rank = None
        if isolated:
            tier = "quarantined"
        offers[0] = offer
        metrics = json.loads(result.get("metrics") or "{}") or {}
        # The configured pocket is an input even when no pose passed quality review.
        # Only a passing pose has a representative structure and pocket.
        accepted = result.get("status") == "accepted"
        # This is pose context, not an identity mismatch. Leave ranking intact.
        if accepted and metrics.get("context_review") and metrics.get("context_summary"):
            flags.append("대표 포즈 · " + metrics["context_summary"])
        elif accepted and "context_review" not in metrics and metrics.get("removed_overlap"):
            flags.append("대표 포즈와 겹치는 제거 성분 · " + metrics["removed_overlap"])
        site = (metrics.get("representative") or {}) if accepted else {}
        common = fixed if accepted else {}
        pocket = common.get("id") or site.get("pocket")
        if annotate and accepted and pose:
            try:
                meta = site or fixed_meta
                if meta.get("protein_sha256") and metrics.get("pose_sha256"):
                    if (site and site.get("cid") != result["cid"]) or (not site and
                            fixed_meta.get("pocket", {}).get("id") != req["pocket"]):
                        raise ValueError("저장된 포켓 또는 화합물이 다릅니다.")
                    if hashlib.sha256(pose.encode()).hexdigest() != metrics["pose_sha256"]:
                        raise ValueError("저장된 포즈 해시가 다릅니다.")
                    protein = archived_protein(site.get("protein_sha256"))
                    result["receptor_context"] = pose_context(
                        protein, (site or fixed_meta["geometry"])["selection"], pose, metrics,
                        site, meta)
            except (ValueError, OSError, KeyError, TypeError):
                result["receptor_context"] = None
        structure = site.get("structure") or common.get("sid")
        group = (structure, pocket)
        if accepted and not isolated and pocket:
            ranks[group, tier] += 1
            rank = ranks[group, tier]
            pockets[group] += 1
        result.update(
            result_pocket=pocket,
            result_structure=structure,
            result_method=site.get("method") or common.get("method"),
            result_label=site.get("label") or common.get("label"),
            compared_candidates=site.get("compared"),
            view_note="대표 포즈만 저장됨" if site.get("compared", 0) > 1 and not site.get("candidates") else "",
            products=offers, pocket_rank=pockets[group] if rank else None,
            stereo=stereo, tier=tier, tier_rank=rank, warnings=flags,
            standard_exclusions=standard.get(r["id"], []),
            input_smiles=r["smiles"], pose_key=key, pose_smiles=smiles,
            interference=r.get("interference"), fixed=fixed,
            name=r["name"],
            **pocket_policy.fields(req),
            group=r["group"],
            scaffold=r["scaffold"],
            offer=offer, water_version=water_version,
            sa=r["sa"],
            logS=r["logS"],
            tox=tox,
            assessment=r.get("assessment"), predictions=r.get("predictions", {}),
            model_version=r.get("model_version"), dilirank=r.get("dilirank", []),
            human_use=r.get("human_use", []), tox_rank=None,
            ro5=r["ro5"],
            qed=annotated.get("qed"),
            solubility_uM=float(f"{10 ** (r['logS'] + 6):.3g}"),
            pharm_group=annotated.get("pharm_group"),
            pharm_bits=annotated.get("pharm_bits"),
            property_version=version if annotated is r else reference,
        )
    score_context(results)
    toxicity_ranks(results)
    return results


def toxicity_ranks(rows):
    # Independent ranks per physical pocket and structure-review tier. Never
    # change the original Vina order, including for older saved releases.
    ranks = Counter()
    eligible = (r for r in rows if r.get("assessment") and r["tier_rank"] and r["result_pocket"])
    for row in sorted(eligible, key=lambda r: (priority(r), r["energy"], r["cid"])):
        key = row["result_structure"], row["result_pocket"], row["tier"]
        ranks[key] += 1
        row["tox_rank"] = ranks[key]


def csv_result(job):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        [
            "compound_id",
            "name",
            "status",
            "stage",
            "group",
            "scaffold",
            "vina_kcal_mol",
            "metrics",
            "SA",
            "logS",
            "tox_evidence",
            "vendor",
            "SKU",
            "stock_as_of",
            "item_url",
            "as_sold_smiles",
            "stock_evidence",
            "detail",
            "representative_structure",
            "representative_pocket_id",
            "representative_method",
            "representative_label",
            "compared_candidates",
            "QED",
            "Lipinski_violations",
            "predicted_solubility_uM",
            "pharmacophore_group",
            "pharmacophore_pattern_count",
            "vendor_water_mM_as_reported",
            "property_release",
            "stereo_review",
            "unassigned_stereo_count",
            "chembl36_exact_key",
            "input_smiles", "pose_inchikey", "pose_smiles", "structure_tier",
            "tier_rank", "warnings", "PAINS", "water_observations", "water_release", "pocket_rank", "product_review", "view_note",
            "heavy_atoms", "vina_le", "site_n", "site_mean", "site_sd", "site_z", "standard_exclusions",
            "configured_structure", "configured_pocket_id", "configured_method", "configured_label",
            "context_summary", "reference_ligand", "overlap_components",
            "route", "tox_grade", "tox_rank", "tox_assessment", "model_version", "predictions",
            "DILIrank_name_matches", "human_use", "stock_recheck", "purity", "pack", "price",
            "quality_policy", "quality_version",
        ]
    )
    for r in result_rows(job, annotate=True):
        offer = r["offer"]
        writer.writerow(map(csv_cell,
            [
                r[k]
                for k in (
                    "cid",
                    "name",
                    "status",
                    "stage",
                    "group",
                    "scaffold",
                    "energy",
                    "metrics",
                    "sa",
                    "logS",
                )
            ]
            + [
                json.dumps(r["tox"]),
                offer["vendor"],
                offer["sku"],
                offer["checked"],
                offer["url"],
                offer["smiles"],
                offer["evidence"],
                r["detail"],
                r["result_structure"],
                r["result_pocket"],
                r["result_method"],
                r["result_label"],
                r["compared_candidates"],
                r["qed"],
                r["ro5"],
                r["solubility_uM"],
                r["pharm_group"],
                r["pharm_bits"],
                offer.get("water"),
                r["property_version"],
                r["stereo"]["status"],
                r["stereo"].get("unassigned"),
                r["stereo"].get("chembl"),
                r["input_smiles"], r["pose_key"], r["pose_smiles"], r["tier"],
                r["tier_rank"], " / ".join(r["warnings"]), json.dumps(r["interference"]),
                json.dumps(offer.get("observations"), ensure_ascii=False), r["water_version"], r["pocket_rank"], offer["review"], r["view_note"],
                r["heavy_atoms"], r["vina_le"], r["site_n"], r["site_mean"], r["site_sd"], r["site_z"],
                " / ".join(r["standard_exclusions"]),
                r["fixed"].get("sid"), r["fixed"].get("id"), r["fixed"].get("method"), r["fixed"].get("label"),
                *context_columns(r.get("receptor_context")),
                (r.get("assessment") or {}).get("route"), (r.get("assessment") or {}).get("grade"),
                r.get("tox_rank"), json.dumps(r.get("assessment"), ensure_ascii=False), r.get("model_version"),
                json.dumps(r.get("predictions")), json.dumps(r.get("dilirank")), json.dumps(r.get("human_use"), ensure_ascii=False),
                offer.get("stale"), offer.get("purity"), offer.get("pack"), offer.get("price"),
                r.get("quality_policy"), r.get("quality_version"),
            ]
        ))
    return "\ufeff" + out.getvalue()
