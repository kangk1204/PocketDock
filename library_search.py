"""One decision policy shared by online screening and retrospective budget validation."""

import math
import random
from collections import defaultdict
from statistics import fmean, pstdev

POLICY = "hierarchy-4"
SEEDS = (42, 53, 71, 101, 139)
MIN_VALID_FRACTION = 0.8


def reportable_replay(d):
    """Limit interpretation to the current policy and benchmark panel size."""
    return (
        isinstance(d, dict) and d.get("policy") == POLICY and d.get("panel") == 500
        and d.get("budget") == 150 and d.get("top") == 25 and not d.get("cutoff_tie")
        and type(d.get("valid")) is int and 500 * MIN_VALID_FRACTION <= d["valid"] <= 500
        and isinstance(d.get("runs"), list) and len(d["runs"]) == len(SEEDS)
        and all(isinstance(row, dict) and row.get("seed") == seed
                and type(row.get("recall")) in (float, int) and 0 <= row["recall"] <= 1
                for seed, row in zip(SEEDS, d["runs"]))
    )


def replay_times(req, rows):
    """Summing overlapping tasks or cache hits cannot estimate sequential runtime."""
    if req.get("execution", {}).get("workers", 1) != 1 or any(
        "캐시" in (r["stage"] or "") or type(r["seconds"]) not in (float, int)
        or not math.isfinite(r["seconds"]) or r["seconds"] <= 0 for r in rows
    ):
        return None
    return {r["cid"]: r["seconds"] for r in rows}


def hierarchy_plan(members, budget, seed=42):
    """Yield (member, phase) and receive its score or None after each docking."""
    if not members or budget <= 0:
        return
    rng = random.Random(seed)
    groups = defaultdict(list)
    for r in members:
        groups[r["group"]].append(r)
    for group in groups.values():
        group.sort(key=lambda r: (-r["centrality"], r["id"]))
    keys = list(groups)
    rng.shuffle(keys)
    limit = min(len(members), budget)
    explore = min(limit - 1, max(1, round(limit * 0.15))) if limit > 1 else 0
    reps = min(len(keys), max(1, min(limit - explore, round(limit * 0.35))))
    selected = set()
    scores = {}
    visited = set()
    for g in keys[:reps]:
        visited.add(g)
        item = groups[g][0]
        selected.add(item["id"])
        score = yield item, "대표 도킹"
        if score is None and len(selected) < limit - explore - 1 and len(groups[g]) > 1:
            alternative = next(
                (r for r in groups[g][1:] if r["leaf"] != item["leaf"]), groups[g][1]
            )
            selected.add(alternative["id"])
            score = yield alternative, "대체 대표"
        if score is not None:
            scores[g] = score
        if len(selected) >= limit - explore:
            break
    # Probe a distinct subcluster in large branches before ranking them.
    for g in sorted(scores, key=scores.get):
        if len(selected) >= min(limit - explore, round(limit * 0.48)):
            break
        if len(groups[g]) >= 8:
            other = next(
                (
                    r
                    for r in groups[g]
                    if r["leaf"] != groups[g][0]["leaf"] and r["id"] not in selected
                ),
                None,
            )
            if other:
                selected.add(other["id"])
                score = yield other, "하위 군집 대표"
                if score is not None:
                    scores[g] = min(scores[g], score)
    ranked = sorted(scores, key=scores.get)
    branches = ranked[: max(1, math.ceil(len(ranked) * 0.3))]
    neighbors = set()
    for g in branches[:3]:
        for neighbor in groups[g][0]["neighbors"][:2]:
            if neighbor in groups and neighbor not in branches:
                branches.append(neighbor)
                neighbors.add(neighbor)
    branches = branches or keys
    quota = max(2, math.ceil((limit - len(selected)) / max(1, min(4, len(branches)))))
    queues = {
        g: [r for r in groups[g] if r["id"] not in selected][:quota] for g in branches
    }
    for ring in range(quota):
        for g in branches:
            if len(selected) >= limit - explore:
                break
            if ring < len(queues[g]):
                item = queues[g][ring]
                selected.add(item["id"])
                phase = "기존 군집 확장" if g in visited else "신규 구조 군집 탐색"
                visited.add(g)
                yield item, "파마코포어 이웃 확장" if g in neighbors else phase
        if len(selected) >= limit - explore:
            break
    unseen = [r for r in members if r["id"] not in selected]
    rng.shuffle(unseen)
    unseen.sort(key=lambda r: r["group"] in branches)
    for item in unseen[: limit - len(selected)]:
        phase = "기존 군집 추가 표본" if item["group"] in visited else "신규 구조 군집 탐색"
        visited.add(item["group"])
        yield item, phase


