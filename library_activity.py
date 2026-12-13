"""Independent Ki validation for completed exhaustive panels with public ChEMBL records."""

import argparse
import json
import math
from collections import defaultdict
from datetime import UTC, datetime
from urllib.parse import urljoin

import requests

from library_runs import RUNS, activity_binding, cached_activity, getjob, members, result_rows

API = "https://www.ebi.ac.uk/chembl/api/data/"


def records(session, resource, field, params):
    url = API + resource + ".json"
    while url:
        response = session.get(url, params=params, timeout=(10, 50))
        response.raise_for_status()
        data = response.json()
        yield from data[field]
        following = data["page_meta"]["next"]
        url = urljoin(API, following) if following else None
        params = None


def evaluate(rows, activity):
    classes = {}
    if len({r["cid"] for r in rows}) != len(rows):
        raise ValueError("화합물 ID가 중복되어 Ki를 비교할 수 없습니다.")
    for r in rows:
        values = [v for v in activity.get(r["cid"], []) if math.isfinite(v) and v > 0]
        if not values:
            continue
        if max(values) <= 1000:
            classes[r["cid"]] = True
        elif min(values) >= 10000:
            classes[r["cid"]] = False
    paired = [
        r for r in rows
        if r["cid"] in classes and r.get("status") == "accepted"
        and r.get("tier") == "matched" and r.get("pose_key") == r["cid"]
        and r.get("result_structure") and r.get("result_pocket")
        and type(r.get("energy")) in (int, float) and math.isfinite(r["energy"])
    ]
    active = [r for r in paired if classes[r["cid"]]]
    result = {
        "measured": len(activity),
        "classified": len(classes),
        "paired": len(paired),
        "active": len(active),
        "inactive": len(paired) - len(active),
        "ef5": None,
    }
    if len(paired) < 20 or min(result["active"], result["inactive"]) < 5:
        return dict(result, reason="insufficient")
    if len({(r["result_structure"].upper(), r["result_pocket"]) for r in paired}) != 1:
        return dict(result, reason="mixed_sites")
    cutoff = math.ceil(len(paired) * 0.05)
    ranked = sorted(paired, key=lambda r: r["energy"])
    if ranked[cutoff - 1]["energy"] == ranked[cutoff]["energy"]:
        return dict(result, reason="tied_cutoff")
    hits = [r for r in ranked[:cutoff] if classes[r["cid"]]]
    return dict(
        result,
        top_count=cutoff, hits=len(hits),
        ef5=len(hits) / cutoff / (len(active) / len(paired)),
        active_scaffold_recall=len({r["scaffold"] for r in hits})
        / len({r["scaffold"] for r in active}),
    )


def cached_activity_changed(job, run):
    latest = getjob(job)
    return latest["status"] != "complete" or activity_binding(latest) != activity_binding(run)


def check(job):
    saved = RUNS / job / "activity.json"
    run = getjob(job)
    req = json.loads(run["request"])
    if run["status"] != "complete" or req["strategy"] != "full":
        raise ValueError("완료된 전수 실행에서 평가할 수 있습니다.")
    cached = cached_activity(run)
    if cached:
        return cached
    ids_by_chembl = defaultdict(set)
    for row in members(req):
        if row.get("chembl"):
            ids_by_chembl[row["chembl"]].add(row["id"])
    by_chembl = {key: next(iter(ids)) for key, ids in ids_by_chembl.items() if len(ids) == 1}
    evidence = defaultdict(list)
    with requests.Session() as session:
        targets = list(
            records(
                session,
                "target",
                "targets",
                {
                    "target_components__accession": req["accession"],
                    "target_type": "SINGLE PROTEIN",
                    "organism": "Homo sapiens",
                    "only": "target_chembl_id",
                },
            )
        )
        if len(targets) != 1:
            raise ValueError(
                "사람 단일 단백질 ChEMBL 표적을 고유하게 식별할 수 없습니다."
            )
        target = targets[0]["target_chembl_id"]
        ids = sorted(by_chembl)
        matches = []
        for start in range(0, len(ids), 50):
            matches.extend(
                records(
                    session,
                    "activity",
                    "activities",
                    {
                        "target_chembl_id": target,
                        "molecule_chembl_id__in": ",".join(ids[start : start + 50]),
                        "assay_type": "B",
                        "standard_type": "Ki",
                        "standard_units": "nM",
                        "standard_relation": "=",
                        "only": "activity_id,molecule_chembl_id,assay_chembl_id,standard_value,data_validity_comment,potential_duplicate,document_chembl_id",
                        "limit": 1000,
                    },
                )
            )
        assays = sorted({a["assay_chembl_id"] for a in matches})
        direct = set()
        for start in range(0, len(assays), 50):
            direct.update(
                r["assay_chembl_id"]
                for r in records(
                    session,
                    "assay",
                    "assays",
                    {
                        "assay_chembl_id__in": ",".join(assays[start : start + 50]),
                        "confidence_score": 9,
                        "only": "assay_chembl_id",
                        "limit": 100,
                    },
                )
            )
        kept = []
        for a in matches:
            if (
                a["assay_chembl_id"] not in direct
                or a.get("potential_duplicate")
                or a.get("data_validity_comment")
                or not a["standard_value"]
            ):
                continue
            cid = by_chembl.get(a["molecule_chembl_id"])
            value = float(a["standard_value"])
            if cid and math.isfinite(value) and value > 0:
                evidence[cid].append(value)
                kept.append(a)
    result = dict(
        target=target,
        binding=activity_binding(run),
        ambiguous_ids=len(ids_by_chembl) - len(by_chembl),
        as_of=datetime.now(UTC).isoformat(),
        endpoint="Ki (nM)",
        records=kept,
        **evaluate(result_rows(job), evidence),
    )
    if cached_activity_changed(job, run):
        raise ValueError("평가 중 실행 결과가 변경되었습니다. 다시 평가하세요.")
    tmp = saved.with_suffix(".tmp")
    tmp.write_text(json.dumps(result))
    tmp.replace(saved)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("job")
    args = parser.parse_args()
    import uuid

    print({k: v for k, v in check(uuid.UUID(args.job).hex).items() if k != "records"})
