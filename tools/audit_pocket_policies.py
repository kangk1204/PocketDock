"""Offline inventory and paired, held-out AF2 benchmark checks. Never enables a policy."""
import argparse
import hashlib
import json
import math
import random
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from statistics import median

from scipy.stats import beta

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from catalog import connect
from pocket_policy import LIMITS, VERSION
from quality import Excluded, catalog_check

ARMS = ("af2-score", "af2-confidence")


def inventory():
    # Only catalog eligibility. No receptor downloads, docking, or claims of recovery.
    eligible = defaultdict(set)
    available, references = set(), set()
    with closing(connect()) as db:
        human = db.execute("SELECT count(*) FROM proteins").fetchone()[0]
        for row in db.execute("""SELECT s.acc,p.* FROM proteins h JOIN structures s USING(acc)
                             JOIN pockets p USING(kind,sid)"""):
            acc = row["acc"]
            available.add(acc)
            if row["kind"] == "PDB" and row["method"] == "BioLiP2":
                references.add(acc)
            for policy in LIMITS if row["kind"] == "AF2" else ("standard",):
                try:
                    catalog_check(row, policy)
                except Excluded:
                    continue
                eligible[policy].add(acc)
                if policy == "standard" and row["kind"] == "AF2":
                    eligible["af_standard"].add(acc)
    zero = available - eligible["standard"]
    def counts(cohort):
        a, b = [cohort & eligible[k] for k in ARMS]
        return {"A": len(a), "B": len(b), "both": len(a & b), "either": len(a | b)}
    return {"humans": human, "with_pockets": len(available), "standard_zero": len(zero),
            "additional_catalog_targets": counts(zero),
            "reference_leads_only": counts(references - eligible["af_standard"])}


def require(condition, field):
    if not condition:
        raise ValueError("Invalid or missing benchmark evidence: " + field)


def interval(wins, losses, n):
    # Exact marginal binomial limits on paired gains and losses. Bonferroni
    # across both limits, both tails and the two pre-specified arms.
    alpha = .05 / (4 * len(ARMS))
    def lower(x):
        return float(beta.ppf(alpha, x, n-x+1)) if x else 0.
    def upper(x):
        return float(beta.ppf(1-alpha, x+1, n-x)) if x < n else 1.
    return [lower(wins) - upper(losses), upper(wins) - lower(losses)]


def measure(record, case):
    attempted, valid = record["attempted"], record["valid"]
    require(isinstance(attempted, list) and isinstance(valid, list) and
            len(attempted) == len(set(attempted)) == case["budget"], "attempt budget")
    require(set(attempted) <= set(case["pool"]) and set(valid) <= set(attempted)
            and len(set(valid)) == len(valid), "site identities")
    for key in ["seconds", "clashes"]:
        x = record[key]
        require(type(x) in (float, int) and math.isfinite(x) and x >= 0, key)
    rmsd = record["representative_rmsd_A"]
    require((not valid and rmsd is None) or
            (valid and type(rmsd) in (float, int) and math.isfinite(rmsd) and rmsd >= 0),
            "mapped representative RMSD or null for no valid pose")
    return int(bool(set(valid) & set(case["reference_sites"])))


def summarize(records):
    count = len(records)
    if not count:
        return {"independent_targets": 0, "passes": False}
    diff = Counter(a-b for a, b, _ in records)
    ci = interval(diff[1], diff[-1], count)
    out = {"independent_targets": count, "paired_difference": (diff[1]-diff[-1])/count,
           "simultaneous_95_percent_interval": ci, "passes": count >= 30 and ci[0] > 0}
    for i, key in enumerate(["policy", "random"]):
        items = [r[key] for _, _, r in records]
        rmsd = [r["representative_rmsd_A"] for r in items if r["representative_rmsd_A"] is not None]
        out[key] = {"recovery": sum(row[i] for row in records)/count,
                    "valid_sites": sum(len(r["valid"]) for r in items),
                    "clashes": sum(r["clashes"] for r in items),
                    "rmsd_n": len(rmsd), "median_rmsd_A": median(rmsd) if rmsd else None,
                    "total_seconds": sum(r["seconds"] for r in items)}
    return out


def evaluate(manifest, results):
    require(manifest["version"] == VERSION, "policy version")
    splits, targets, groups, samples = {}, {}, set(), defaultdict(list)
    for case in manifest["cases"]:
        acc, group, split, arm = (case[k] for k in ("accession", "homology_group", "split", "arm"))
        require(arm in ARMS and split in ("development", "holdout") and group and acc, "case")
        require(splits.setdefault(group, split) == split and
                targets.setdefault(acc, group) == group, "sequence group leakage")
        if split == "development":
            continue
        require((arm, group) not in groups, "duplicate independent target")
        groups.add((arm, group))
        require(case["reference_pdb"] and case["reference_ligand"] and case["mapping_digest"]
                and case["af2_standard_passed"] == 0, "independent reference")
        require(type(case["budget"]) is int and 1 <= case["budget"] <= 3 and
                len(set(case["pool"])) == len(case["pool"]) and case["random_seed"] is not None,
                "frozen pool, budget and randomization")
        record = results[arm + "/" + acc]
        require(all(type(k) is int and k > 0 for k in case["pool"]) and
                all(type(k) is int and k > 0 for k in case["reference_sites"]), "mapped IDs")
        expected = random.Random(case["random_seed"]).sample(sorted(case["pool"]), case["budget"])
        require(record["random"]["attempted"] == expected, "random baseline")
        a = measure(record["policy"], case)
        b = measure(record["random"], case)
        samples[arm].append((a, b, record))
    require(len(groups) == len(results), "unregistered or missing result")
    return {arm: summarize(samples[arm]) for arm in ARMS}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", action="store_true")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--results", type=Path)
    args = parser.parse_args()
    if bool(args.manifest) != bool(args.results):
        parser.error("Supply both the frozen manifest and paired results")
    report = {"version": VERSION, "arms": {a: summarize([]) for a in ARMS}}
    if args.inventory:
        report["inventory"] = inventory()
    if args.manifest:
        raw = args.manifest.read_bytes()
        observed = args.results.read_bytes()
        results = json.loads(observed)
        digest = hashlib.sha256(raw).hexdigest()
        require(results["manifest_sha256"] == digest, "frozen manifest digest")
        report.update(manifest_sha256=digest, results_sha256=hashlib.sha256(observed).hexdigest(),
                      arms=evaluate(json.loads(raw), results["pairs"]))
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
