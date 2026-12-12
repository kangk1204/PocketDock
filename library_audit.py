"""Read-only diagnostics on complete, frozen 500-member reference panels."""

import argparse
import hashlib
import json
import math
import random
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from statistics import fmean, pstdev

from rdkit import Chem, DataStructs
from scipy.stats import spearmanr

from library_benchmark import SITES
from library_catalog import DIR, GEN, compound_index, panel, property_reference
from library_runs import RUNS
from library_search import POLICY, SEEDS, hierarchy_plan, replay

BUDGETS = (150, 200, 250, 300, 400)
NAMES = {"P00533": "EGFR", "O60885": "BRD4", "P15090": "FABP4"}


def rho(x, y):
    if len(set(x)) < 2 or len(set(y)) < 2:
        return None
    return float(spearmanr(x, y).statistic)


def mean(values):
    return fmean(values) if values else None


def scores_for(rows, outcomes):
    scores = {}
    for cid, status, energy in outcomes:
        if cid in scores or status not in {"accepted", "excluded", "failed"}:
            raise ValueError("중복 ID 또는 잘못된 결과 상태")
        if (status == "accepted") != (energy is not None) or (
            energy is not None and not math.isfinite(energy)
        ):
            raise ValueError("결과 상태와 점수가 일치하지 않습니다.")
        scores[cid] = energy
    if len(scores) != len(rows) or scores.keys() != {r["id"] for r in rows}:
        raise ValueError("패널과 결과의 화합물 ID가 일치하지 않습니다.")
    return scores


def representatives(rows, scores):
    groups = defaultdict(list)
    for row in rows:
        groups[row["group"]].append(row)
    pairs = []
    invalid = 0
    for group in groups.values():
        leader, *others = sorted(group, key=lambda r: (-r["centrality"], r["id"]))
        score = scores[leader["id"]]
        if score is None:
            invalid += 1
            continue
        peers = [scores[r["id"]] for r in others if scores[r["id"]] is not None]
        if peers:
            pairs.append((score, fmean(peers)))
    return {
        "groups": len(groups),
        "invalid_leaders": invalid,
        "comparable": len(pairs),
        "rho": rho([x for x, _ in pairs], [y for _, y in pairs]),
        "mae": mean([abs(x - y) for x, y in pairs]),
    }


def partition_stats(values, labels):
    """A singleton contributes no evidence. Never use its own score as a prediction."""
    groups = defaultdict(list)
    for i, label in enumerate(labels):
        groups[label].append(i)
    overall = mean(values)
    variance = sum((v - overall) ** 2 for v in values)
    residual = 0.0
    errors = {}
    for ids in groups.values():
        avg = fmean(values[i] for i in ids)
        residual += sum((values[i] - avg) ** 2 for i in ids)
        if len(ids) > 1:
            for i in ids:
                errors[i] = abs(values[i] - avg) * len(ids) / (len(ids) - 1)
    return {
        "groups": len(groups),
        "singletons": len(values) - len(errors),
        "within_variance": residual / len(values) if values else None,
        "between_variance": max(0, variance - residual) / len(values)
        if values
        else None,
    }, errors


def compare_groups(rows, scores, reference):
    matched = []
    for r in rows:
        other = reference.get(r["id"])
        if (
            other
            and other["smiles"] == r["smiles"]
            and other.get("pharm_group") is not None
        ):
            matched.append((r, other["pharm_group"]))
    valid = [(r, p) for r, p in matched if scores[r["id"]] is not None]
    values = [scores[r["id"]] for r, _ in valid]
    structure = [r["group"] for r, _ in valid]
    pharm = [p for _, p in valid]
    labels = {
        "overall": [0] * len(valid),
        "structure": structure,
        "pharm": pharm,
        "both": list(zip(structure, pharm)),
    }
    stats, errors = {}, {}
    common = set(range(len(valid)))
    for name, keys in labels.items():
        stats[name], errors[name] = partition_stats(values, keys)
        common.intersection_update(errors[name])
    for name, metrics in stats.items():
        metrics["common_mae"] = mean([errors[name][i] for i in sorted(common)])
    fps = [GEN.GetFingerprint(Chem.MolFromSmiles(r["smiles"])) for r, _ in valid]
    similarity, gaps = [], []
    for i, fp in enumerate(fps):
        similarity.extend(DataStructs.BulkTanimotoSimilarity(fp, fps[:i]))
        gaps.extend(abs(values[i] - v) for v in values[:i])
    return {
        "matched": len(matched),
        "valid": len(valid),
        "common": len(common),
        "partitions": stats,
        "pairs": len(gaps),
        "similarity_gap_rho": rho(similarity, gaps),
    }


