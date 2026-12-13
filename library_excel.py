"""Excel export of the saved results for one library screening run."""

import json
import pocket_policy
from collections import Counter
from datetime import date
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, Cell
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from library_catalog import CATEGORIES, PROFILES
from library_curation import ROUTES, LABELS
from library_search import reportable_replay
from runtime_paths import VERSION
from receptor_context import columns as context_columns

METRICS = {
    "pose_rmsd_median_A": "포즈 간 RMSD 중앙값 (Å)",
    "pose_rmsd_n": "RMSD 비교 수",
    "poses": "통과 포즈 수",
    "contacts": "접촉 잔기 수",
    "clashes": "충돌 쌍 수",
    "polar": "극성 접촉 후보 쌍 수",
    "min_A": "최단 거리 (Å)",
}
STATES = {
    "accepted": "통과",
    "excluded": "품질 제외",
    "failed": "실패",
    "unsearched": "미탐색",
}


def append_row(sheet, values):
    cells = []
    for value in values:
        if isinstance(value, str):
            cell = Cell(sheet, value=ILLEGAL_CHARACTERS_RE.sub("", value))
            cell.data_type = "s"  # Keep supplier text and SMILES literal in Excel.
            cells.append(cell)
        else:
            cells.append(value)
    sheet.append(cells)


CURATION_HEADERS = [
    "적용 경로", "독성 등급", "독성 우선 순위", "독성 검토 사유", "적용 범위 밖·자료 부족",
    "물성·구조 참고", "인체 사용 근거", "DILIrank 2.0 명칭 대조", "모델 버전",
    "재고 상태", "순도", "포장", "가격",
    *[label + " · 기록" for label in LABELS],
    *[label + " · RF / HGB / 유사도 / 상태" for k, label in LABELS.items() if k != "clinical_failure"],
]


def curation_values(row, offer):
    a = row.get("assessment") or {}
    flags = [msg for k in ("exclude", "review", "warnings") for msg in a.get(k, [])]
    predictions, evidence = [], []
    for key in LABELS:
        measured = row.get("tox", {}).get(key, [])
        states = {(0,): "음성", (1,): "양성"}
        if key == "clinical_failure":
            states = {(0,): "표시 없음", (1,): "독성 표시"}
        evidence.append(states.get(tuple(measured), "상충" if measured else "미수록"))
        if key == "clinical_failure":
            continue
        pred = row.get("predictions", {}).get(key)
        if pred:
            if not pred["domain"]:
                status = "범위 밖 · 경고 참고" if pred["warning"] else "범위 밖"
            elif pred["high"] or pred["warning"]:
                status = "고위험 일치" if pred["high"] else "경고"
            else:
                status = "경고 미만" if pred.get("supports_priority") else "검증 부족"
            predictions.append(f"{pred['rf']:.3f} / {pred['hgb']:.3f} / {pred['similarity']:.3f} / {status}")
        else:
            predictions.append("기록 참조" if measured else "미산출")
    return [
        ROUTES.get(a.get("route")), a.get("grade"), row.get("tox_rank"), " / ".join(flags),
        " / ".join(a.get("uncertain", [])), " / ".join(a.get("notes", [])), " / ".join(row.get("human_use", [])),
        " / ".join(f"{e['id']} {e['concern']}" for e in row.get("dilirank", [])), row.get("model_version"),
        "구매 보류" if offer["review"] else "재확인 필요" if offer.get("stale") else "확인일 기준",
        offer.get("purity"), offer.get("pack"), offer.get("price"), *evidence, *predictions,
    ]


