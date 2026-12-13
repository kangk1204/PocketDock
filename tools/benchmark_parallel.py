"""Compare real serial/parallel panels using private, empty result databases.

Run from the checkout with the local data catalog and Vina installed. Each JSONL
record is one complete panel, with no names, SMILES, structures or poses.
"""

import argparse
import hashlib
import json
import csv
from io import BytesIO, StringIO
import platform
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import library_runs as runs
import panel_parallel as parallel
from execution_settings import Preferences, available
from library_benchmark import SITES
from runtime_paths import LIBRARY_VERSION, VERSION


def verify_exports(run, rows):
    from openpyxl import load_workbook
    from library_report import export_results
    from library_excel import STATES

    csv_rows = list(
        csv.DictReader(StringIO(runs.csv_result(run["id"]).lstrip("\ufeff")))
    )
    html = export_results(run, "html")[1]
    data = json.loads(
        html.split(b'<script id="data" type="application/json">', 1)[1].split(
            b"</script>", 1
        )[0]
    )
    book = load_workbook(
        BytesIO(export_results(run, "xlsx")[1]), read_only=True, data_only=True
    )
    values = book["화합물별 결과"].values
    header = next(values)
    excel = [dict(zip(header, row)) for row in values]
    book.close()

    def check(actual, expected):
        if sorted(actual) != sorted(expected):
            raise RuntimeError("Exported compound/status/score mismatch")

    expected = [(r["cid"], r["status"], r["energy"]) for r in rows]
    check([(r["cid"], r["status"], r["energy"]) for r in data["rows"]], expected)
    check(
        [
            (
                r["compound_id"],
                r["status"],
                float(r["vina_kcal_mol"]) if r["vina_kcal_mol"] else None,
            )
            for r in csv_rows
        ],
        expected,
    )
    check(
        [(r["화합물 ID"], r["상태"], r["Vina 점수 (kcal/mol)"]) for r in excel],
        [(cid, STATES[state], energy) for cid, state, energy in expected],
    )
    if (
        not data["elapsed_seconds"]
        or not data["compound_seconds"]
        or data["request"]["execution"] != json.loads(run["request"])["execution"]
    ):
        raise RuntimeError("Missing execution metadata")
    if any(
        r["status"] == "accepted" and not r["views"][0].get("sdf") for r in data["rows"]
    ):
        raise RuntimeError("Missing offline pose")


def trial(target, pocket, size, pct, mode, strength, repeat, exports=False):
    prefs = Preferences(cpu_percent=pct, panel_mode=mode)
    req = dict(
        accession=target,
        pocket=pocket,
        version=LIBRARY_VERSION,
        category="drug",
        profile="standard",
        route="systemic",
        strategy="full",
        size=size,
        budget=size,
        padding=4.0,
        exhaustiveness=strength,
    )
    parallel.assign(req, prefs, size)
    req["engine"] = runs.engine_signature(req["cpu"])
    job = uuid4().hex
    measurements = []
    dock = runs.dock_site
    lock = threading.Lock()

    def measured(*args, **kwargs):
        start = time.monotonic()
        result = dock(*args, **kwargs)
        stop = time.monotonic()
        with lock:
            measurements.append((start, stop))
        return result

    with (
        TemporaryDirectory() as tmp,
        patch.object(runs, "RUNS", Path(tmp)),
        patch.object(runs, "dock_site", measured),
    ):
        runs.initialize()
        with runs.database() as db:
            db.execute(
                "INSERT INTO runs(id,request,status,step,created) VALUES(?,?,'queued','',?)",
                (job, json.dumps(req), time.time()),
            )
        start = time.monotonic()
        runs.run(job)
        elapsed = time.monotonic() - start
        run = runs.getjob(job)
        if run["status"] != "complete":
            raise RuntimeError(run["step"])
        rows = runs.done_rows(job, with_pose=True)
        if len(rows) != size or any(
            r["status"] == "failed" or "캐시" in r["stage"] for r in rows
        ):
            raise RuntimeError("Incomplete, failed or cached panel")
        signatures = [[r["cid"], r["status"], r["energy"], r["pose"]] for r in rows]
        digest = hashlib.sha256(
            json.dumps(signatures, sort_keys=True).encode()
        ).hexdigest()
        edges = sorted(
            [(a, 1) for a, b in measurements] + [(b, -1) for a, b in measurements]
        )
        active = peak = 0
        wall = 0
        prev = start
        for stamp, change in edges:
            if active:
                wall += stamp - prev
            active += change
            peak = max(active, peak)
            prev = stamp
        if len(measurements) != size or not any(
            r["status"] == "accepted" for r in rows
        ):
            raise RuntimeError("No representative pose or missing Vina calls")
        if exports:
            verify_exports(run, rows)
        return dict(
            exports_checked=exports,
            rc=VERSION,
            os=platform.system(),
            available=available(),
            target=target,
            pocket=pocket,
            size=size,
            cpu_percent=pct,
            repeat=repeat,
            strength=strength,
            layout=req["execution"],
            concurrency=peak,
            wall=elapsed,
            vina_wall=wall,
            accepted=sum(r["status"] == "accepted" for r in rows),
            digest=digest,
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--sizes", type=int, nargs="+", default=[10, 50])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--cpu", type=int, nargs="+", default=[50, 100])
    parser.add_argument("--strength", type=int, default=4)
    parser.add_argument(
        "--targets",
        nargs="+",
        choices=[a for a, _ in SITES],
        default=[a for a, _ in SITES],
    )
    parser.add_argument(
        "--exports",
        action="store_true",
        help="Cross-check saved rows, CSV, Excel and offline HTML",
    )
    args = parser.parse_args()
    if args.repeat < 1 or min(args.sizes) < 1 or not 1 <= args.strength <= 32:
        parser.error("Choose positive trial and panel counts and strength 1–32")
    seen = {}
    with args.output.open("x", encoding="utf-8") as stream:
        for size in args.sizes:
            for repeat in range(1, args.repeat + 1):
                for target, pocket in SITES:
                    if target not in args.targets:
                        continue
                    for pct in args.cpu:
                        modes = ["serial", "auto"]
                        if repeat % 2 == 0:
                            modes.reverse()
                        for mode in modes:
                            result = trial(
                                target,
                                pocket,
                                size,
                                pct,
                                mode,
                                args.strength,
                                repeat,
                                args.exports,
                            )
                            print(json.dumps(result), file=stream, flush=True)
                            print(
                                target,
                                size,
                                pct,
                                repeat,
                                mode,
                                round(result["wall"], 2),
                                "s, peak",
                                result["concurrency"],
                                flush=True,
                            )
                            if (
                                seen.setdefault((target, size), result["digest"])
                                != result["digest"]
                            ):
                                raise RuntimeError(
                                    "Compound, status, score or pose mismatch"
                                )


if __name__ == "__main__":
    main()
