"""Version 4 evidence policy. Re-evaluate only when building a new snapshot."""

from collections import Counter, deque

ROUTES = {"systemic": "전신·경구", "dermal": "피부 국소"}
GRADES = {
    "A": "우선 후보",
    "B": "일반 후보",
    "C": "검토 후보",
    "U": "근거 부족",
    "D": "고위험 예측",
    "E": "확인된 우려",
}
CORE = ("ames", "dili", "herg_karim")
SKIN = ("skin_reaction", "hppt", "skin_irritation")
AUX = ("carcinogens_lagunin", "cytotoxicity")
CYP = ("cyp3a4_veith", "cyp2d6_veith", "cyp2c9_veith")
LABELS = {
    "ames": "Ames",
    "clinical_failure": "ClinTox",
    "dili": "간독성",
    "herg_karim": "hERG 차단",
    "skin_reaction": "피부 감작성 (TDC)",
    "hppt": "피부 감작성 (HPPT)",
    "skin_irritation": "피부 자극성 (GHS)",
    "cytotoxicity": "세포독성 (ATG XTT)",
    "carcinogens_lagunin": "발암성",
    **{key: key.split("_")[0].upper() + " 억제" for key in CYP},
}
GRADE_ORDER = {g: i for i, g in enumerate(GRADES)}


def route_for(category):
    return "dermal" if category in {"skin", "dermal", "cosmetic"} else "systemic"


def assess(row, route):
    dermal = route == "dermal"
    primary = CORE + (SKIN if dermal else ())
    endpoints = primary + AUX + (() if dermal else CYP) + ("clinical_failure",)
    tests = row["tox"]
    warnings, uncertain, review, exclude, high, known, predicted = (
        [],
        [],
        [],
        [],
        [],
        [],
        [],
    )
    for key in endpoints:
        label = LABELS[key]
        values = tests.get(key, [])
        if len(values) > 1:
            review.append(label + " 기록 상충")
        elif values == [1]:
            if key == "clinical_failure":
                review.append("ClinTox 독성 표시")
            elif key == "ames" or key in SKIN:
                exclude.append(label + " 양성")
            elif key == "dili" and any(
                e["concern"].lower().startswith("vmost")
                for e in row.get("dilirank", [])
            ):
                exclude.append("간독성 양성 및 DILIrank 최상위 우려 명칭 일치")
            else:
                warnings.append(label + " 양성")
        elif values == [0] and key in primary:
            known.append(label)
        elif not values and key != "clinical_failure":
            p = row.get("predictions", {}).get(key)
            if not p or not p["domain"]:
                uncertain.append(label)
                continue
            if p["high"] and key in primary:
                high.append(label + " 두 모델 고위험")
            elif p["warning"] and (key in primary or max(p["rf"], p["hgb"]) >= 0.80):
                warnings.append(label + " 예측 경고")
            elif key in primary:
                if p["supports_priority"]:
                    predicted.append(label)
                else:
                    uncertain.append(label)
    if dermal and {tuple(tests.get(k, [])) for k in ("hppt", "skin_reaction")} == {
        (1,),
        (0,),
    }:
        review.append("피부 감작성 출처 간 상충")
        exclude = [msg for msg in exclude if not msg.startswith("피부 감작성")]
    for entry in row.get("dilirank", []):
        if not entry["concern"].lower().startswith("vno"):
            warnings.append("DILIrank 명칭 일치 · " + entry["concern"])
    notes = []
    if row["logS"] < -6:
        notes.append("logS < −6")
    if not dermal and row["ro5"]:
        notes.append(f"경구 물성 위반 {row['ro5']}개")
    if row.get("unspecified"):
        notes.append("입체정보 미지정")
    if row.get("interference"):
        notes.append("PAINS 간섭 경고")
    route_evidence = {LABELS[k] for k in (SKIN if dermal else CORE)}
    grade = (
        "E"
        if exclude
        else "D"
        if high
        else "C"
        if review or warnings
        else "A"
        if route_evidence.intersection(known)
        else "B"
        if route_evidence.intersection(predicted)
        else "U"
    )
    return {
        "route": route,
        "grade": grade,
        "label": GRADES[grade],
        "exclude": exclude,
        "review": review,
        "warnings": high + warnings,
        "uncertain": uncertain,
        "measured_negative": known,
        "predicted_below_alert": predicted,
        "notes": notes,
    }


