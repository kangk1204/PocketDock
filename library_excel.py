"""Excel export of the saved results for one library screening run."""

import json
from collections import Counter
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, Cell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from library_catalog import CATEGORIES, PROFILES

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


def result_workbook(run, rows):
    req = json.loads(run["request"])
    book = Workbook()
    results = book.active
    results.title = "화합물별 결과"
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
        "임상 독성 실패 기록 (ClinTox)",
        "2D 파마코포어 군집",
        "파마코포어 특징 쌍 패턴 수",
        "공급사 수용해도 (mM·원문)",
        "추가 지표 출처 릴리스",
    ]
    append_row(results, headers)
    comparisons = None
    if req.get("pocket") is None:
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
    counts = Counter()
    for r in rows:
        counts[r["status"]] += 1
        metrics = json.loads(r["metrics"] or "{}")
        site = metrics.get("representative", {})
        if comparisons is not None:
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
        offer = r["offer"]
        tox = [
            {(0,): "음성", (1,): "양성", (0, 1): "상충"}.get(
                tuple(sorted(r["tox"].get(endpoint, []))),
                "미평가",
            )
            for endpoint in ("ames", "skin_reaction")
        ]
        clinical = {
            (0,): "실패 표시 없음",
            (1,): "독성 실패 기록",
            (0, 1): "기록 상충",
        }.get(tuple(sorted(r["tox"].get("clinical_failure", []))), "미수록")
        append_row(
            results,
            [
                r["name"],
                site.get("structure"),
                site.get("pocket", req.get("pocket")),
                site.get("method"),
                site.get("label"),
                site.get("compared"),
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
            ],
        )
    if comparisons is not None:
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
    for key, value in [
        ("실행 ID", run["id"]),
        ("표적 UniProt", req["accession"]),
        (
            "포켓 선택 방식",
            "여러 구조·포켓 자동 비교"
            if req.get("pocket") is None
            else "단일 포켓 고정",
        ),
        ("공통 포켓 ID", req.get("pocket")),
        ("라이브러리", CATEGORIES[req["category"]]),
        ("필터 강도", PROFILES[req["profile"]]),
        ("라이브러리 버전", req["version"]),
        (
            "추가 지표 출처",
            "QED·ClinTox·2D 파마코포어는 각 행의 출처 릴리스에서 동일한 표준화 구조로 연결한 값입니다.",
        ),
        ("탐색 방식", req["strategy"]),
        ("Vina 탐색 강도", req["exhaustiveness"]),
        ("패널 화합물 수", len(rows)),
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
            "임상시험에서 독성 사유로 실패한 기록을 표시합니다. 미수록이면 연결된 자료가 없습니다.",
        ),
        (
            "2D 파마코포어 군집",
            "기능기 쌍과 결합 경로 거리가 비슷한 구조의 묶음입니다. 군집 번호는 릴리스 안에서 비교합니다.",
        ),
    ]:
        append_row(info, [key, value])
    info.column_dimensions["A"].width = 23
    info.column_dimensions["B"].width = 46
    for sheet in book:
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="16685E")
    with BytesIO() as output:
        book.save(output)
        return output.getvalue()
