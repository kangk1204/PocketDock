"""One decision policy shared by online screening and retrospective budget validation."""

import math
import random
from collections import defaultdict

POLICY = "hierarchy-2"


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
    for g in keys[:reps]:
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
    for g in branches[:3]:
        for neighbor in groups[g][0]["neighbors"][:2]:
            if neighbor in groups and neighbor not in branches:
                branches.append(neighbor)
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
                yield item, "분기 확장"
        if len(selected) >= limit - explore:
            break
    unseen = [r for r in members if r["id"] not in selected]
    rng.shuffle(unseen)
    unseen.sort(key=lambda r: r["group"] in branches)
    for item in unseen[: limit - len(selected)]:
        yield item, "미탐색 분기 표본"


def replay(members, results):
    """Evaluate on identical compounds, including attempted compounds with no passing pose."""
    n = len(members)
    if set(results) != {r["id"] for r in members}:
        return None
    budget = max(1, math.floor(n * 0.3))
    hits = sorted(
        (k for k, v in results.items() if v is not None), key=lambda k: (results[k], k)
    )[: max(1, math.ceil(n * 0.05))]
    if not hits:
        return None
    hit = set(hits)
    byid = {r["id"]: r for r in members}
    skeletons = {byid[k]["scaffold"] for k in hits}
    scores = []
    for seed in [42, 53, 71, 101, 139]:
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
        scores.append(
            {
                "seed": seed,
                "recall": len(found) / len(hit),
                "scaffold_recall": len({byid[k]["scaffold"] for k in found})
                / len(skeletons),
                "random_recall": len(set(ids[:budget]) & hit) / len(hit),
                "diversity_recall": len({r["id"] for r in members[:budget]} & hit)
                / len(hit),
            }
        )
    return {
        "policy": POLICY,
        "panel": n,
        "budget": budget,
        "top": len(hit),
        "runs": scores,
        "passed": n == 500
        and len(hit) == math.ceil(n * 0.05)
        and all(r["recall"] >= 0.8 for r in scores),
    }
