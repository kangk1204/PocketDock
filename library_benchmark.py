"""Run the three prespecified exhaustive reference panels, with resumable checkpoints."""

import argparse
import json
import time
import uuid
from concurrent.futures import ProcessPoolExecutor

from library_catalog import CATEGORIES, DIR
from library_runs import RUNS, database, run

SITES = [("P00533", 586547), ("O60885", 472324), ("P15090", 2485376)]


def main():
    parser = argparse.ArgumentParser()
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
