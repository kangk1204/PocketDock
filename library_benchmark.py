"""Run the three prespecified exhaustive reference panels, with resumable checkpoints."""

import argparse
import json
import time
import uuid
from concurrent.futures import ProcessPoolExecutor

from library_catalog import CATEGORIES, DIR
from library_runs import RUNS, check_outcomes, database, done_rows, members, run
from library_search import replay, replay_times

SITES = [("P00533", 586547), ("O60885", 472324), ("P15090", 2485376)]


def replay_release(version):
    with database() as db:
        jobs = db.execute(
            "SELECT id,request FROM runs WHERE status='complete'"
        ).fetchall()
    reports = []
    for job, raw in jobs:
        req = json.loads(raw)
        if (
            req["version"] != version
            or req["strategy"] != "full"
            or req.get("group") is not None
        ):
            continue
        rows = done_rows(job, with_pose=True)
        if len(rows) != 500:
            continue
        items = members(req)
        check_outcomes(req, items, rows)
        report = replay(
            items,
            {r["cid"]: r["energy"] for r in rows},
            replay_times(req, rows),
        )
        reports.append(
            {
                "job": job,
                "request": req,
                "validation": report,
                "cached": sum("캐시" in (r["stage"] or "") for r in rows),
                "failed": sum(r["status"] == "failed" for r in rows),
            }
        )
    return reports


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--replay-release",
        metavar="VERSION",
        help="저장된 전수 500종 결과로 회수율과 처리 시간 비교",
    )
    parser.add_argument("--category", choices=CATEGORIES, default="drug")
    parser.add_argument(
        "--profile", choices=["loose", "standard", "strict"], default="standard"
    )
    parser.add_argument("--size", type=int, choices=[500], default=500)
    parser.add_argument("--exhaustiveness", type=int, choices=range(1, 33), default=1)
    parser.add_argument("--workers", type=int, choices=[1, 2, 3], default=3)
    args = parser.parse_args()
    if not (RUNS / "runs.sqlite").exists():
        raise SystemExit("먼저 PocketDock을 시작하세요.")
    if args.replay_release:
        print(json.dumps(replay_release(args.replay_release), indent=2))
        return
    jobs = []
    version = (DIR / "current").read_text().strip()
    for acc, pocket in SITES:
        p = {
            "version": version,
            "category": args.category,
            "profile": args.profile,
            "size": args.size,
            "budget": args.size,
            "strategy": "full",
            "accession": acc,
            "pocket": pocket,
            "exhaustiveness": args.exhaustiveness,
            "padding": 4.0,
            "group": None,
        }
        payload = json.dumps(p, sort_keys=True)
        job = uuid.uuid5(uuid.NAMESPACE_URL, "pocketdock/benchmark/" + payload).hex
        now = time.time()
        with database() as db:
            row = db.execute("SELECT status FROM runs WHERE id=?", (job,)).fetchone()
            if row and row[0] in ("running", "queued", "complete"):
                print(job, row[0], flush=True)
                continue
            if row:
                db.execute("UPDATE runs SET status='queued',stop=0 WHERE id=?", (job,))
            else:
                db.execute(
                    "INSERT INTO runs(id,request,status,step,created,updated) VALUES(?,?,?,?,?,?)",
                    (job, payload, "queued", "전수 검증 대기", now, now),
                )
        jobs.append(job)
        print(acc, job, flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(run, jobs))
    for job in jobs:
        from library_activity import check

        try:
            activity = check(job)
            print(
                job,
                "Ki 평가",
                {k: v for k, v in activity.items() if k != "records"},
                flush=True,
            )
        except (ValueError, OSError) as err:
            print(job, "Ki 자료 조회 보류", str(err), flush=True)
        with database() as db:
            print(
                job,
                dict(
                    db.execute(
                        "SELECT status,step,validation FROM runs WHERE id=?", (job,)
                    ).fetchone()
                ),
                flush=True,
            )


if __name__ == "__main__":
    main()