def reasons(row, level):
    a = row["assessment"]
    flags = list(a["exclude"]) + list(a["review"])
    if a["grade"] == "D" and level != "loose":
        flags.extend(a["warnings"])
    if level == "strict" and a["grade"] in ("C", "U"):
        flags.extend(a["warnings"] or (["독성 근거 부족"] if not flags else []))
    if row["logS"] < (-5 if level == "strict" else -7):
        flags.append("예측 수용해도")
    if a["route"] == "systemic" and row["ro5"] > (0 if level == "strict" else 2):
        flags.append("경구 물성 범위")
    return flags


def description(route, level):
    grades = {"strict": "A·B", "standard": "A·B·C·U", "loose": "A·B·C·U·D"}[level]
    rules = [
        ROUTES[route],
        grades + " 포함",
        "E 제외 · 상충·ClinTox 표시 보류",
        "logS ≥ −5" if level == "strict" else "logS ≥ −7 (−6 미만 경고)",
    ]
    if route == "systemic":
        rules.append("경구 물성 위반 " + ("0개" if level == "strict" else "≤ 2개"))
    return " · ".join(rules + ["SA 참고", "PAINS는 간섭 경고"])


def priority(row):
    a = row["assessment"]
    return (GRADE_ORDER[a["grade"]], not bool(row.get("human_use")), len(a["notes"]))


def ordered(rows, diverse_order):
    # One interleaved order for all prefix sizes. Never backfill with a held row.
    buckets = [
        deque(diverse_order([r for r in rows if r["assessment"]["grade"] in group]))
        for group in ("AB", "C", "U", "D")
    ]
    pattern = (0, 0, 0, 1, 0, 0, 0, 0, 0, 2, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0)
    for i in range(len(rows)):
        wanted = buckets[pattern[i % len(pattern)]]
        yield (wanted or next(bucket for bucket in buckets if bucket)).popleft()


def freeze(rows, categories, profiles, diverse_order):
    panels = {}
    positions = {r["id"]: i for i, r in enumerate(rows)}
    for route in ROUTES:
        assessed = [dict(r, assessment=r["assessments"][route]) for r in rows]
        for category in categories:
            subset = [r for r in assessed if category in r["tags"]]
            for level in profiles:
                eligible, removed = [], []
                for r in subset:
                    flags = reasons(r, level)
                    if flags:
                        removed.append([positions[r["id"]], flags])
                    else:
                        eligible.append(r)
                panel = list(ordered(eligible, diverse_order))
                panels[f"{category}/{level}/{route}"] = {
                    "order": [positions[r["id"]] for r in panel],
                    "excluded": removed,
                    "grades": Counter(r["assessment"]["grade"] for r in panel),
                }
    return panels


def audit(rows, panels):
    """Compare the same base population with and without prediction-only holds."""
    findings = {}
    for key, panel in panels.items():
        category, level, route = key.split("/")
        wanted = {i for i, r in enumerate(rows) if category in r["tags"]}
        accepted = panel["order"]
        removed = {i for i, _ in panel["excluded"]}
        if (
            len(accepted) + len(panel["excluded"]) != len(wanted)
            or set(accepted) | removed != wanted
            or set(accepted) & removed
        ):
            raise ValueError("패널 포함·제외 내역 불일치 " + key)
        if level != "standard":
            continue
        before, after = set(), set()
        prediction_only = 0
        for i in wanted:
            row = rows[i]
            assessment = row["assessments"][route]
            if i not in removed:
                after.add(row["scaffold"])
            if assessment["grade"] == "D" and not reasons(
                dict(row, assessment=assessment), "loose"
            ):
                prediction_only += 1
                before.add(row["scaffold"])
        before.update(after)
        retention = len(after) / len(before) if before else None
        findings[key] = {
            "eligible": len(accepted),
            "prediction_only_holds": prediction_only,
            "scaffolds": len(after),
            "before_prediction": len(before),
            "retention": retention,
            "retention_target_met": retention is not None and retention >= 0.90,
        }
    return findings
