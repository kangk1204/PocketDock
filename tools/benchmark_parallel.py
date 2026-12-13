"""Compare real serial/parallel panels using private, empty result databases.

Run from the checkout with the local data catalog and Vina installed. Each JSONL
record is one complete panel, with no names, SMILES, structures or poses.
"""

import argparse
from collections import defaultdict
from statistics import median
import hashlib
import math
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
    try:
        values = book["화합물별 결과"].values
        header = next(values)
        excel = [dict(zip(header, row)) for row in values]
    finally:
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
    req = json.loads(run["request"])
    if data["job"] != run["id"] or data["request"] != req:
        raise RuntimeError("Exported request mismatch")
    poses = {r["cid"]: r for r in rows if r["status"] == "accepted"}
    for r in data["rows"]:
        if r["cid"] not in poses:
            if r["views"]:
                raise RuntimeError("Unexpected pose for an unscored compound")
            continue
        saved = poses[r["cid"]]
        winners = [v for v in r["views"] if v["winner"]]
        if (
            len(winners) != 1
            or winners[0]["id"] != req["pocket"]
            or winners[0]["energy"] != saved["energy"]
            or winners[0].get("sdf") != runs.first_pose_sdf(saved["pose"])
        ):
            raise RuntimeError("Offline representative pose mismatch")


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
    # Warm immutable inputs equally, never the docking results. Exclude first-use
    # network downloads and catalog parsing from the paired timing comparison.
    panel = runs.members(req)
    if len(panel) != size:
        raise RuntimeError("Requested panel size is unavailable")
    runs.fixed_site(req)
    runs.quarantine()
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
            library=LIBRARY_VERSION,
            panel_sha256=hashlib.sha256(
                json.dumps([(r["id"], r["smiles"]) for r in panel]).encode()
            ).hexdigest(),
            engine=req["engine"],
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


def paired_summary(records):
    """One observation per complete serial/auto pair, separated by test conditions."""
    pairs = defaultdict(dict)
    for r in records:
        condition = tuple(
            r[k]
            for k in (
                "target",
                "pocket",
                "size",
                "strength",
                "cpu_percent",
                "available",
                "panel_sha256",
                "library",
                "rc",
                "os",
            )
        ) + (
            json.dumps(
                {k: v for k, v in r["engine"].items() if k != "cpu"}, sort_keys=True
            ),
        )
        pair = pairs[condition, r["repeat"]]
        mode = r["layout"]["mode"]
        if (
            mode in pair
            or mode not in ("serial", "auto")
            or not math.isfinite(r["wall"])
            or r["wall"] <= 0
            or not 1 <= r["concurrency"] <= r["layout"]["workers"]
        ):
            raise ValueError("Invalid benchmark observation")
        pair[mode] = r
    grouped = defaultdict(list)
    for (condition, _), pair in pairs.items():
        if pair.keys() != {"serial", "auto"}:
            raise ValueError("Incomplete benchmark pair")
        a, b = pair["serial"], pair["auto"]
        if a["digest"] != b["digest"]:
            raise ValueError("Inconsistent results")
        grouped[condition].append(
            (100 * (1 - b["wall"] / a["wall"]), b["concurrency"] > 1)
        )
    for condition, pairs in grouped.items():
        changes = [v for v, _ in pairs]
        yield dict(
            target=condition[0],
            pocket=condition[1],
            size=condition[2],
            strength=condition[3],
            cpu_percent=condition[4],
            available=condition[5],
            panel_sha256=condition[6],
            pairs=len(pairs),
            overlap_pairs=sum(flag for _, flag in pairs),
            median_reduction_pct=median(changes),
            min_pct=min(changes),
            max_pct=max(changes),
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
    if len(set(args.sizes)) != len(args.sizes) or len(set(args.cpu)) != len(args.cpu):
        parser.error("Choose distinct panel sizes and CPU levels")
    seen = {}
    records = []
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
                            records.append(result)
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

    for s in paired_summary(records):
        print(
            f"{s['target']} {s['size']}종 CPU {s['cpu_percent']}% · 순차 대비 자동 시간 단축률 중앙값 {s['median_reduction_pct']:.1f}% "
            f"(범위 {s['min_pct']:.1f}~{s['max_pct']:.1f}%) · 실제 병렬 {s['overlap_pairs']}/{s['pairs']}회"
        )


if __name__ == "__main__":
    main()
