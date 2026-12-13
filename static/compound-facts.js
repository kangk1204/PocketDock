"use strict";
function poseText(view, metrics) {
  const m = view.winner ? metrics : view;
  const rmsd = m.pose_rmsd_median_A;
  const count = m.pose_rmsd_n;
  return [
    (view.winner ? "대표 포즈" : "비교 포즈") + " · " + view.energy.toFixed(2) + " kcal/mol",
    "접촉 " + (m.contacts ?? "미기록") + " / 충돌 " + (m.clashes ?? "미기록"),
    rmsd != null ? "포즈 간 RMSD 중앙값 " + rmsd.toFixed(2) + " Å" + (count != null ? " · " + count + "개 비교" : "")
      : m.poses === 1 ? "포즈 1개 · RMSD 비교 불가" : "RMSD 미산출",
  ].join("\n");
}

function scoreContextText(r) {
  const lines = [];
  if (r.vina_le != null)
    lines.push("Vina LE " + r.vina_le.toFixed(3) + " · −Vina 점수 ÷ 중원자 " + r.heavy_atoms + "개");
  if (r.site_n != null) {
    const group = "같은 구조·포켓에서 입력과 일치한 " + r.site_n + "종";
    lines.push(r.site_z == null ? group + (r.site_n === 1 ? " · 비교 대상 없음" : " · 모두 같은 점수") :
      group + " · 평균 " + r.site_mean.toFixed(2) + " kcal/mol" +
      "\n상대 점수 " + (r.site_z > 0 ? "+" : "") + r.site_z.toFixed(2) +
      " · 양수이면 평균보다 낮은 Vina 점수입니다.");
  }
  if (r.standard_exclusions?.length)
    lines.push("표준 필터에서 제외되는 이유 · " + r.standard_exclusions.join(", "));
  return lines;
}

