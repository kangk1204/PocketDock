"""Compare actual Vina runs for one ligand and preserve its best completed pose."""

import csv
import hashlib
import re
import json
import shutil
import subprocess
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import gemmi
import requests

import pocket_policy
from catalog import connect
from interactions import contact_report
from docking import dock_site, finish, prepare_receptor, state
from pose_rmsd import pose_dispersion
from quality import (
    Excluded,
    catalog_check,
    inspect_site,
    prepared_environment,
    select_poses,
)
from structures import coordinates, site_geometry
from receptor_context import describe, columns

QUICK_SUCCESSES = 3
QUICK_TRIES = 48
QUALITY_BATCH = 6
COLUMNS = [
    "kind",
    "sid",
    "id",
    "method",
    "label",
    "score",
    "status",
    "stage", "quality_policy", "quality_version",
    "experimental_method",
    "resolution",
    "rfree",
    "mean_plddt",
    "source_pose",
    "target_contacts",
    "pocket_contact_fraction",
    "vina_kcal_mol",
    "pose_rmsd_median_A",
    "pose_rmsd_n",
    "pose_rmsd_status",
    "detail",
    "removed_overlap", "context_summary", "reference_ligand", "overlap_components",
]
RECEPTOR_FILES = ["structure.pdb", "protein.pdb", "receptor.pdbqt", "receptor.log"]
POSE_FILES = ["poses_raw.pdbqt", "poses.pdbqt", "vina.conf", "vina.log"]


def csv_cell(value):
    """Escape formula-like text without changing numbers, zero or missing values."""
    if isinstance(value, str):
        text = value.lstrip(" \ufeff\u00a0")
        if text.startswith(("\t", "\r", "\n", "=", "+", "-", "@", "＝", "＋", "－", "＠")):
            return "'" + value
    return value


def candidates(accession):
    with closing(connect()) as db:
        return [
            dict(r)
            for r in db.execute(
                """
            SELECT p.* FROM structures s JOIN pockets p USING(kind,sid)
            WHERE s.acc=? ORDER BY p.kind DESC,p.sid,p.id
        """,
                (accession,),
            )
        ]


def priority(row):
    # A two-residue sugar contact alone is weak evidence for a small-molecule cavity.
    count = len(row["residues"].split())
    observed = row["method"] == "BioLiP2"
    if observed and count >= 5:
        tier = 0
    elif not observed and (row["kind"] == "PDB" or (row["confidence"] or 0) >= 70):
        tier = 1
    else:
        tier = 2
    return (tier, -(row["score"] or 0), -min(count, 24), row["sid"], row["id"])


def quick_order(rows):
    groups = defaultdict(list)
    for row in sorted(rows, key=priority):
        groups[row["kind"], row["sid"]].append(row)
    # Compare different structures first, then distinct residue sets within them.
    for group in groups.values():
        selected = []
        unique = []
        for row in group:
            residues = set(row["residues"].split())
            if any(
                len(residues & other) >= 0.6 * len(residues | other)
                for other in selected
            ):
                continue
            selected.append(residues)
            unique.append(row)
            if len(selected) == QUICK_TRIES:
                break
        group[:] = unique
    for i in range(QUICK_TRIES):
        yield from sorted((g[i] for g in groups.values() if i < len(g)), key=priority)


def quality_order(candidate):
    row, site = candidate
    q = site[0]
    return (
        row["method"] != "BioLiP2",
        row["kind"] != "PDB",
        q["resolution"] or 100,
        -(q.get("mean_plddt") or 0),
        -(row["score"] or 0),
        row["id"],
    )


def structure_title(row):
    path, _ = coordinates(row["kind"], row["sid"])
    block = gemmi.cif.read(str(path)).sole_block()
    value = block.find_value("_struct.title")
    return gemmi.cif.as_string(value) if value else row["sid"]


def candidate_identity(folder, accession, entry):
    return dict(job=folder.name, accession=accession, pocket_id=entry["id"],
                sid=entry["sid"], kind=entry["kind"], energy=entry["energy"])


def save_candidate(folder, accession, entry, pdb, selection, vina, pose, interactions=None):
    view = dict(candidate_identity(folder, accession, entry), structure=pdb,
                selection=selection, vina=vina, pose=pose, source="original", interactions=interactions)
    raw = json.dumps(view, allow_nan=False).encode()
    entry["view_sha256"] = hashlib.sha256(raw).hexdigest()
    (folder / "candidate_views" / f"{entry['id']}.json").write_bytes(raw)