def trace(rows, scores, hits, budget, seed):
    policy = hierarchy_plan(rows, budget, seed)
    chosen, visited, scored = set(), set(), set()
    feedback = None
    while True:
        try:
            r, _ = policy.send(feedback)
        except StopIteration:
            break
        cid = r["id"]
        if cid in chosen:
            raise ValueError("동일 화합물을 두 번 선택했습니다.")
        chosen.add(cid)
        visited.add(r["group"])
        feedback = scores[cid]
        if feedback is not None:
            scored.add(r["group"])
    if len(chosen) != min(len(rows), budget):
        raise ValueError("탐색 예산 불일치")
    index = {r["id"]: r for r in rows}
    missed = Counter()
    for cid in hits - chosen:
        group = index[cid]["group"]
        missed[
            "unvisited"
            if group not in visited
            else "unscored"
            if group not in scored
            else "within"
        ] += 1
    ids = list(index)
    shuffled = ids.copy()
    random.Random(seed).shuffle(shuffled)

    def metrics(selection):
        found = hits.intersection(selection)
        return {
            "recall": len(found) / len(hits),
            "scaffold_recall": len({index[c]["scaffold"] for c in found})
            / len({index[c]["scaffold"] for c in hits}),
        }

    return {
        "seed": seed,
        "unvisited": missed["unvisited"],
        "unscored": missed["unscored"],
        "within": missed["within"],
        "hierarchy": metrics(chosen),
        "random": metrics(shuffled[:budget]),
        "diversity": metrics(ids[:budget]),
    }


def diagnose(rows, scores, reference):
    baseline = replay(rows, scores)
    if not baseline or baseline["valid"] < baseline["min_valid"]:
        raise ValueError("유효 점수가 부족합니다.")
    ranked = sorted(
        (k for k in scores if scores[k] is not None), key=lambda k: (scores[k], k)
    )
    hits = set(ranked[: baseline["top"]])
    budgets = {}
    for budget in BUDGETS:
        trials = [trace(rows, scores, hits, budget, seed) for seed in SEEDS]
        recall = [t["hierarchy"]["recall"] for t in trials]
        if budget == baseline["budget"] and recall != [
            t["recall"] for t in baseline["runs"]
        ]:
            raise ValueError("기존 검증과 재생 결과 불일치")
        budgets[budget] = {
            "trials": trials,
            "mean": fmean(recall),
            "worst": min(recall),
            "sd": pstdev(recall),
        }
    return {
        "valid": baseline["valid"],
        "top": len(hits),
        "cutoff_tie": len(ranked) > len(hits)
        and scores[ranked[len(hits) - 1]] == scores[ranked[len(hits)]],
        "representatives": representatives(rows, scores),
        "comparison": compare_groups(rows, scores, reference),
        "budgets": budgets,
    }


def audit(version):
    archived = panel(version, "drug", "standard")[0][:500]
    if len(archived) != 500:
        raise ValueError("500종 패널이 필요합니다.")
    ref = property_reference(version)
    if not ref:
        raise ValueError("파마코포어 참조 릴리스가 없습니다.")
    reference = compound_index(ref)

    def digest(v):
        return hashlib.sha256((DIR / (v + ".json")).read_bytes()).hexdigest()

    reports = []
    with closing(
        sqlite3.connect(
            (RUNS / "runs.sqlite").resolve().as_uri() + "?mode=ro", uri=True
        )
    ) as db:
        db.execute("BEGIN")
        jobs = [
            (job, json.loads(req))
            for job, req in db.execute(
                "SELECT id,request FROM runs WHERE status='complete' ORDER BY id"
            )
        ]
        for acc, pocket in SITES:
            required = {
                "version": version,
                "accession": acc,
                "pocket": pocket,
                "size": 500,
                "strategy": "full",
                "profile": "standard",
                "category": "drug",
                "exhaustiveness": 1,
                "padding": 4,
                "group": None,
            }
            matches = [
                (job, req)
                for job, req in jobs
                if all(req.get(k) == v for k, v in required.items())
            ]
            if len(matches) != 1:
                raise ValueError(
                    f"{acc} 조건 일치 실행 {len(matches)}건. 정확히 한 건이 필요합니다."
                )
            job, req = matches[0]
            outcomes = db.execute(
                "SELECT cid,status,energy FROM outcomes WHERE job=? ORDER BY cid",
                (job,),
            ).fetchall()
            scores = scores_for(archived, outcomes)
            reports.append(
                dict(
                    job=job,
                    request=req,
                    counts=dict(Counter(r[1] for r in outcomes)),
                    outcomes_sha256=hashlib.sha256(
                        json.dumps(outcomes).encode()
                    ).hexdigest(),
                    **diagnose(archived, scores, reference),
                )
            )
    return {
        "version": version,
        "reference": ref,
        "policy": POLICY,
        "panel_sha256": digest(version),
        "reference_sha256": digest(ref),
        "reports": reports,
    }