function auditText(r) {
  const grade = r.tier === "quarantined" ? "격리 · 순위 제외" : r.tier === "review" ? "검토 필요" : r.pose_key ? "입력·포즈 일치" : "입력 검토";
  return [grade,
    ...(r.pocket_rank ? ["동일 포켓 " + r.pocket_rank + "위"] : []),
    ...scoreContextText(r),
    ...r.warnings, r.interference == null ? "PAINS 미검토" :
      r.interference.length ? "PAINS 간섭 경고 · " + r.interference.join(", ") : "PAINS 경고 없음",
  ].join("\n");
}
function identityText(r) {
  return ["입력 · " + r.input_smiles, r.cid,
    r.offer.smiles && r.offer.smiles !== r.input_smiles && "공급사 원문 · " + r.offer.smiles + "\n표준화 과정에서 염, 전하 또는 표기 방식이 달라질 수 있습니다.",
    r.pose_key && "대표 포즈 · " + r.pose_smiles, r.pose_key,
    "공급사 수용해도 (mM) · " + (r.offer.water ?? "미기재")].filter(Boolean).join("\n");
}
function stereoText(r) {
  const review = r.stereo;
  if (!review) return r.unspecified ? "입체정보 미지정" : "교차 검토 전";
  const parts = [review.status];
  if (review.unassigned) parts.push(review.unassigned + "곳 미지정");
  if (review.chembl) parts.push("ChEMBL 36 동일 키 " + review.chembl);
  if (review.related_keys) parts.push("같은 연결 구조의 다른 키 " + review.related_keys + "건");
  if (review.unassigned) parts.push("생성된 입체배치가 제품과 다를 수 있습니다. 구매 전 확인하세요.");
  return parts.join(" · ");
}
const endpointNames = {
  ames: "Ames", clinical_failure: "ClinTox", herg_karim: "hERG 차단", dili: "간독성",
  carcinogens_lagunin: "발암성", cytotoxicity: "세포독성 (ATG XTT)",
  skin_reaction: "피부 감작성 (TDC)", hppt: "피부 감작성 (HPPT)", skin_irritation: "피부 자극성 (GHS)",
  cyp3a4_veith: "CYP3A4 억제", cyp2d6_veith: "CYP2D6 억제", cyp2c9_veith: "CYP2C9 억제",
};
function gradeText(r) {
  const a = r.assessment;
  return a ? a.grade + " · " + a.label + (r.tox_rank ? " · 독성 우선 " + r.tox_rank + "위" : "") : "";
}
function offerNote(o) {
  return [o.checked + " UTC 기준", o.stale && "재확인 필요", o.purity && "순도 " + o.purity,
    o.pack && "포장 " + o.pack, o.price && "가격 " + o.price].filter(Boolean).join(" · ");
}
function toxText(r) {
  const assays = { 0: "음성", 1: "양성", "0,1": "상충", "1,0": "상충" };
  const clinical = { 0: "독성 표시 없음", 1: "독성 표시 있음", "0,1": "기록 상충", "1,0": "기록 상충" };
  const a = r.assessment;
  if (a) {
    const measured = [], predicted = [];
    for (const [key, name] of Object.entries(endpointNames)) {
      const record = r.tox[key];
      if (record?.length)
        measured.push(name + " · " + (key === "clinical_failure" ? clinical : assays)[record]);
      const p = r.predictions?.[key];
      if (!p) continue;
      const state = !p.domain ? (p.warning ? "범위 밖 · 경고 참고" : "범위 밖") :
        p.high ? "고위험 일치" : p.warning ? "경고" : p.supports_priority ? "경고 미만" : "검증 부족";
      predicted.push(name + " " + p.rf.toFixed(3) + " / " + p.hgb.toFixed(3) +
        " · 유사도 " + p.similarity.toFixed(2) + " · " + state);
    }
    return [gradeText(r) + " · " + (a.route === "dermal" ? "피부 국소" : "전신·경구"),
      ...a.exclude, ...a.review, ...a.warnings, ...a.notes,
      a.uncertain.length && "미평가·범위 밖·검증 부족 · " + a.uncertain.join(", "),
      r.human_use?.length && "사용 근거 · " + r.human_use.join(", "),
      "【연결된 시험·분류 기록】", ...(measured.length ? measured : ["미수록"]),
      ...(r.dilirank || []).map(e => "DILIrank 명칭 일치 · " + e.name + " " + e.id + " " + e.concern),
      "【모델 예측 RF / HGB】", ...predicted, "모델 " + r.model_version,
      "인체 안전 확률이 아닙니다. 범위 밖 예측은 등급에서 제외합니다."].filter(Boolean).join("\n");
  }
  return [
    "Ames (TDC) " + (assays[r.tox.ames] || "미평가"),
    "피부 감작성 (TDC) " + (assays[r.tox.skin_reaction] || "미평가"),
    "ClinTox " + (clinical[r.tox.clinical_failure] || "미수록"),
  ].join("\n");
}
const concentration = new Intl.NumberFormat("ko-KR", { maximumSignificantDigits: 2 });
function propertyText(r) {
  const micromolar = r.solubility_uM ?? (r.logS == null ? null : 10 ** (r.logS + 6));
  return [
    micromolar == null ? "예측 수용해도 미산출" : "예측 수용해도 약 " + concentration.format(micromolar) + " µM" + (r.logS == null ? "" : " (logS " + r.logS + ")"),
    "약물 유사도 QED " + (r.qed == null ? "미산출" : r.qed.toFixed(2) + " / 1"),
    "경구 물성 위반 " + (r.ro5 == null ? "미수록" : r.ro5 + " / 4개"),
    "합성 난이도 SA " + (r.sa == null ? "미산출" : r.sa.toFixed(1) + " / 10"),
  ].join("\n");
}

function smartSiteName(site) {
  return [site.kind, site.sid.toUpperCase(), site.method, site.label, "#" + site.pocket].join(" · ");
}
function smartEvidence(site) {
  const observed = site.method === "BioLiP2" || site.reference_contacts != null;
  const facts = [
    site.inspected + "개 검사, " + site.qualified + "개 통과",
    observed ? "관찰 리간드 접촉 잔기 " + (site.reference_contacts == null ? "미기록" : site.reference_contacts + "개")
      : "예측 포켓 점수 " + (site.score == null ? "미기록" : site.score.toFixed(3)),
    "표적 잔기 " + site.target_residues + "/" + site.residues,
  ];
  if (site.limit) facts.push("최대 " + site.limit + "개 검사 · " + site.quality_limit + "개 통과 시 종료");
  for (const [reason, count] of Object.entries(site.excluded || {})) facts.push(reason + " " + count + "건 제외");
  if (site.resolution) facts.push("해상도 " + site.resolution + " Å");
  if (site.rfree) facts.push("R-free " + site.rfree.toFixed(3));
  if (site.mean_plddt) facts.push("평균 pLDDT " + site.mean_plddt);
  if (site.unavailable) facts.push("구조 조회 실패 " + site.unavailable + "개");
  facts.push(observed ? "관찰된 접촉 부위" : "예측 부위 · 실험 결합 미확인");
  facts.push("검사한 후보 안에서 선정했습니다. 의도한 작용 부위인지 확인하세요.");
  return facts.join(" · ");
}