def read_candidate(folder, accession, entry):
    raw = (folder / "candidate_views" / f"{entry['id']}.json").read_bytes()
    view = json.loads(raw)
    if not isinstance(view, dict) or view.get("pocket_id") != entry["id"]:
        raise ValueError("저장한 후보 포켓 번호가 일치하지 않습니다.")
    # Older exports have no manifest digest. Check their embedded score as well.
    if "view_sha256" in entry or "job" in view:
        expected = candidate_identity(folder, accession, entry)
        if (entry.get("view_sha256") != hashlib.sha256(raw).hexdigest()
                or any(view.get(k) != v for k, v in expected.items())):
            raise ValueError("저장한 후보 구조와 실행 기록이 일치하지 않습니다.")
    score = re.search(r"^REMARK VINA RESULT:\s+(-?\d+(?:\.\d+)?)", view["pose"], re.M)
    if not score or float(score[1]) != entry["energy"]:
        raise ValueError("후보 포즈와 기록한 점수가 일치하지 않습니다.")
    return view


def outcome(summary):
    if summary["stopped"]:
        return "비교 중단"
    if summary["download_failed"]:
        return "구조 파일을 받지 못한 후보가 있습니다. 연결을 확인하고 다시 시도하세요."
    if summary["failed"]:
        return "계산 중 오류가 발생했고 통과한 포즈가 없습니다."
    if not summary["catalog_passed"]:
        return "사전 검사를 통과한 포켓이 없어 도킹을 시작하지 않았습니다."
    if not summary["docked"]:
        return "검사한 구조에서 사용할 포켓을 찾지 못해 도킹을 시작하지 않았습니다."
    return "도킹한 포즈 중 접촉과 충돌 기준을 통과한 포즈가 없습니다."