def fmt(value):
    return "산출 불가" if value is None else f"{value:.3f}"


def markdown(data):
    base = [trial for r in data["reports"] for trial in r["budgets"][150]["trials"]]
    within = sum(t["within"] for t in base)
    missed = sum(t["unvisited"] + t["unscored"] + t["within"] for t in base)
    lines = [
        "# PocketDock 군집 대표성 감사",
        "",
        f"원본 `{data['version']}` · 파마코포어 참조 `{data['reference']}` · 정책 `{data['policy']}`",
        "",
        "Drug-like 표준 패널 500종, 고정 포켓, 탐색 강도 1에서 얻은 기존 전수 결과를 재생했습니다. "
        "점수가 없는 제외·실패도 선택 예산에서 차감합니다. 각 예산은 처음부터 별도로 재생합니다.",
        "",
        "## 핵심 결과",
        "",
        (
            f"150종 탐색에서 상위 후보를 놓친 {missed}건 중 {within}건({within / missed:.1%})은 "
            "이미 유효 점수가 있는 군집에서 발생했습니다. 세 표적과 다섯 시드를 합한 횟수로 같은 후보가 반복 집계될 수 있습니다."
            if missed
            else "150종 탐색에서 상위 후보 누락이 없었습니다."
        ),
        "",
        "## 대표 점수와 군집 평균",
        "",
        "각 구조 군집의 첫 대표를 중심성 내림차순, 동점 시 ID 오름차순으로 정했습니다. "
        "대표 자신을 뺀 유효 점수 평균과 대표 점수의 Spearman 순위상관과 평균절대오차(MAE)를 계산했습니다. "
        "대표 또는 비교 대상의 점수가 없으면 해당 군집을 제외했습니다. 군집마다 가중치는 같습니다.",
        "",
        "| 표적 | 유효 / 제외 / 실패 | 대표 점수 없음 | 비교 가능 / 전체 군집 | 순위상관 | MAE (kcal/mol) |",
        "|---|---:|---:|---:|---:|---:|",
    ]

    def name(r):
        return NAMES[r["request"]["accession"]]

    for r in data["reports"]:
        a = r["representatives"]
        c = r["counts"]
        lines.append(
            f"| {name(r)} | {r['valid']} / {c.get('excluded', 0)} / {c.get('failed', 0)} | "
            f"{a['invalid_leaders']} | {a['comparable']} / {a['groups']} | {fmt(a['rho'])} | {fmt(a['mae'])} |"
        )
    lines.extend(
        [
            "",
            "## 상위 후보 누락",
            "",
            "각 표적에서 전수 점수 오름차순 상위 25종을 기준으로 삼고 동점은 화합물 ID 순으로 정했습니다. "
            "누락은 해당 구조 군집의 최종 방문 상태에 따라 세 가지로 나눴습니다. "
            "미방문, 방문했지만 유효 점수 없음, 유효 점수를 얻었지만 해당 후보 미선택입니다. "
            "세 열의 합은 시드당 평균 누락 수입니다. 방문 상태만으로 인과관계를 판단할 수 없습니다.",
            "",
            "시드 "
            + ", ".join(map(str, SEEDS))
            + "의 평균입니다. 최저값과 표준편차는 계층 탐색의 시드별 결과 기준입니다.",
            "",
            "| 표적 | 예산 | 계층 평균 | 최저 | 표준편차 | 무작위 | 다양성 | 상위 골격 회수율(계층) | 미방문 | 점수 없음 | 점수 있음 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for r in data["reports"]:
        for budget, b in r["budgets"].items():
            trials = b["trials"]
            rates = [
                fmean(t[k]["recall"] for t in trials) for k in ("random", "diversity")
            ]
            rates.append(fmean(t["hierarchy"]["scaffold_recall"] for t in trials))
            cols = [f"{v:.1%}" for v in rates]
            cols.extend(
                f"{fmean(t[k] for t in trials):.1f}"
                for k in ("unvisited", "unscored", "within")
            )
            lines.append(
                f"| {name(r)} | {budget} | {b['mean']:.1%} | {b['worst']:.1%} | {b['sd'] * 100:.1f}%p | "
                + " | ".join(cols)
                + " |"
            )
    lines.extend(
        [
            "",
            "## 분류 방식 비교",
            "",
            "같은 ID와 동일한 입력 SMILES를 가지며 파마코포어 군집이 있는 화합물만 연결했습니다. "
            "유효 점수가 있는 연결 표본에서 한 종씩 빼고 나머지 같은 군집의 평균으로 그 점수를 추정했습니다. "
            "전체 평균도 해당 화합물을 빼고 구했습니다. 모든 방식에서 비교 대상이 남는 공통 표본만 MAE에 포함했습니다. "
            "결합은 구조와 파마코포어 군집의 교집합입니다. 전수 자료를 이용한 사후 진단이므로 실제 제한 예산의 성능과 구분해야 합니다.",
            "",
            "| 표적 | 미연결 / 500 | 연결·유효 | 공통 평가 수 | 전체 MAE | 구조 MAE | 파마코포어 MAE | 결합 MAE | 유사도와 점수 차이의 순위상관 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for r in data["reports"]:
        c = r["comparison"]
        vals = [
            fmt(c["partitions"][k]["common_mae"])
            for k in ("overall", "structure", "pharm", "both")
        ]
        lines.append(
            f"| {name(r)} | {500 - c['matched']} | {c['valid']} | {c['common']} | "
            + " | ".join(vals)
            + " | "
            + fmt(c["similarity_gap_rho"])
            + " |"
        )
    lines.extend(
        [
            "",
            "MAE 단위는 kcal/mol입니다. 마지막 열은 연결·유효 표본의 모든 서로 다른 쌍에 대해 "
            "구조 지문 Tanimoto 유사도와 두 점수 차이의 절댓값을 비교합니다. 쌍들이 화합물을 공유하므로 독립 표본으로 취급하지 않습니다.",
            "",
            "### 분산 분해",
            "",
            "연결·유효 표본 전체 기준입니다. 군집 내 분산은 각 군집 평균으로부터의 제곱편차 합을 전체 표본 수로 나눈 값입니다. "
            "군집 간 분산은 전체 분산에서 군집 내 분산을 뺀 값입니다. 세분화로 단독 군집이 많아지면 군집 내 분산은 기계적으로 작아질 수 있습니다.",
            "",
            "| 표적 | 분류 | 군집 수 | 단독 군집 | 군집 내 분산 | 군집 간 분산 |",
            "|---|---|---:|---:|---:|---:|",
        ]
    )
    for r in data["reports"]:
        for key, label in (
            ("structure", "구조"),
            ("pharm", "파마코포어"),
            ("both", "결합"),
        ):
            p = r["comparison"]["partitions"][key]
            lines.append(
                f"| {name(r)} | {label} | {p['groups']} | {p['singletons']} | "
                f"{fmt(p['within_variance'])} | {fmt(p['between_variance'])} |"
            )
    lines.extend(
        [
            "",
            "## 범위와 원본",
            "",
            "세 표적은 개발용 자료입니다. 회수율은 Vina 점수 순위 기준이며 실험 활성이나 새 표적에서의 성능을 보장하지 않습니다. "
            "다섯 시드는 같은 전수 자료를 공유합니다. 독립 검증과 대규모 탐색 승인 기준은 그대로 유지합니다.",
            "",
        ]
    )
    for r in data["reports"]:
        lines.append(
            f"- {name(r)} · 포켓 {r['request']['pocket']} · 실행 `{r['job']}` · 경계 동점 "
            + ("있음" if r["cutoff_tie"] else "없음")
        )
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True)
    parser.add_argument(
        "--json", action="store_true", help="시드별 결과와 원본 해시 포함"
    )
    args = parser.parse_args()
    result = audit(args.release)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    else:
        print(markdown(result), end="")


if __name__ == "__main__":
    main()