def replay(members, results, seconds=None):
    """Evaluate on identical compounds, including attempted compounds with no passing pose."""
    n = len(members)
    if len(results) != n or set(results) != {r["id"] for r in members}:
        return None
    if any(v is not None and not math.isfinite(v) for v in results.values()):
        return None
    valid = sum(v is not None for v in results.values())
    budget = max(1, math.floor(n * 0.3))
    ranked = sorted(
        (k for k, v in results.items() if v is not None), key=lambda k: (results[k], k)
    )
    cutoff = max(1, math.ceil(n * 0.05))
    hits = ranked[:cutoff]
    cutoff_tie = len(ranked) > cutoff and results[hits[-1]] == results[ranked[cutoff]]
    if not hits:
        return None
    hit = set(hits)
    byid = {r["id"]: r for r in members}
    skeletons = {byid[k]["scaffold"] for k in hits}
    scores = []
    for seed in SEEDS:
        policy = hierarchy_plan(members, budget, seed)
        taken = []
        val = None
        while True:
            try:
                r, _ = policy.send(val)
            except StopIteration:
                break
            taken.append(r["id"])
            val = results[r["id"]]
        ids = [r["id"] for r in members]
        random.Random(seed).shuffle(ids)
        found = set(taken) & hit
        timing = {}
        if seconds and all(k in seconds and seconds[k] is not None for k in ids):
            timing = {
                "hierarchy_seconds": sum(seconds[k] for k in taken),
                "random_seconds": sum(seconds[k] for k in ids[:budget]),
                "diversity_seconds": sum(seconds[r["id"]] for r in members[:budget]),
                "full_seconds": sum(seconds[k] for k in ids),
            }
        scores.append(
            {
                **timing,
                "seed": seed,
                "recall": len(found) / len(hit),
                "scaffold_recall": len({byid[k]["scaffold"] for k in found})
                / len(skeletons),
                "random_scaffold_recall": len({byid[k]["scaffold"] for k in set(ids[:budget]) & hit}) / len(skeletons),
                "diversity_scaffold_recall": len({r["scaffold"] for r in members[:budget] if r["id"] in hit}) / len(skeletons),
                "random_recall": len(set(ids[:budget]) & hit) / len(hit),
                "diversity_recall": len({r["id"] for r in members[:budget]} & hit)
                / len(hit),
            }
        )
    summary = {}
    for key in scores[0].keys() - {"seed"}:
        values = [row[key] for row in scores]
        summary[key] = dict(mean=fmean(values), sd=pstdev(values), worst=max(values) if key.endswith("seconds") else min(values))
    return {
        "summary": summary,
        "policy": POLICY,
        "panel": n,
        "valid": valid,
        "min_valid": math.ceil(n * MIN_VALID_FRACTION),
        "budget": budget,
        "top": len(hit),
        "cutoff_tie": cutoff_tie,
        "runs": scores,
        "passed": n == 500
        and not cutoff_tie
        and valid >= math.ceil(n * MIN_VALID_FRACTION)
        and len(hit) == math.ceil(n * 0.05)
        and all(r["recall"] >= 0.8 for r in scores),
    }