def screen(folder, req, diameter, *, candidate_rows=None, batch_progress=None):
    def notify(step, **info):
        if batch_progress is None:
            state(folder, "running", step, **info)
        else:
            batch_progress(step)

    notify("표적 구조와 포켓 목록 조회", phase="prepare")
    rows = candidates(req["accession"]) if candidate_rows is None else candidate_rows
    quick = req["mode"] == "auto"
    policy = pocket_policy.check(req, panel=batch_progress is not None or candidate_rows is not None)
    if policy != "standard":
        # Recheck saved/queued runs against the current catalog before lowering a limit.
        for row in rows:
            try:
                catalog_check(row)
            except Excluded:
                continue
            raise ValueError("표준 사전 통과 후보가 있어 탐색용 비교를 중단했습니다.")

    summary = dict(
        mode=req["mode"], **pocket_policy.fields(req),
        total=len(rows),
        structures=len({(r["kind"], r["sid"]) for r in rows}),
        attempted=0,
        completed=0,
        failed=0,
        download_failed=0,
        catalog_passed=0,
        excluded=0,
        docked=0,
        inspected=0,
        qualified_unused=0,
        stopped=False,
    )
    best = None
    top = []
    views = folder / "candidate_views"
    views.mkdir(exist_ok=True)
    reasons = Counter()
    pending = {}
    with (
        TemporaryDirectory(dir=folder) as scratch,
        (folder / "comparison.csv").open("w", newline="", encoding="utf-8-sig") as f,
    ):
        work = Path(scratch)
        shutil.copy2(folder / "ligand.pdbqt", work / "ligand.pdbqt")
        writer = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()

        def write_record(record):
            record.update(pocket_policy.fields(req))
            writer.writerow({key: csv_cell(value) for key, value in record.items()})

        previous = None
        prep_error = None

        def reject(row, exc, stage, metrics=None):
            if isinstance(exc, requests.RequestException):
                summary["download_failed"] += 1
                stage = "download"
            excluded = isinstance(exc, Excluded)
            summary["excluded" if excluded else "failed"] += 1
            if excluded:
                reasons[str(exc)] += 1
            write_record(
                dict(
                    row,
                    **(metrics or {}),
                    status="excluded" if excluded else "failed",
                    stage=stage, detail=str(exc)[:500],
                )
            )
            f.flush()

        eligible = []
        notify(
            "카탈로그 품질 기준 적용",
            phase="compute",
            screen=summary,
        )
        for row in rows:
            try:
                catalog_check(row, policy)
                eligible.append(row)
            except Excluded as exc:
                summary["attempted"] += 1
                reject(row, exc, "catalog")
        summary["catalog_passed"] = len(eligible)

        def qualified():
            # Rank several inspected structures before spending time on a Vina run.
            order = quick_order(eligible) if quick else iter(eligible)
            batch = []
            for row in order:
                if (folder / "cancel").exists() or (
                    quick and summary["inspected"] >= QUICK_TRIES
                ):
                    break
                summary["inspected"] += 1
                summary["attempted"] += 1
                notify(
                    row["sid"].upper() + " · 구조·포켓 검사",
                    screen=summary,
                    phase="compute",
                )
                try:
                    site = inspect_site(row, req["accession"], policy)
                except (ValueError, RuntimeError, OSError, requests.RequestException) as exc:
                    reject(row, exc, "structure")
                    continue
                pending[row["id"]] = (row, site[0])
                if not quick:
                    yield row, site
                    continue
                batch.append((row, site))
                if len(batch) == QUALITY_BATCH:
                    yield from sorted(batch, key=quality_order)
                    batch.clear()
            yield from sorted(batch, key=quality_order)

        for row, site in qualified():
            if (folder / "cancel").exists():
                break
            pending.pop(row["id"])
            sid = row["sid"]
            notify(
                sid.upper() + " · 수용체 및 검색 박스 준비",
                phase="compute",
                screen=summary,
            )
            key = (row["kind"], sid)
            stage = "prepare"
            try:
                if key != previous:
                    previous = key
                    prep_error = None
                    present = None
                if prep_error:
                    raise ValueError(prep_error)
                geo, pdb = site_geometry(row, req["accession"])
                if present is None:
                    try:
                        present = prepare_receptor(work, pdb)
                        prepared = prepared_environment(work, present)
                    except (ValueError, subprocess.TimeoutExpired) as exc:
                        prep_error = str(exc)
                        raise
                stage = "docking"
                summary["docked"] += 1
                label = f"{sid.upper()} · {row['method']} {row['label']}"
                (work / "vina.log").unlink(missing_ok=True)
                notify(
                    label + " · Vina 도킹 중",
                    phase="dock",
                    vina_log=f"{work.name}/vina.log",
                    screen=summary,
                )
                result = dock_site(work, req, row, geo, diameter, present, pdb)
                notify(
                    label + " · 도킹 포즈 접촉 검사",
                    phase="compute",
                    screen=summary,
                )
                stage = "pose"
                select_poses(work, result, site, prepared)
            except (
                ValueError,
                RuntimeError,
                requests.RequestException,
                subprocess.TimeoutExpired,
            ) as exc:
                reject(row, exc, stage, site[0])
                continue
            dispersion = pose_dispersion(work / "poses.pdbqt", len(result["energies"]))
            result["quality"].update(dispersion)
            score = result["energies"][0]
            pose = (work / "poses.pdbqt").read_text().split("ENDMDL", 1)[0]
            result["receptor_context"] = describe(pdb, geo["selection"], row, pose)
            note, reference, overlap = columns(result["receptor_context"])
            summary["completed"] += 1
            write_record(
                dict(row, **result["quality"], status="complete", stage="pose", vina_kcal_mol=score,
                     context_summary=note, reference_ligand=reference, overlap_components=overlap)
            )
            f.flush()
            entry = {k: row[k] for k in ("id", "kind", "sid", "method", "label")}
            entry.update(dispersion)
            entry["energy"] = score
            top.append(entry)
            top.sort(key=lambda item: (item["energy"], item["id"]))
            if len(top) > 10:
                dropped = top.pop()
                (views / f"{dropped['id']}.json").unlink(missing_ok=True)
            if entry in top:
                contacts = None
                if batch_progress is None:
                    try:
                        contacts = contact_report(work)
                    except (OSError, ValueError):
                        pass  # Keep a valid pose even if contact analysis is unavailable.
                save_candidate(folder, req["accession"], entry, pdb, geo["selection"],
                               result["vina"], pose, contacts)
            if best is None or (score, row["id"]) < (
                best["energies"][0],
                best["pocket"]["id"],
            ):
                best = result
                for filename in RECEPTOR_FILES + POSE_FILES:
                    shutil.copyfile(work / filename, folder / filename)
            if quick and summary["completed"] >= QUICK_SUCCESSES:
                break
        for row, metrics in pending.values():
            write_record(
                dict(
                    row,
                    **metrics,
                    status="qualified_not_run", stage="structure",
                    detail="좌표 검사 통과 · 비교 예산 또는 중단으로 미실행",
                )
            )
        summary["qualified_unused"] = len(pending)
        summary["reasons"] = reasons.most_common(3)
        summary["stopped"] = (folder / "cancel").exists()
    if best is None:
        if batch_progress is not None:
            reason = " · ".join(label for label, _ in summary["reasons"])
            if summary["failed"]:
                raise RuntimeError(
                    f"대표 포즈 없음 · 후보 {summary['failed']}개 계산 실패. {reason}"
                )
            raise Excluded("품질 통과 포즈 없음 · " + reason)
        state(
            folder,
            "cancelled"
            if summary["stopped"]
            else ("failed" if summary["failed"] else "no_match"),
            outcome(summary),
            screen=summary,
            error="단계별 사유를 비교 내역 CSV에서 확인하세요." if not summary["stopped"] else "",
        )
        return
    best["comparison"] = dict(
        summary,
        top=top,
        criterion="Lowest Vina score among poses passing structure, pocket, target-contact and clash checks; ties by pocket ID.",
    )
    if batch_progress is not None:
        return best
    best["structure_title"] = structure_title(best["pocket"])
    finish(folder, best, screen=summary, winner=top[0], top=top)
