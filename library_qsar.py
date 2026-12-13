"""Build-time QSAR. No model downloads, serialized estimators or network inference."""

import hashlib
from functools import lru_cache

import numpy as np
from rdkit import Chem, DataStructs
from rdkit.Chem import Crippen, Descriptors, Lipinski, rdFingerprintGenerator
from rdkit.Chem.Scaffolds import MurckoScaffold
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.model_selection import StratifiedGroupKFold
from threadpoolctl import threadpool_limits

VERSION = "RF-Morgan+HGB-RDKit-sigmoid-v2"
GEN = rdFingerprintGenerator.GetMorganGenerator(
    radius=2, fpSize=2048, includeChirality=True
)
DOMAIN = 0.30
HIGH = 0.80


@lru_cache(maxsize=40000)
def features(smi):
    mol = Chem.MolFromSmiles(smi)
    return (
        MurckoScaffold.MurckoScaffoldSmiles(mol=mol, includeChirality=False)
        or "(acyclic)",
        GEN.GetFingerprint(mol),
        [
            Descriptors.MolWt(mol),
            Crippen.MolLogP(mol),
            Descriptors.TPSA(mol),
            Lipinski.NumHDonors(mol),
            Lipinski.NumHAcceptors(mol),
            Lipinski.NumRotatableBonds(mol),
            Lipinski.RingCount(mol),
            Lipinski.NumAromaticRings(mol),
            Lipinski.FractionCSP3(mol),
            Lipinski.NumHeteroatoms(mol),
            Chem.GetFormalCharge(mol),
            *[
                sum(a.GetAtomicNum() == z for a in mol.GetAtoms())
                for z in (6, 7, 8, 9, 16, 17, 35)
            ],
        ],
    )


def split(groups, labels):
    # Keep all members of each achiral Murcko scaffold together, including analogues
    # that differ only by specified stereo. Treat acyclic molecules as one group.
    cv = StratifiedGroupKFold(n_splits=5, shuffle=True, random_state=42)
    folds = [idx for _, idx in cv.split(groups, labels, groups)]
    return np.concatenate(folds[2:]), folds[1], folds[0]


def metrics(y, mask):
    positive, negative = y == 1, y == 0
    tp = int((positive & mask).sum())
    fp = int((negative & mask).sum())
    return {
        "tp": tp,
        "fp": fp,
        "sensitivity": tp / int(positive.sum()),
        "specificity": 1 - fp / int(negative.sum()),
        "precision": tp / (tp + fp) if tp + fp else None,
    }


def evaluate(y, scores, similarities, warning):
    domain = similarities >= DOMAIN
    # Out-of-domain warnings remain visible, but cannot authorise an automatic hold.
    warn = scores.max(axis=1) >= warning
    high = domain & (scores.min(axis=1) >= HIGH)
    report = {
        "positives": int(y.sum()),
        "negatives": int((y == 0).sum()),
        "domain_fraction": float(domain.mean()),
        "warning_threshold": warning,
        "warning": metrics(y, warn),
        "hold": metrics(y, high),
        "models": [
            {"auc": float(roc_auc_score(y, p)), "brier": float(brier_score_loss(y, p))}
            for p in scores.T
        ],
    }
    # A broad warning rule may cover many test positives and still be useless.
    # Check the actual decision domain separately before allowing a grade change.
    if len(set(y[domain])) == 2:
        report["in_domain_warning"] = metrics(y[domain], warn[domain])
    report["supports_priority"] = bool(
        min(report["positives"], report["negatives"]) >= 30
        and report["warning"]["sensitivity"] >= 0.90
        and report["warning"]["specificity"] >= 0.25
        and report.get("in_domain_warning", {}).get("sensitivity", 0) >= 0.90
        and report.get("in_domain_warning", {}).get("specificity", 0) >= 0.25
        and all(m["auc"] >= 0.70 for m in report["models"])
    )
    report["can_hold"] = bool(
        report["supports_priority"]
        and report["hold"]["specificity"] >= 0.95
        and report["hold"]["tp"] >= 10
    )
    return report


def matrix(fps):
    bits = np.empty((len(fps), 2048), dtype=np.uint8)
    for i, fp in enumerate(fps):
        DataStructs.ConvertToNumpyArray(fp, bits[i])
    return bits


def predict(labels, queries):
    """Return out-of-sample predictions only. Conflicting labels are never fitted."""
    known = sorted(s for s, values in labels.items() if len(values) == 1)
    unknown = sorted(set(queries).difference(labels))
    y = np.array([next(iter(labels[s])) for s in known])
    rows = [features(s) for s in known + unknown]
    groups, fps, props = zip(*rows)
    report = {"trainable": len(y), "conflicts": len(labels) - len(y), "can_hold": False}
    if len(set(groups[: len(y)])) < 5 or min(np.sum(y == 0), np.sum(y == 1)) < 10:
        return report, {}
    train, calibration, test = split(np.array(groups[: len(y)]), y)
    if any(len(set(y[part])) != 2 for part in (train, calibration, test)):
        return report, {}
    report.update(
        train=len(train),
        calibration=len(calibration),
        test=len(test),
        split_sha256=hashlib.sha256(
            repr(
                [[known[i] for i in part] for part in (train, calibration, test)]
            ).encode()
        ).hexdigest(),
    )
    estimators = (
        RandomForestClassifier(
            n_estimators=128, min_samples_leaf=2, random_state=42, n_jobs=1
        ),
        HistGradientBoostingClassifier(
            max_iter=100, max_leaf_nodes=15, early_stopping=False, random_state=42
        ),
    )
    indices = np.concatenate([calibration, test, np.arange(len(y), len(rows))])
    probabilities = []
    with threadpool_limits(limits=1):
        for model, x in zip(estimators, (matrix(fps), np.array(props))):
            model.fit(x[train], y[train])
            raw = model.predict_proba(x[indices])[:, 1:2]
            calibrator = LogisticRegression(C=10, random_state=42).fit(
                raw[: len(calibration)], y[calibration]
            )
            probabilities.append(calibrator.predict_proba(raw)[:, 1])
    scores = np.column_stack(probabilities)
    # Choose the warning cutoff before inspecting the held-out scaffolds.
    positive = scores[: len(calibration)][y[calibration] == 1].max(axis=1)
    warning = min(0.50, max(0.25, float(np.quantile(positive, 0.08))))
    scores = scores[len(calibration) :]
    reference = [fps[i] for i in train]
    similarities = np.array(
        [
            max(DataStructs.BulkTanimotoSimilarity(fps[i], reference))
            for i in indices[len(calibration) :]
        ]
    )
    n = len(test)
    report.update(evaluate(y[test], scores[:n], similarities[:n], warning))
    estimates = {}
    for smi, (a, b), sim in zip(unknown, scores[n:], similarities[n:]):
        inside = bool(sim >= DOMAIN)
        estimates[smi] = {
            "rf": round(float(a), 5),
            "hgb": round(float(b), 5),
            "similarity": round(float(sim), 4),
            "domain": inside,
            "warning": bool(max(a, b) >= warning),
            "supports_priority": report["supports_priority"],
            "high": bool(inside and min(a, b) >= HIGH and report["can_hold"]),
        }
    return report, estimates