def member_workbook(rows, *, version, category, profile, panel_size, excluded, query, sort, direction,
                    route=None, grade=None, held=False):
    """One row per displayed compound, including the product matched by the search."""
    book = Workbook()
    sheet = book.active
    sheet.title = "화합물 목록"
    headers = [
        "화합물", "공급사", "SKU", "재고 기준일", "SA", "예측 logS", "약물 유사도 QED",
        "판정", "제외 사유", "제품명", "제품 확인", "제품 URL", "InChIKey", "SMILES",
        "분자량", "cLogP", "TPSA", "회전결합", "구조 군집", "파마코포어 군집", *CURATION_HEADERS,
    ]
    append_row(sheet, headers)
    for row in rows:
        offer = row["offers"][row["matched_offer"]]
        checked = offer.get("checked")
        if checked:
            try:
                checked = date.fromisoformat(checked)
            except ValueError:
                pass  # Keep the original text for older catalogues.
        append_row(sheet, [
            row["name"], offer["vendor"], offer["sku"], checked,
            row.get("sa"), row.get("logS"), row.get("qed"),
            ("보류" if row.get("assessment") and not row["assessment"]["exclude"] else "제외") if excluded else "포함",
            ", ".join(row.get("reasons") or []), offer.get("name"),
            "구매 보류" if offer["review"] else "표준화 구조 일치", offer.get("url"),
            row["id"], row["smiles"], row.get("mw"), row.get("logP"), row.get("tpsa"),
            row.get("rot"), row.get("group"), row.get("pharm_group"), *curation_values(row, offer),
        ])
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = sheet.dimensions
    info = book.create_sheet("목록 조건")
    names = {"name": "화합물", "supplier": "조달처 · SKU", "checked": "재고 기준일",
             "sa": "SA", "logS": "예측 logS", "qed": "약물 유사도 QED", "decision": "판정"}
    order = "기본 순서" if sort == "default" else names[sort] + (" 오름차순" if direction == "asc" else " 내림차순")
    for pair in [
        ("항목", "내용"), ("목록", "보류" if held else "보류·제외" if excluded else "포함된 화합물"),
        ("적용 경로", ROUTES.get(route)), ("등급 필터", grade or "전체"),
        ("저장한 화합물 수", sheet.max_row - 1), ("카테고리", CATEGORIES[category]),
        ("필터 강도", PROFILES[profile]), ("선택 패널 크기", panel_size),
        ("검색어", query or "전체"), ("정렬", order), ("라이브러리 버전", version),
        ("등급 해석", "A·B 우선, C 검토, U 근거 부족, D 고위험 예측, E 확인된 우려. 실험·분류 기록과 예측값을 구분하세요."),
        ("예측값", "RF 및 HGB의 보정 예측값, 가장 유사한 학습 구조와의 유사도, 경고 상태입니다. 인체 안전 확률이 아닙니다."),
        ("제품 정보", "화면에서 선택된 제품을 화합물당 하나씩 표시합니다. 재고는 확인일 기준입니다."),
        ("빈칸", "값이 없거나 해당하지 않는 항목입니다."),
    ]:
        append_row(info, pair)
    widths = [38, 20, 16, 16, 10, 14, 19, 10, 40, 36, 22, 46, 34, 52, 13, 12, 12, 12, 14, 21] + [34] * len(CURATION_HEADERS)
    for tab, sizes in ((sheet, widths), (info, [22, 86])):
        for i, width in enumerate(sizes, 1):
            tab.column_dimensions[get_column_letter(i)].width = width
        for cell in tab[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="116D60")
        tab.row_dimensions[1].height = 24
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def archive_workbook(job, request, rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "보관 기록"
    append_row(sheet, ["실행 ID", "릴리스", "표적", "화합물 ID", "이름", "상태",
                       "Vina (kcal/mol)", "단계", "사유"])
    for row in rows:
        append_row(sheet, [job, request["version"], request["accession"], row["cid"],
                           row["name"], row["status"], row["energy"], row["stage"], row["detail"]])
    sheet.freeze_panes = "D2"
    sheet.auto_filter.ref = sheet.dimensions
    for column, width in zip("ABCDEFGHI", (36, 20, 15, 32, 34, 16, 18, 22, 50)):
        sheet.column_dimensions[column].width = width
    note = book.create_sheet("자료 범위")
    append_row(note, ["개별 제품 재고 확인을 도입하기 전의 실행입니다. 처리한 화합물만 포함합니다."])
    append_row(note, ["실행 ID", job])
    append_row(note, ["실행 당시 설정", json.dumps(request, ensure_ascii=False)])
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def replay_summary(run):
    d = json.loads(run.get("validation") or "null")
    if not reportable_replay(d):
        return ""
    scores = [s.get("recall") for s in d["runs"]]
    if any(v is None for v in scores):
        return "회수율 산출 불가"
    return (f'계층 탐색 모의 비교 · 유효 점수 {d["valid"]}종 · 같은 500종 중 {d["budget"]}종 탐색 · 전수 결과 상위 {d["top"]}종 중 '
            f'{len(scores)}회 평균 {sum(scores)/len(scores):.1%} 회수 · 실험 활성 예측 정확도와는 다른 지표입니다.')


def review_sheet(book):
    sheet = book.create_sheet("구조 검토")
    append_row(sheet, ["화합물", "화합물 ID", "구조", "포켓 ID", "대표 포즈 검토", "구분",
                       "성분", "체인", "잔기 번호", "삽입 코드", "포켓 거리 (Å)", "포즈 거리 (Å)", "겹침 (≤1.8 Å)"])
    sheet.freeze_panes = "C2"
    for i, width in enumerate([32, 31, 14, 14, 50, 22, 12, 12, 12, 12, 17, 17, 18], 1):
        sheet.column_dimensions[get_column_letter(i)].width = width
    return sheet


def review_rows(sheet, name, cid, sid, pocket, ctx):
    ctx = ctx or {}
    base = [name, cid, sid, pocket, ctx.get("summary", "미평가")]
    if not ctx.get("components"):
        append_row(sheet, base)
    for c in ctx.get("components", []):
        append_row(sheet, [*base, c["label"], c["name"], c["chain"], c["resi"], c["icode"],
                           c["pocket_A"], c["distance_A"], "예" if c["overlap"] else "아니요"])


def compound_seconds(rows):
    values = [r.get("seconds") for r in rows if r["status"] != "unsearched"]
    return sum(values) if values and None not in values else None


def result_workbook(run, rows):
    req = json.loads(run["request"])
    book = Workbook()
    results = book.active
    results.title = "화합물별 결과"
    review = review_sheet(book)
    headers = [
        "화합물",
        "대표 구조",
        "포켓 ID",
        "포켓 방법",
        "포켓 이름",
        "통과 후보 수",
        "상태",
        "Vina 점수 (kcal/mol)",
        *METRICS.values(),
        "군집",
        "선택 단계",
        "SA",
        "예측 logS",
        "Ames 시험",
        "피부 반응 시험",
        "공급사",
        "SKU",
        "재고 기준일 (UTC)",
        "제품 URL",
        "재고 근거",
        "공급 구조 SMILES",
        "분자 골격",
        "화합물 ID",
        "제외·실패 사유",
        "약물 유사도 QED (0–1)",
        "경구 물성 위반 (0–4개)",
        "예측 수용해도 (µM)",
        "ClinTox 기록 (CT_TOX)",
        "2D 파마코포어 군집",
        "파마코포어 특징 쌍 패턴 수",
        "공급사 수용해도 (mM·원문)",
        "추가 지표 출처 버전",
        "입체정보 검토",
        "미지정 입체 요소 수",
        "ChEMBL 36 동일 InChIKey",
        "도킹 입력 SMILES", "대표 포즈 InChIKey", "대표 포즈 SMILES",
        "구조 검토 등급", "동일 포켓·등급 내 순위", "확인 사항", "PAINS 간섭 경고", "수용해도 원본별 기록", "공급사 수용해도 출처 버전", "동일 포켓 순위", "제품 검토", "포즈 보관 범위",
        "입력 중원자 수", "Vina LE", "동일 포켓 비교 수", "동일 포켓 평균", "동일 포켓 표준편차", "동일 포켓 상대 점수", "표준 필터 제외 사유",
        "대표 포즈 검토", "기준 리간드", "겹침 성분", *CURATION_HEADERS,
    ]
    append_row(results, headers)
    comparisons = book.create_sheet("구조·포켓 비교")
    columns = [
        "화합물",
        "화합물 ID",
        "후보 순위",
        "구조",
        "포켓 ID",
        "포켓 방법",
        "포켓 이름",
        "Vina 점수 (kcal/mol)",
        "포즈 간 RMSD 중앙값 (Å)",
    ]
    append_row(comparisons, columns)
    for i, width in enumerate([34, 36, 14, 16, 16, 20, 20, 24, 28], 1):
        comparisons.column_dimensions[get_column_letter(i)].width = width
    comparisons.freeze_panes = "C2"
    products = book.create_sheet("공급사별 제품")
    append_row(products, ["화합물 ID", "화합물", "제품명", "공급사", "SKU", "구조 확인", "URL", "공급 구조 SMILES", "재고 기준일", "근거 자료", "재고 상태", "순도", "포장", "가격"])
    excluded = book.create_sheet("제외 사유")
    append_row(excluded, ["화합물 ID", "화합물", "상태", "선택 단계", "사유"])
    counts = Counter()
    for r in rows:
        counts[r["status"]] += 1
        metrics = json.loads(r["metrics"] or "{}") or {}
        site = (metrics.get("representative") or {}) if r["status"] == "accepted" else {}
        structure = (r["result_structure"] or "").upper() or None
        if r["status"] == "accepted":
            review_rows(review, r["name"], r["cid"], structure, r["result_pocket"], r.get("receptor_context"))
        for rank, c in enumerate(site.get("candidates", []), 1):
            append_row(
                comparisons,
                [
                    r["name"],
                    r["cid"],
                    rank,
                    c["sid"].upper(),
                    c["id"],
                    c["method"],
                    c["label"],
                    c["energy"],
                    c.get("pose_rmsd_median_A"),
                ],
            )
        if not site.get("candidates") and r["status"] == "accepted":
            append_row(comparisons, [r["name"], r["cid"], 1, structure, r["result_pocket"],
                       r["result_method"], r["result_label"], r["energy"], metrics.get("pose_rmsd_median_A")])
        for product in r["products"]:
            append_row(products, [r["cid"], r["name"], product.get("name"), product.get("vendor"),
                       product.get("sku"), "구매 보류" if product["review"] else "표준화 구조 일치",
                       product["url"], product.get("smiles"), product.get("checked"), ", ".join(product.get("source_sheets", [])),
                       "재확인 필요" if product.get("stale") else "확인일 기준", product.get("purity"), product.get("pack"), product.get("price")])
        if r["status"] not in ("accepted", "unsearched") or r["tier"] == "quarantined":
            append_row(excluded, [r["cid"], r["name"], STATES[r["status"]], r["stage"], r["detail"] or ", ".join(r["warnings"])])
        offer = r["offer"]
        tox = [
            {(0,): "음성", (1,): "양성", (0, 1): "상충"}.get(
                tuple(sorted(r["tox"].get(endpoint, []))),
                "미평가",
            )
            for endpoint in ("ames", "skin_reaction")
        ]
        clinical = {
            (0,): "독성 표시 없음",
            (1,): "독성 표시 있음",
            (0, 1): "기록 상충",
        }.get(tuple(sorted(r["tox"].get("clinical_failure", []))), "미수록")
        append_row(
            results,
            [
                r["name"],
                structure,
                r["result_pocket"],
                r["result_method"],
                r["result_label"],
                r["compared_candidates"],
                STATES[r["status"]],
                r["energy"],
                *(metrics.get(k) for k in METRICS),
                r["group"],
                r["stage"],
                r["sa"],
                r["logS"],
                *tox,
                offer["vendor"],
                offer["sku"],
                offer["checked"],
                offer["url"],
                offer["evidence"],
                offer["smiles"],
                r["scaffold"],
                r["cid"],
                r["detail"],
                r.get("qed"),
                r["ro5"],
                r["solubility_uM"],
                clinical,
                r.get("pharm_group"),
                r.get("pharm_bits"),
                offer.get("water"),
                r["property_version"],
                r.get("stereo", {}).get("status"),
                r.get("stereo", {}).get("unassigned"),
                r.get("stereo", {}).get("chembl"),
                r["input_smiles"], r["pose_key"], r["pose_smiles"],
                "격리 · 순위 제외" if r["tier"] == "quarantined" else "검토 필요" if r["tier"] == "review" else "입력·포즈 일치" if r["pose_key"] else "입력 검토",
                r["tier_rank"], " / ".join(r["warnings"]),
                "미검토" if r["interference"] is None else " / ".join(r["interference"]) or "경고 없음",
                " · ".join(f"{o['sheet']} 행 {o['row']} = {o['water'] if o['water'] is not None else '미기재'}"
                           for o in offer.get("observations", [])) or "이전 릴리스 · 개별 원문 미보관",
                r["water_version"], r["pocket_rank"], "구매 보류" if offer["review"] else "표준화 구조 일치", r["view_note"],
                r["heavy_atoms"], r["vina_le"], r["site_n"], r["site_mean"], r["site_sd"], r["site_z"],
                " / ".join(r["standard_exclusions"]), *context_columns(r.get("receptor_context")),
                *curation_values(r, offer),
            ],
        )
    review.auto_filter.ref = review.dimensions
    comparisons.auto_filter.ref = comparisons.dimensions
    results.freeze_panes = "C2"
    results.auto_filter.ref = results.dimensions
    for i, header in enumerate(headers, 1):
        results.column_dimensions[get_column_letter(i)].width = (
            36
            if header
            in {
                "화합물",
                "제품 URL",
                "재고 근거",
                "공급 구조 SMILES",
                "분자 골격",
                "화합물 ID",
                "제외·실패 사유",
            }
            else max(14, len(header) * 2)
        )

    info = book.create_sheet("실행 정보")
    append_row(info, ["항목", "값"])
    fixed = rows[0]["fixed"] if rows else {}
    for key, value in [
        ("비교 방법", "대표 구조와 포켓 ID가 같은 행끼리 동일 포켓 순위를 비교하세요."),
        ("대표 포켓", "품질을 통과한 포즈가 있을 때만 표시합니다. 실행할 때 지정한 포켓은 공통 포켓 ID에서 확인하세요."),
        ("계산 환경", json.dumps(req.get("engine"), ensure_ascii=False) if req.get("engine") else "미기록"),
        ("패널 SHA-256", run.get("panel_hash") or "미기록"),
        ("최대 화합물 수", "전체" if req["strategy"] == "full" else req.get("budget")),
        ("구조 군집", req.get("group") if req.get("group") is not None else "전체"),
        ("탐색 여백 (Å)", req.get("padding")),
        ("입력 조건 SHA-256", run.get("context") or "미기록"),
        ("보고서 버전", VERSION),
        ("포켓 검사", pocket_policy.caption(req)),
        ("검사 기준 ID", req.get("quality_policy", "미기록")),
        ("기준 버전", req.get("quality_version", "미기록")),
        ("처리 비율", f"{(len(rows)-counts['unsearched']) / len(rows):.1%}" if rows else "—"),
        ("실행 ID", run["id"]),
        ("내보낸 시각 (UTC)", run.get("exported")),
        ("실행 상태", run.get("status")),
        ("표적 UniProt", req["accession"]),
        (
            "포켓 선택 방식",
            "여러 구조·포켓 자동 비교"
            if req.get("pocket") is None
            else "지능형 공통 포켓" if req.get("smart") else "단일 포켓 고정",
        ),
        ("공통 포켓 ID", req.get("pocket")),
        ("공통 포켓 구조", (fixed.get("sid") or "").upper() or None),
        ("공통 포켓 방법", fixed.get("method")),
        ("공통 포켓 이름", fixed.get("label")),
        ("라이브러리", CATEGORIES[req["category"]]),
        ("적용 경로", ROUTES.get(req.get("route") or ((rows[0].get("assessment") or {}).get("route") if rows else None))),
        ("독성 모델 버전", rows[0].get("model_version") if rows else None),
        ("필터 강도", PROFILES[req["profile"]]),
        *([("탐색 재평가", summary)] if (summary := replay_summary(run)) else []),
        ("라이브러리 버전", req["version"]),
        (
            "추가 지표 출처",
            "QED·ClinTox·2D 파마코포어는 각 행의 출처 버전에서 동일한 표준화 구조로 연결한 값입니다.",
        ),
        ("탐색 방식", req["strategy"]),
        ("Vina 탐색 강도", req["exhaustiveness"]),
        ("Vina CPU 수", req.get("cpu", 2)),
        ("최대 동시 화합물 수", req.get("execution", {}).get("workers", 1)),
        ("CPU 설정 한도", req.get("execution", {}).get("budget")),
        ("패널 처리 경과 시간(초)", run.get("elapsed_seconds")),
        ("화합물별 처리 시간 합계(초)", compound_seconds(rows)),
        ("패널 화합물 수", len(rows)),
        ("구조 검토 등급", "입력과 대표 포즈의 구조 식별자를 대조합니다. 실제 제품의 입체구조를 보증하지 않습니다."),
        ("동일 포켓·등급 내 순위", "같은 구조와 포켓에서 품질을 통과한 결과를 검토 등급별로 나눕니다. 격리 제품은 제외합니다. Vina 점수 오름차순, 동점은 화합물 ID 순입니다."),
        ("미지정 입체정보", "생성된 입체배치는 제품과 다를 수 있습니다. 구매 전 확인하세요."),
        ("PAINS", "분석 간섭 가능성을 알리는 구조 경고입니다."),
        ("공급사 수용해도", "0은 원문 표기입니다. 미기재 또는 N/A와 구별하며 실측 여부는 별도 확인하세요."),
        *((label, counts[state]) for state, label in STATES.items()),
        (
            "예측 수용해도",
            "ESOL 계열 구조 예측. logS는 log10(mol/L)이며 −6이면 약 1 µM입니다.",
        ),
        ("약물 유사도 QED", "0–1. 높을수록 알려진 경구 약물의 물성 분포와 비슷합니다."),
        (
            "경구 물성 위반",
            "Lipinski 기준 네 가지 중 벗어난 수입니다. 0개면 네 가지가 모두 범위 안입니다.",
        ),
        ("합성 난이도 SA", "1–10. 낮을수록 분자 구조상 합성이 쉬울 것으로 예측합니다."),
        (
            "독성 근거",
            "Ames는 돌연변이원성, 피부 반응은 감작성 시험입니다. 미평가는 연결된 시험 자료가 없다는 뜻입니다.",
        ),
        (
            "ClinTox",
            "표준화한 구조에 연결된 CT_TOX 값입니다. 1은 독성 표시, 0은 표시 없음, 두 값이 함께 있으면 상충입니다. 승인 여부는 별도 항목입니다.",
        ),
        (
            "2D 파마코포어 군집",
            "기능기 쌍과 결합 경로 거리가 비슷한 구조의 묶음입니다. 군집 번호는 릴리스 안에서 비교합니다.",
        ),
    ]:
        append_row(info, [key, value])
    if choice := req.get("recommendation"):
        for reason, count in choice.get("excluded", {}).items():
            append_row(info, ["포켓 후보 제외", f"{reason} · {count}건"])
        for label, key in [
            ("검사 상한", "limit"), ("통과 후보 상한", "quality_limit"),
            ("지능형 공통 포켓 · 구조", "sid"), ("포켓 방법", "method"),
            ("포켓 이름", "label"), ("검사 후보", "inspected"), ("통과 후보", "qualified"),
            ("구조 조회 실패", "unavailable"), ("해상도 (Å)", "resolution"),
            ("R-free", "rfree"), ("평균 pLDDT", "mean_plddt"),
            ("관찰 리간드 접촉 잔기 수", "reference_contacts"), ("예측 점수", "score"),
            ("표적 잔기 수", "target_residues"), ("포켓 잔기 수", "residues"),
        ]:
            append_row(info, [label, choice.get(key)])
    info.column_dimensions["A"].width = 23
    info.column_dimensions["B"].width = 100
    guide = book.create_sheet("지표 설명")
    for pair in [
        ("지표", "해석"),
        ("동일 포켓 순위", "같은 포켓에서 통과한 대표 포즈의 점수 순서입니다. 격리 건은 제외합니다."),
        ("Vina", "도킹 예측 점수입니다. 서로 다른 구조·포켓의 순위를 실험 효능으로 해석하지 마세요."),
        ("Vina LE", "대표 Vina 점수의 부호를 바꿔 입력 중원자 수로 나눈 값입니다. 작은 분자에 유리할 수 있습니다."),
        ("동일 포켓 상대 점수", "같은 실행·구조·포켓에서 입력과 포즈가 일치한 통과 건만 사용합니다. (평균 − 대표 점수) ÷ 모집단 표준편차입니다. 표준편차가 0이면 비워 둡니다. 양수는 평균보다 낮은 Vina 점수를 뜻합니다."),
        ("표준 필터 제외 사유", "느슨한 필터로 포함된 화합물이 같은 라이브러리 버전의 표준 필터에서 제외되는 이유입니다."),
        ("구매 보류", "공급 구조와 입력 구조가 다르거나 확인되지 않았습니다."),
        ("예측 물성", "logS는 예측 수용해도, QED는 약물 유사도, SA는 합성 난이도입니다."),
        ("독성 우선 순위", "같은 구조·포켓·구조 검토 등급에서 독성 등급, 인체 사용 이력, 물성·구조 참고 수, Vina 순입니다."),
        ("예측 모델", "RF와 HGB의 보정 예측값, 학습 구조와의 최대 Tanimoto 유사도, 경고 상태입니다. 인체 안전 확률이 아닙니다."),
        ("독성 미평가", "시험 결과가 없으면 안전성을 판단할 수 없습니다."),
    ]:
        append_row(guide, pair)
    for sheet in (products, excluded, guide):
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = sheet.dimensions
        for column in sheet.columns:
            sheet.column_dimensions[column[0].column_letter].width = 90 if sheet is guide and column[0].column == 2 else 32
    info.freeze_panes = "B2"
    info.sheet_view.showGridLines = False
    for key, value in info.iter_rows(min_row=2):
        key.font = Font(bold=True, color="16685E")
        value.alignment = Alignment(wrap_text=True, vertical="center")
        info.row_dimensions[key.row].height = min(150, 20 * (1 + len(str(value.value)) // 48))
    for sheet, column in ((results, get_column_letter(headers.index("제품 검토")+1)), (products, "F")):
        if sheet.max_row > 1:
            sheet.conditional_formatting.add(f"{column}2:{column}{sheet.max_row}",
                CellIsRule(operator="equal", formula=['"구매 보류"'], fill=PatternFill("solid", fgColor="FFE1CE")))
    book.active = info
    for sheet in book:
        sheet.row_dimensions[1].height = 25
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="16685E")
    with BytesIO() as output:
        book.save(output)
        return output.getvalue()
