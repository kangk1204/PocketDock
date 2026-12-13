"use strict";
const $ = (id) => document.getElementById(id);
const node = (tag, text = "") =>
  Object.assign(document.createElement(tag), { textContent: text });
const opt = (v, t) => new Option(t, v);
function optionLabel(id, value) {
  return Array.from($(id).options).find((option) => option.value === value)?.text || value;
}
const link = (text, url) => {
  const a = node("a", text);
  a.href = url;
  a.target = "_blank";
  a.rel = "noopener";
  return a;
};
const labels = {
  queued: "대기",
  running: "계산 중",
  paused: "중단됨", cancelled: "대기 취소",
  failed: "실패",
  complete: "완료",
  accepted: "통과",
  excluded: "품질 제외",
  unsearched: "미탐색",
};
let memberPageSize = 25;
let memberSort = "default", memberDirection = "asc", savingMembers = false;
let panelKey = "", lookupTimer;
const sortButtons = document.querySelectorAll("#memberTable [data-sort]");
let memberPage = { offset: 0, items: [], matches: 0 };
let memberIndex = -1;
let version,
  roff = 0,
  revision = 0,
  runRev = 0,
  viewRev = 0,
  job = null,
  last = null,
  timer,
  busy = false,
  submitting = false,
  panelCount = 0;
async function api(url, body, timeout) {
  const options = body === undefined
    ? { cache: "no-store" }
    : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  if (timeout) options.signal = AbortSignal.timeout(timeout);
  const response = await fetch("/api/library" + url, options);
  if (!response.ok) {
    const j = await response.json().catch(() => ({}));
    const err = Error(
      typeof j.detail === "string"
        ? j.detail
        : "입력 또는 서버 상태를 확인하세요.",
    );
    err.status = response.status;
    throw err;
  }
  return response.json();
}
function error(e) {
  $("libError").textContent = e?.message || "";
}
function accession() {
  return $("preset").value.split(":")[0] || $("targetHits").value;
}
function req() {
  return {
    version,
    category: $("category").value,
    ...($("route").value && { route: $("route").value }),
    profile: $("profile").value,
    size: +$("size").value,
    strategy: $("strategy").value,
    budget: $("strategy").value === "full" ? +$("size").value : +$("budget").value,
    accession: accession(),
    smart: $("siteMode").value === "smart",
    pocket: $("siteMode").value === "auto" ? null : +$("pockets").value,
    exhaustiveness: +$("intensity").value,
    padding: 4,
    group: $("branch").value === "" ? null : +$("branch").value,
  };
}
function lock() {
  const locked = busy || submitting;
  $("libSetup").disabled = locked;
  $("libDockSetup").disabled = locked;
  $("estimate").hidden = locked;
  $("libLaunch").hidden = locked;
  $("useRelease").disabled = locked;
}
function updateMemberNavigation(loading = false) {
  const { offset, items, matches } = memberPage;
  const position = offset + memberIndex;
  $("memberRows").inert = loading;
  $("memberTable").setAttribute("aria-busy", String(loading));
  $("memberJump").disabled = loading || matches <= memberPageSize;
  $("saveMembers").disabled = loading || !matches || savingMembers;
  $("saveMembers").querySelector("span").textContent = savingMembers ? "엑셀 준비 중…" :
    !loading && matches ? "엑셀 저장 · " + matches.toLocaleString() + "종" : "엑셀 저장";
  const limits = [
    [$("prev"), offset === 0],
    [$("next"), offset + items.length >= matches],
    [$("prevCompound"), memberIndex < 0 || position === 0],
    [$("nextCompound"), memberIndex < 0 || position + 1 >= matches],
  ];
  for (const [button, atLimit] of limits) {
    button.disabled = atLimit;
    // Keep keyboard focus on the navigation button while another page loads.
    button.setAttribute("aria-disabled", String(loading || atLimit));
  }
}
function stockCheck(release, cid, offer) {
  const group = node("span");
  const check = node("button", "재고 표기 다시 확인");
  check.className = "textbtn";
  check.type = "button";
  const status = node("span");
  status.setAttribute("role", "status");
  group.append(check, " ", status);
  check.onclick = async () => {
    check.disabled = true;
    status.textContent = "공급사 조회 중";
    try {
      const url = [release, cid, offer.sku].map(encodeURIComponent).join("/");
      const latest = await api("/stock/" + url + "?vendor=" + encodeURIComponent(offer.vendor), {});
      status.textContent = latest.confirmed
        ? latest.checked + " UTC · 재고 표기 확인" + (latest.purity ? " · 순도 " + latest.purity : "")
        : "재고 확인 불가 · 구매 보류";
    } catch (e) { status.textContent = e.message; }
    finally { check.disabled = false; }
  };
  return group;
}
function detail(index) {
  const r = memberPage.items[index];
  memberIndex = index;
  for (const [i, button] of $("memberRows").querySelectorAll("button").entries())
    button.setAttribute("aria-pressed", String(i === index));
  $("compoundDetail").hidden = false;
  $("compoundName").textContent = r.name;
  const position = memberPage.offset + index + 1;
  $("compoundPosition").textContent =
    memberPage.matches.toLocaleString() + "종 중 " + position.toLocaleString() + "번째";
  updateMemberNavigation();
  const box = $("compoundBody");
  box.replaceChildren();
  const img = node("img");
  img.alt = r.name + " 2D 구조";
  img.src = "/api/library/depict/" + version + "/" + r.id;
  box.append(
    img,
    node("p", r.id + " · " + r.smiles),
    node(
      "p",
      "분자량 " +
        r.mw +
        " · cLogP " +
        r.logP +
        " · TPSA " +
        r.tpsa +
        " · 회전결합 " +
        r.rot +
        " · " +
        stereoText(r),
    ),
    Object.assign(node("p", propertyText(r)), { className: "property-values" }),
    Object.assign(node("p", toxText(r)), { className: "property-values" }),
    node(
      "p",
      "구조 군집 " +
        r.group +
        " / 하위 " +
        r.leaf +
        (r.pharm_group == null
          ? (r.pharm_bits === 0 ? " · 2D 파마코포어 특징 쌍 없음" : "")
          : " · 2D 파마코포어 군집 " + r.pharm_group + " (특징 쌍 패턴 " + r.pharm_bits + "개)") +
        (r.neighbors.length ? " · 대표 파마코포어가 유사한 구조 군집 " + r.neighbors.join(", ") : ""),
    ),
  );
  for (const a of r.offers) {
    const p = node("p");
    p.append(
      a.name ? a.name + " · " : "",
      a.review ? a.vendor + " · " + a.sku + " · 구매 보류 (공급 구조 확인 필요)" : link(a.vendor + " · " + a.sku, a.url),
      " · " + offerNote(a) + " · ",
      a.evidence.startsWith("https://")
        ? link("공급사 재고 목록", a.evidence)
        : a.evidence,
    );
    if (!a.review) p.append(" ", stockCheck(version, r.id, a));
    if (a.water != null) p.append(" · 공급사 수용해도(mM 원문) " + a.water);
    if (a.observations?.length) {
      const sources = node("small", a.observations.map(o =>
        o.sheet + " 행 " + o.row + " · " + (o.water ?? "미기재")).join(" / "));
      p.append(node("br"), sources);
    }
    if (a.smiles !== r.smiles)
      p.append(node("small", "공급 구조 SMILES · " + a.smiles));
    box.append(p);
  }
  if (r.skin_label) box.append(link("피부 국소 사용 근거 라벨", r.skin_label));
  const sheets = [...new Set(r.offers.flatMap((a) => a.source_sheets || []))];
  if (sheets.length) box.append(node("p", sheets.join(" / ")));
  if (r.coconut)
    box.append(
      link(
        "COCONUT · " + r.coconut,
        "https://coconut.naturalproducts.net/compounds/" +
          encodeURIComponent(r.coconut),
      ),
      " ",
    );
  if (r.chembl)
    box.append(
      link(
        "ChEMBL · " + r.chembl,
        "https://www.ebi.ac.uk/chembl/explore/compound/" +
          encodeURIComponent(r.chembl),
      ),
      " ",
    );
  if (r.inci)
    box.append(
      link(
        "EU 성분명 · " + r.inci,
        "https://eur-lex.europa.eu/eli/dec_impl/2025/1175/oj/eng",
      ),
    );
  if (r.interference?.length)
    box.append(
      node("p", "분석 간섭 구조 경고 (PAINS) · " + r.interference.join(", ")),
    );
}
let estimateRev = 0;
function clearEstimate(message = "") {
  $("libLaunch").disabled = true;
  $("sampleHint").hidden = true;
  setText("estimate", message);
  return ++estimateRev;
}
async function estimate() {
  const rev = clearEstimate(), p = req();
  $("budget").disabled = p.strategy === "full";
  $("budgetHelp").textContent = p.strategy === "full"
    ? "전수 도킹은 전체를 처리합니다. 수를 제한하려면 다양성 표본 또는 계층 탐색을 선택하세요."
    : p.strategy === "hierarchy" ? "계층 탐색은 상위 후보를 놓칠 수 있습니다. 전체 후보를 비교하려면 전수 도킹을 선택하세요."
    : "구조 다양성을 고려해 최대 화합물 수만큼 선택합니다.";
  if (stopSiteWait) return;
  if (p.strategy !== "full" && !$("budget").validity.valid) {
    setText("estimate", "최대 화합물 수는 1~100,000 사이의 정수로 입력하세요.");
    return;
  }
  if (!$("intensity").validity.valid) {
    setText("estimate", "탐색 강도는 1~32 사이의 정수로 입력하세요.");
    return;
  }
  if (p.accession && (panelScope?.accession !== p.accession || !panelScope.passed)) {
    $("estimate").textContent = panelScope?.passed === 0 ? "사전 통과 0개 · 다른 표적을 선택하세요." : "표적의 사전 검사를 확인하세요.";
    return;
  }
  const exclusion = p.pocket && $("pockets").selectedOptions[0]?.dataset.exclusion;
  if (exclusion) {
    $("estimate").textContent = "사전 제외 · " + exclusion + ". 다른 포켓을 선택하세요.";
    return;
  }
  if (
    (p.pocket !== null && !p.pocket) ||
    !p.accession ||
    !panelCount
  ) {
    $("estimate").textContent = p.smart && !p.pocket ? "공통 포켓을 선택하면 실행할 수 있습니다." : "패널과 유효한 표적·포켓을 선택하세요.";
    return;
  }
  try {
    setText("estimate", "선택한 조건으로 계산 시간을 확인하고 있습니다…");
    const d = await api("/estimate", { ...p, request_id: crypto.randomUUID() }, 30000);
    if (rev !== estimateRev) return;
    const unavailable =
      p.strategy === "hierarchy" && d.total > 500 && !d.validated;
    $("estimate").textContent = unavailable
      ? "계층 탐색은 500종 이하로 설정하세요. 더 큰 패널은 전수 도킹을 선택하세요."
      : optionLabel("strategy", p.strategy) + " · " + d.total.toLocaleString() +
        "종 중 " + d.attempts.toLocaleString() + "종 도킹 · " +
        (p.pocket ? "공통 포켓 1개 · " : "최대 3개 포켓 · ") +
        (d.execution?.workers > 1 ? "최대 " + d.execution.workers + "종 동시 계산 · " :
          d.execution ? "순차 계산 · " : "") +
        (d.range_minutes
          ? "예상 시간 약 " + d.range_minutes.join("–") + "분"
          : "계산이 시작되면 예상 시간이 표시됩니다.");
    if (d.total && p.strategy !== "full") {
      $("sampleHint").hidden = false;
      setText("sampleHint", "표본 탐색 · " + (100*d.attempts/d.total).toFixed(1) +
        "% 계산 예정. 선택되지 않은 후보는 평가되지 않습니다.");
    }
    $("libLaunch").disabled = unavailable || !d.attempts;
  } catch (e) {
    if (rev === estimateRev) setText("estimate", "실행 조건을 확인하지 못했습니다. " + e.message);
  }
}
function updatePanelStats(d) {
  panelCount = d.panel;
  $("categoryCount").textContent = d.total.toLocaleString() + "종";
  $("eligibleCount").textContent = d.eligible.toLocaleString() + "종";
  $("panelCount").textContent = d.panel.toLocaleString() + "종";
  $("scaffoldCount").textContent = d.panel_scaffolds.toLocaleString() + "개";
  $("structureCoverage").textContent = d.groups.length + " / " + (d.eligible_groups ?? "—");
  $("pharmCoverage").textContent = d.has_pharm_groups
    ? d.panel_pharm_groups + " / " + d.eligible_pharm_groups : "미산출";
  $("diversityNote").textContent = d.has_pharm_groups
    ? "군집 수는 패널 / 필터 통과 전체 기준입니다." +
      (d.panel_without_pharm ? " 특징 쌍이 없는 패널 화합물 " + d.panel_without_pharm + "종은 파마코포어 군집 수에서 제외합니다." : "")
    : "";
  $("thresholds").textContent = d.filter_description || "";
  $("toxSummary").hidden = !d.route;
  if (d.route) {
    $("gradeCounts").replaceChildren(...Array.from($("toxFilter").options).slice(1).map(o => {
      const count = node("span", o.text + "  " + (d.panel_grades[o.value] ?? 0));
      count.className = "grade-" + o.value;
      return count;
    }));
    setText("stockNotice", "카테고리 내 보류 " + d.held_count + "종 · 선택 패널 재고 재확인 필요 " + d.stale_count + "종");
  }
  $("filterReasons").textContent =
    "전체 골격 " +
    d.before_scaffolds +
    " → 통과 " +
    d.scaffolds +
    " · 통과 중 Ames 미평가 " +
    d.unknown +
    "종 · " +
    Object.entries(d.reasons)
      .map(([k, v]) => k + " " + v)
      .join(" / ");
  const old = $("branch").value;
  $("branch").replaceChildren(
    opt("", "전체"),
    ...d.groups.map((g) => opt(g, "군집 " + g)),
  );
  if (d.groups.includes(+old) && old !== "") $("branch").value = old;
}

function showMemberOrder() {
  $("defaultOrder").hidden = memberSort === "default";
  $("memberOrder").textContent = "열 제목을 눌러 전체 정렬";
  for (const button of sortButtons) {
    const th = button.parentElement;
    if (memberSort !== button.dataset.sort) {
      th.removeAttribute("aria-sort");
      continue;
    }
    const ascending = memberDirection === "asc";
    th.setAttribute("aria-sort", ascending ? "ascending" : "descending");
    $("memberOrder").textContent = button.textContent + (ascending ? " 오름차순" : " 내림차순");
  }
}

async function preview(offset = 0, selectIndex = null) {
  clearTimeout(lookupTimer);
  if (!version) return;
  const rev = ++revision;
  const { category, profile, size, route } = req();
  const key = [version, category, profile, size, route].join("/");
  const panelChanged = key !== panelKey;
  if (panelChanged) {
    panelKey = "";
    clearEstimate("패널을 불러오고 있습니다…");
    panelCount = 0;
    $("libStats").hidden = true;
  }
  updateMemberNavigation(true);
  $("retryMembers").hidden = true;
  $("memberMessage").hidden = true;
  $("page").textContent = "목록을 불러오는 중…";
  const qs = new URLSearchParams({
    version, category, profile, size, q: $("lookup").value.trim(),
    excluded: $("membership").value !== "false", sort: memberSort, direction: memberDirection,
    ...(route && {route}), ...($("toxFilter").value && {grade: $("toxFilter").value}),
    ...($("membership").value === "held" && {held: true}),
  });
  try {
    const d = await api("/panel?" + qs + "&offset=" + offset + "&limit=" + memberPageSize, undefined, 30000);
    if (rev !== revision) return;
    if (panelChanged) {
      updatePanelStats(d);
      $("libStats").hidden = false;
      panelKey = key;
    }
    $("memberScope").textContent = optionLabel("category", category) + " · " +
      (route ? optionLabel("route", route) + " · " : "") +
      "필터 강도 " + optionLabel("profile", profile) + " · " + ($("membership").value === "held"
        ? "보류 목록" : $("membership").value === "true"
        ? "카테고리에서 필터로 제외된 화합물" : "선택 패널 " + d.panel.toLocaleString() + "종");
    const rows = $("memberRows");
    rows.replaceChildren();
    memberPage = { offset, items: d.items, matches: d.matches, query: qs.toString() };
    memberIndex = -1;
    for (const [i, v] of d.items.entries()) {
      const tr = rows.insertRow(),
        button = node("button", v.name);
      button.className = "textbtn";
      button.type = "button";
      button.setAttribute("aria-controls", "compoundDetail");
      button.setAttribute("aria-pressed", "false");
      button.onclick = () => {
        detail(i);
        $("compoundName").focus({ preventScroll: true });
        $("compoundDetail").scrollIntoView({ block: "start" });
      };
      tr.onclick = event => {
        if (!event.target.closest("a, button") && !window.getSelection()?.toString()) button.click();
      };
      const compound = tr.insertCell();
      compound.append(button);
      if (v.assessment) compound.append(node("br"), node("small", gradeText(v)));
      const o = v.offers[v.matched_offer];
      const product = tr.insertCell();
      if (o.name && o.name !== v.name) product.append(node("small", o.name), node("br"));
      const label = o.vendor + " · " + o.sku;
      product.append(o.review ? label + " · 구매 보류" : link(label, o.url));
      for (const x of [
        (o.checked || "미기록") + (o.stale ? " · 재확인" : ""),
        v.sa ?? "미산출",
        v.logS ?? "미산출",
        v.qed ?? "미산출",
        v.reasons?.length ? (v.assessment && !v.assessment.exclude.length ? "보류 · " : "") +
          v.reasons.join(", ") : "포함",
      ])
        tr.insertCell().textContent = x;
    }
    const pages = Math.ceil(d.matches / memberPageSize);
    $("memberJump").replaceChildren(...Array.from({length: pages}, (_, i) => opt(i, (i+1) + " / " + pages)));
    $("memberJump").value = String(offset / memberPageSize);
    $("memberJump").hidden = pages <= 1;
    $("memberScroll").scrollTop = 0;
    $("page").textContent = d.matches
      ? d.matches.toLocaleString() + "종 중 " +
        (offset + 1).toLocaleString() + "–" + (offset + d.items.length).toLocaleString()
      : "0종";
    if (!d.matches) {
      $("memberMessage").textContent = qs.get("q") ? "검색 결과가 없습니다. 검색어를 바꿔 보세요." :
        "이 조건에 해당하는 화합물이 없습니다.";
      $("memberMessage").hidden = false;
    }
    if (selectIndex !== null && d.items[selectIndex]) detail(selectIndex);
    else $("compoundDetail").hidden = true;
    updateMemberNavigation();
    if (panelChanged) await estimate();
  } catch {
    if (rev === revision) {
      resetMembers();
      if (panelChanged) clearEstimate("패널을 불러오지 못했습니다. 화합물 목록에서 다시 시도하세요.");
      $("memberMessage").textContent = "목록을 불러오지 못했습니다. 서버 연결과 목록 설정을 확인하세요.";
      $("memberMessage").hidden = false;
      $("retryMembers").hidden = false;
    }
  }
}
function moveMemberPage(step) {
  if (!$("memberRows").inert) preview(memberPage.offset + step * memberPageSize);
}
function moveCompound(step) {
  const position = memberPage.offset + memberIndex + step;
  if ($("memberRows").inert || memberIndex < 0 || position < 0 || position >= memberPage.matches) return;
  const index = position % memberPageSize;
  const offset = position - index;
  if (offset === memberPage.offset) detail(index);
  else preview(offset, index);
}
function resetMembers() {
  ++revision;
  memberPage = { offset: 0, items: [], matches: 0 };
  memberIndex = -1;
  $("memberRows").replaceChildren();
  $("page").textContent = "";
  $("memberJump").hidden = true;
  $("memberMessage").hidden = true;
  $("retryMembers").hidden = true;
  if (!savingMembers) $("saveMembersStatus").textContent = "";
  $("compoundDetail").hidden = true;
  updateMemberNavigation(true);
}
let targetRev = 0;
let stopSiteWait;
function nextTarget() {
  stopSiteWait?.();
  return ++targetRev;
}
function siteTime(seconds) {
  const n = Math.ceil(seconds);
  return n < 60 ? n + "초" : Math.floor(n / 60) + "분 " + (n % 60) + "초";
}
async function selectCommonSite(acc) {
  const path = "/recommended/" + encodeURIComponent(acc);
  const id = crypto.randomUUID();
  const started = performance.now();
  let active = true, timer, latest;
  const panel = $("siteWait");
  panel.hidden = false;
  $("smartSite").hidden = true;
  $("libLaunch").disabled = true;
  setText("libLaunch", "선정 후 실행 가능");
  setText("estimate", "");
  setText("siteCounts", "구조와 결합 부위 확인 중");
  function tick() {
    const elapsed = (performance.now() - started) / 1000;
    setText("siteElapsed", "경과 " + siteTime(Math.floor(elapsed)));
    let eta = "예상 남은 시간 계산 중…";
    if (latest?.checked) {
      const {checked, passed, goal, total, seconds} = latest;
      // Stop at the first of two limits. With no passes, use the full candidate count.
      const projected = passed ? Math.min(total, Math.ceil(goal * checked / passed)) : total;
      const remaining = seconds / checked * (projected - checked) - (performance.now() - latest.at) / 1000;
      if (remaining <= 0) eta = "예상 시간 다시 계산 중…";
      else if (remaining + elapsed > 120) eta = "예상 총시간 2분 초과 · 응답 대기 한도 2분";
      else eta = "약 " + siteTime(remaining) + " 남음";
    }
    setText("siteEta", eta);
  }
  async function poll() {
    try {
      const data = await api(path + "/progress/" + id, undefined, 3000);
      if (!active) return;
      if (data.total && data.checked !== latest?.checked) {
        latest = {...data, at: performance.now()};
        setText("siteCounts", data.sid.toUpperCase() + " 확인 중 · 후보 " + data.checked +
          "개 검토 · " + data.passed + "개 통과");
        tick();
      }
    } catch { /* The recommendation can finish even if a status request fails. */ }
    if (active) timer = setTimeout(poll, 1000);
  }
  tick();
  const clock = setInterval(tick, 1000);
  timer = setTimeout(poll, 350);
  const stop = stopSiteWait = () => {
    if (!active) return;
    active = false;
    clearInterval(clock);
    clearTimeout(timer);
    panel.hidden = true;
    $("smartSite").hidden = $("siteMode").value !== "smart";
    setText("libLaunch", "패널 도킹 실행");
    stopSiteWait = null;
  };
  try {
    return await api(path + "?request_id=" + id, undefined, 120000);
  } catch (err) {
    if (err.name === "TimeoutError") throw Error("2분 안에 응답을 받지 못했습니다. 연결을 확인하고 다시 시도하세요.");
    throw err;
  } finally {
    stop();
  }
}

let manualTarget, panelScope;
function reviewSelection() {
  const single = $("siteMode").value === "single";
  const pocket = $("pockets").value;
  if (single && pocket) manualTarget = {
    acc: accession(), structure: $("structures").value, pocket,
  };
  showPocketReview(accession(), pocket);
}
async function lookupTarget(level, recommendation) {
  showPocketReview();
  const v = nextTarget();
  panelScope = null;
  Preflight.reset();
  clearEstimate();
  $("siteReason").textContent = "";
  $("retrySmart").hidden = true;
  setText("smartTitle", "표적 단백질을 선택하세요.");
  $("smartExclusions").hidden = true;
  $("smartExclusions").open = false;
  setText("smartEvidence", "");
  const levels = ["targetHits", "structures", "pockets"];
  for (const key of levels.slice(level)) $(key).replaceChildren();
  try {
    if (level === 0) {
      const q = $("libProtein").value.trim();
      setText("targetMessage", "");
      if (!q) return;
      const response = await fetch("/api/proteins?q=" + encodeURIComponent(q));
      if (!response.ok) throw Error("표적 검색에 실패했습니다. 다시 검색하세요.");
      const data = await response.json();
      if (v !== targetRev) return;
      $("targetHits").replaceChildren(
        ...data.map(r => {
          const option = opt(r.acc, [
            r.symbol, r.acc, !r.available && "구조 없음",
            r.match === "symbol" && "유전자명 일치",
            r.match === "alias" && "별칭 일치", r.protein
          ].filter(Boolean).join(" · "));
          option.disabled = !r.available;
          option.dataset.symbol = r.symbol || "";
          option.dataset.protein = r.protein || "";
          option.dataset.match = r.match;
          if (r.pdb) option.dataset.pdb = r.pdb;
          return option;
        }),
      );
      const first = data[0];
      if (first && !first.auto_select) {
        const prompt = opt("", first.available ? "표적 단백질을 선택하세요" :
          [first.symbol, first.acc, "구조 없음"].filter(Boolean).join(" · "));
        prompt.disabled = true;
        prompt.hidden = true;
        $("targetHits").prepend(prompt);
        $("targetHits").selectedIndex = 0;
        if (first.pdb) {
          setText("targetMessage", "이 PDB 구조에는 여러 단백질이 있습니다. 표적을 선택하세요.");
          $("planMode").value = "custom";
          $("siteMode").value = "single";
          $("siteMode").onchange();
        } else if (!first.available) {
          const alias = data.find(r => r.match === "alias" && r.acc !== first.acc);
          setText("targetMessage", first.protein + " (" + first.acc + ")의 구조가 현재 목록에 없습니다." +
            (alias ? " " + alias.symbol + " (" + alias.acc + ")은 다른 단백질입니다." : ""));
        } else {
          setText("targetMessage", data.some(r => r.match === "alias")
            ? "별칭이 일치하는 단백질이 있습니다. 유전자명과 UniProt ID를 확인한 뒤 선택하세요."
            : "유전자명과 UniProt ID를 확인한 뒤 목록에서 선택하세요.");
        }
        return;
      }
    }
    const acc = accession();
    const pdb = !$("preset").value && $("targetHits").selectedOptions[0]?.dataset.pdb;
    if (level === 0 && !acc) setText("targetMessage", "일치하는 단백질이 없습니다. 이름이나 ID를 확인하세요.");
    if (pdb && level === 0) {
      $("planMode").value = "custom";
      $("siteMode").value = "single";
      $("siteMode").onchange();
      return;
    }
    if (acc && !$("preset").value) {
      const hit = $("targetHits").selectedOptions[0].dataset;
      const primary = $("targetHits").querySelector('option[data-match="symbol"]');
      setText("targetMessage", [
        hit.match === "alias" && "별칭으로 선택한 표적",
        hit.symbol, acc, hit.protein,
        hit.match === "alias" && primary && primary.value !== acc &&
          primary.dataset.symbol + " (" + primary.value + ")과 다른 단백질입니다.",
        pdb && $("siteMode").value !== "single" && "구조를 지정하려면 단일 포켓 고정을 선택하세요. 현재는 이 단백질의 다른 구조도 사용합니다."
      ].filter(Boolean).join(" · "));
    }
    if (!acc) return;
    Preflight.reset("포켓 사전 검사 중…");
    const counts = await fetch("/api/coverage/" + acc);
    const info = await counts.json();
    if (v !== targetRev) return;
    if (!counts.ok || !Preflight.valid(info, acc)) throw Error("포켓 정보를 확인하지 못했습니다. 표적을 다시 선택하세요.");
    panelScope = info;
    Preflight.render(info);
    $("recommendSite").disabled = !info.passed;
    if (!info.passed) {
      setText("smartTitle", "공통 포켓을 선정할 수 없습니다.");
      if ($("siteMode").value === "single") $("structures").replaceChildren();
      return;
    }
    if ($("siteMode").value === "auto") return;
    if ($("siteMode").value === "smart") {
      try {
        const chosen = await selectCommonSite(acc);
        if (v !== targetRev) return;
        $("pockets").replaceChildren(opt(chosen.pocket, smartSiteName(chosen)));
        setText("smartTitle", smartSiteName(chosen));
        showPocketReview(acc, chosen.pocket);
        setText("smartEvidence", smartEvidence({...chosen, excluded: {}}));
        const reasons = Object.entries(chosen.excluded || {});
        $("smartReasons").replaceChildren(...reasons.map(([k, n]) => node("li", k + " · " + n + "건")));
        $("smartExclusions").hidden = reasons.length === 0;
      } catch (e) {
        if (v !== targetRev) return;
        setText("smartTitle", "공통 포켓을 선정하지 못했습니다.");
        setText("smartEvidence", e.message);
        $("retrySmart").hidden = false;
      }
      return;
    }
    const saved = manualTarget?.acc === acc ? manualTarget : null;
    if (level <= 1) {
      const data = await fetch("/api/structures/" + acc).then((r) => r.json());
      if (v !== targetRev) return;
      $("structures").replaceChildren(
        ...data.map((r) => opt(r.kind + "/" + r.sid, r.kind + " · " + r.sid)),
      );
      const preset = saved?.structure ?? (pdb ? "PDB/" + pdb : $("preset").selectedOptions[0]?.dataset.structure);
      if (preset && !data.some(r => r.kind + "/" + r.sid === preset)) {
        $("structures").replaceChildren();
        throw Error("선택한 PDB 구조를 찾지 못했습니다.");
      }
      if (preset && data.some((r) => r.kind + "/" + r.sid === preset))
        $("structures").value = preset;
    }
    if (!$("structures").value) return;
    const resp = await fetch(
      "/api/pockets/" + acc + "/" + $("structures").value,
    );
    const data = await resp.json();
    if (v !== targetRev) return;
    if (!resp.ok) throw Error(data.detail);
    $("pockets").replaceChildren(
      ...data.map(r => {
        const item = opt(r.id, r.method + " · " + r.label + " · #" + r.id + (r.exclusion ? " · 사전 제외" : ""));
        item.dataset.exclusion = r.exclusion || "";
        return item;
      }),
    );
    if (!data.length) setText("siteReason", "이 구조에서 확인된 포켓이 없습니다. 다른 구조를 선택하세요.");
    const wanted = recommendation?.pocket ?? (level <= 1 ? saved?.pocket : null);
    if (wanted != null) {
      $("pockets").value = String(wanted);
      if (!$("pockets").value) throw Error("선택한 포켓을 찾지 못했습니다. 포켓을 다시 선택하세요.");
      if (recommendation) setText("siteReason", smartSiteName(recommendation) + " · " + smartEvidence(recommendation));
      return;
    }
    const presetPocket = Number($("preset").value.split(":")[1]);
    if (level <= 1 && data.some((r) => r.id === presetPocket))
      $("pockets").value = presetPocket;
  } catch (e) {
    if (v === targetRev) {
      if (!panelScope) Preflight.reset("포켓 정보를 불러오지 못했습니다.");
      error(e);
    }
  } finally {
    if (v === targetRev) {
      if ($("siteMode").value !== "auto") reviewSelection();
      estimate();
    }
  }
}
function store(k, v) {
  try {
    if (v === null) sessionStorage.removeItem(k);
    else sessionStorage.setItem(k, v);
  } catch {}
}
function recall(k) {
  try {
    return sessionStorage.getItem(k);
  } catch {
    return null;
  }
}
function pendingPanel() {
  const raw = recall("pd.library.pending");
  if (raw === null) return null;
  try {
    const saved = JSON.parse(raw);
    if (/^[a-f0-9]{32}$/i.test(saved?.request_id?.replaceAll("-", "")) &&
        /^[a-f0-9]{16}$/.test(saved.version) && /^[A-Z0-9]{6,10}$/.test(saved.accession))
      return saved;
  } catch { /* An interrupted browser session may contain an incomplete request. */ }
  store("pd.library.pending", null);
  error(new Error("이 탭의 접수 정보를 읽지 못했습니다. 대기열과 연구노트를 먼저 확인하세요."));
  return null;
}
function targetName(accession) {
  const preset = Array.from($("preset").options).find((o) => o.value.split(":")[0] === accession);
  return [preset?.text.trim(), accession].filter(Boolean).join(" · ");
}
let selectedCompound = null;
function rememberRun(id) {
  job = id || null;
  const url = new URL(location.href);
  if (job) url.searchParams.set("run", job);
  else {
    url.searchParams.delete("run");
    url.hash = "";
  }
  if (url.href !== location.href) window.history.replaceState(null, "", url);
}
function resetRun(id) {
  clearTimeout(timer);
  $("batchNotice").removeAttribute("data-pinned");
  ++runRev;
  ++viewRev;
  ++resultRev;
  rememberRun(id);
  selectedCompound = null;
  lastRequest = null;
  last = null;
  roff = 0;
  $("resultMetrics").hidden = true;
  $("resultScope").value = "false";
  $("resultPocket").value = "";
  $("resultPocketField").hidden = true;
  $("comparedLabel").hidden = true;
  posePlaceholder("표에서 화합물을 선택하세요.");
  $("resultFacts").hidden = true;
  $("resultBranch").hidden = true;
  $("libPoseNote").textContent = "";
  $("batchOutput").hidden = true;
  $("batchOutput").setAttribute("aria-busy", "true");
  $("batchResults").disabled = true;
  $("resultRows").replaceChildren();
  $("resultPage").textContent = "결과 목록을 불러오는 중…";
  $("progressEvents").replaceChildren();
  $("progressLog").open = false;
  lastStep = "";
  elapsedSince = 0;
  monitorFolded = false;
  connectionNote("");
}
async function selectRun(id) {
  resetRun(id);
  busy = !!job;
  $("activeRun").hidden = !job;
  $("batchNotice").hidden = !job;
  lock();
  if (!job) return;
  renderProgress({ status: "loading", step: "저장한 실행의 상태를 확인하고 있습니다." });
  await poll(true);
}
function posePlaceholder(message) {
  $("posePlaceholder").textContent = message;
  $("posePlaceholder").hidden = !message;
  $("poseLegend").hidden = !!message;
  setPoseVisible(!message);
}
async function pose(r, candidate, representative) {
  const rev = ++viewRev, id = job;
  const current = () => rev === viewRev && job === id;
  const pocket = candidate?.id ?? representative?.pocket ?? lastRequest?.pocket;
  const siteName = candidate
    ? candidate.sid.toUpperCase() + " · " + candidate.method + " " + candidate.label
    : representative ? [representative.structure, representative.method + " " + representative.label].join(" · ")
      : "공통 포켓 #" + pocket;
  const isWinner = !candidate || candidate.id === representative?.pocket;
  setText("resultMetrics", poseText({ ...candidate, winner: isWinner, energy: candidate?.energy ?? r.energy }, JSON.parse(r.metrics || "null") || {}));
  setText("libPoseNote", [r.name, siteName].join(" · "));
  posePlaceholder("포즈를 불러오는 중…");
  try {
    const v = await api("/runs/" + id + "/view/" + r.cid + (candidate ? "?pocket=" + candidate.id : ""), undefined, 20000);
    if (!current()) return;
    if (v.legacy) setText("libPoseNote", [r.name, siteName, "이전 기록 · 포즈 해시 미기록"].join(" · "));
    await drawLibraryPose({ ...v, pocket_id:pocket }, r.name, current);
    if (current()) posePlaceholder("");
  } catch (e) {
    if (current()) posePlaceholder("포즈를 표시할 수 없습니다. " + e.message);
  }
}
function inspectResult(r, redraw = true) {
  selectedCompound = r;
  const metrics = JSON.parse(r?.metrics || "null");
  const site = metrics?.representative;
  for (const b of $("resultRows").querySelectorAll("button[data-cid]"))
    b.setAttribute("aria-pressed", String(b.dataset.cid === r?.cid));
  $("resultMetrics").hidden = r?.status !== "accepted";
  $("resultImage").hidden = !r;
  if (r) $("resultImage").src = "/api/library/depict/" + lastRequest.version + "/" + encodeURIComponent(r.cid);
  $("resultFacts").hidden = !r;
  $("resultBranch").hidden = !r || r.status !== "unsearched" || busy || lastRequest?.group != null;
  if (r) {
    setText("resultProperties", propertyText(r));
    setText("resultTox", toxText(r));
    setText("resultStereo", stereoText(r));
    setText("resultAudit", auditText(r));
    $("resultAudit").classList.toggle("needs-review", r.warnings.length > 0 || !!r.interference?.length || !!r.standard_exclusions?.length);
    setText("resultIdentity", identityText(r));
    $("resultStereo").classList.toggle("needs-review", !!r.stereo?.unassigned);
    setText("resultReason", [labels[r.status], r.stage, r.detail, r.view_note].filter(Boolean).join(" · "));
    setText("resultGroup", "구조 군집 " + r.group + (r.pharm_bits == null ? "" :
      r.pharm_group == null ? " · 파마코포어 특징 쌍 없음" : " · 파마코포어 군집 " + r.pharm_group));
    $("resultOffer").replaceChildren();
    for (const o of r.products) {
      const label = [o.name, o.vendor, o.sku].filter(Boolean).join(" · ");
      $("resultOffer").append(o.review ? label + " · 구매 보류" : link(label, o.url),
        node("small", offerNote(o)), node("br"));
      if (r.assessment && !o.review) $("resultOffer").append(stockCheck(lastRequest.version, r.cid, o), node("br"));
    }
    if (r.status !== "accepted") setText("resultMetrics", "—");
    setText("resultBranch", "군집 " + r.group + " 전수 계산");
  }
  if (!redraw) return;
  ++viewRev;
  $("comparedLabel").hidden = true;
  if (r?.status !== "accepted") {
    setText("libPoseNote", r?.name || "");
    posePlaceholder(!r ? "품질을 통과한 화합물의 도킹 포즈가 여기에 표시됩니다."
      : r.status === "unsearched" ? "아직 도킹하지 않은 화합물입니다." : "이 화합물에는 저장된 통과 포즈가 없습니다.");
    return;
  }
  const sites = site?.candidates || [];
  const picker = $("comparedSites");
  picker.replaceChildren(...sites.map(c => opt(c.id, (c.id === site.pocket ? "대표 · " : "") +
    c.sid.toUpperCase() + " · " + c.method + " " + c.label + " · " + c.energy.toFixed(2) + " kcal/mol")));
  if (sites.length) picker.value = String(site.pocket);
  $("comparedLabel").hidden = sites.length < 2;
  picker.onchange = () => pose(r, sites[picker.selectedIndex], site);
  pose(r, sites.find(c => c.id === site?.pocket), site);
}
$("resultBranch").onclick = () => {
  if (selectedCompound?.status === "unsearched") extendRun(selectedCompound.group);
};
let resultRev = 0;
async function results(changed = false) {
  const id = job, o = roff, rev = ++resultRev;
  const scope = $("resultScope").value;
  const pocket = $("resultPocket").value;
  const current = () => rev === resultRev && id === job && o === roff &&
    scope === $("resultScope").value && pocket === $("resultPocket").value;
  if (changed) {
    error(null);
    $("resultScroll").scrollTop = 0;
    $("resultRows").replaceChildren();
    inspectResult(null);
    $("rprev").disabled = $("rnext").disabled = true;
    $("batchOutput").setAttribute("aria-busy", "true");
    setText("resultPage", "결과를 불러오는 중…");
  }
  const query = scope === "toxicity" ? "&toxicity=true" : ["matched", "review", "quarantined"].includes(scope) ? "&tier=" + scope : "&scaffolds=" + scope;
  let v;
  try {
    v = await api("/runs/" + id + "/results?offset=" + o + query + (pocket ? "&pocket=" + pocket : ""), undefined, 20000);
  } catch (e) {
    if (!current()) return;
    if (!$("resultRows").children.length) {
      $("batchOutput").setAttribute("aria-busy", "false");
      const retry = node("button", "다시 불러오기");
      retry.type = "button";
      retry.onclick = () => results(true).catch(error);
      $("resultPage").replaceChildren(retry);
    }
    throw e;
  }
  if (!current()) return;
  $("toxRankOption").hidden = !v.has_toxicity;
  const sites = Object.entries(v.sites || {});
  $("resultPocketField").hidden = sites.length < 2;
  const picker = $("resultPocket");
  if (picker.options.length !== sites.length + 1 || sites.some(([key], i) => picker.options[i+1].value !== key)) {
    picker.replaceChildren(opt("", "모든 포켓 · 이름순"), ...sites.map(([key, sid]) =>
      opt(key, (sid || "").toUpperCase() + " #" + key + " · 점수순")));
    picker.value = pocket;
  }
  const tbody = $("resultRows");
  const focused = tbody.contains(document.activeElement) ? document.activeElement.dataset.cid : null;
  tbody.replaceChildren();
  for (const r of v.items) {
    const tr = tbody.insertRow();
    const b = node("button", r.name);
    b.title = r.name;
    b.type = "button";
    b.className = "textbtn";
    b.dataset.cid = r.cid;
    b.onclick = () => {
      inspectResult(r);
      if (matchMedia("(max-width: 820px)").matches) $("poseHeading").scrollIntoView({ block: "start" });
    };
    tr.onclick = event => { if (!b.contains(event.target)) b.click(); };
    const nameCell = tr.insertCell();
    nameCell.append(b);
    if (r.assessment) nameCell.append(node("small", gradeText(r)));
    if (r.warnings.length > 0 || r.interference?.length)
      nameCell.append(Object.assign(node("small", [r.warnings[0], r.interference?.length ? "PAINS" : ""].filter(Boolean).join(" · ")), { className: "needs-review" }));
    const score = tr.insertCell();
    score.textContent = r.energy == null ? "—" : r.energy.toFixed(2);
    if (r.status === "accepted" && r.result_structure && r.result_pocket)
      score.append(node("small", r.result_structure.toUpperCase() + " #" + r.result_pocket));
    tr.insertCell().textContent = labels[r.status] || r.status;
    if (focused === r.cid) b.focus({ preventScroll: true });
  }
  const next = v.items.find(r => r.cid === selectedCompound?.cid) ||
    v.items.find(r => r.status === "accepted") || (busy ? null : v.items[0]);
  const sameResult = next && next.cid === selectedCompound?.cid && next.status === selectedCompound?.status;
  inspectResult(next, !sameResult);
  $("resultPage").textContent = v.count
    ? o + 1 + "–" + Math.min(o + 40, v.count) + " / " + v.count
    : "0";
  $("rprev").disabled = !o;
  $("rnext").disabled = o + 40 >= v.count;
  $("batchOutput").setAttribute("aria-busy", "false");
  $("batchResults").disabled = false;
  setText("batchResults", busy ? "현재 결과 보기" : "결과 보기");
}
let lastRequest = null;
let elapsedSince = 0;
let lastStep = "";
let monitorFolded = false;
let displayedRun = {};
let pauseInFlight = null;
const dialog = $("batchDialog");
const progressLabels = {
  submitting: "실행 요청 중", loading: "실행 상태 확인 중", queued: "실행 대기 중",
  running: "패널 도킹 진행 중", complete: "패널 도킹 완료", paused: "일시 중단됨", cancelled: "대기 취소됨",
  failed: "도킹 실행 실패", rejected: "작업 접수 실패", missing: "실행을 찾을 수 없음",
};
function setText(id, value) {
  const element = $(id);
  if (element.textContent !== value) element.textContent = value;
}
const {panelPercent, durationText} = evaluationQueue;
const finishClock = new Intl.DateTimeFormat("ko-KR", {hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
function panelForecast(s) {
  if (s.starting) return null;
  if (s.status === "queued" && !s.stop)
    return { remaining: "대기 중", detail: "도킹을 시작하면 예상 시간을 계산합니다." };
  if (s.status !== "running" || s.stop || !(s.target > s.processed) || s.step === "패널 결과 정리 중") return null;
  const eta = s.eta;
  if (!eta || eta.state === "measuring")
    return { remaining: "측정 중", detail: "화합물의 실제 처리 시간을 모으고 있습니다." };
  if (eta.state === "overrun") {
    const detail = eta.later_count > 0
      ? "현재 화합물 이후 " + eta.later_count.toLocaleString() + "종에 " + durationText(eta.later_seconds) + " 예상"
      : "마지막 화합물을 계산하고 있습니다.";
    return { remaining: "재산정 중", detail };
  }
  const now = new Date();
  if (!Number.isFinite(eta.finish_at) || eta.finish_at * 1000 <= now.getTime())
    return { remaining: "재산정 중", detail: "현재 화합물의 처리 시간을 다시 확인하고 있습니다." };
  const finish = new Date(eta.finish_at * 1000);
  const day = finish.toDateString() === now.toDateString() ? "오늘" : (finish.getMonth() + 1) + "월 " + finish.getDate() + "일";
  const basis = eta.source === "history" ? "같은 도킹 조건의 이전 실행" : "이번 실행";
  return {
    remaining: durationText((finish - now) / 1000),
    detail: day + " " + finishClock.format(finish) + " 완료 예상",
    basis: eta.unit === "panel" ? basis + " " + eta.samples.toLocaleString() + "건 기준" :
      basis + "에서 처리한 " + eta.samples.toLocaleString() + "종 기준" + (eta.samples < 3 ? " · 초기 추정" : ""),
  };
}
function renderEta(s) {
  const forecast = panelForecast(s);
  $("batchNoticeEta").hidden = !forecast;
  if (forecast) {
    const finish = forecast.basis ? " · " + forecast.detail : "";
    setText("batchNoticeEta", "예상 남은 시간 " + forecast.remaining + finish);
  }
  $("batchTime").hidden = !forecast;
  $("etaBasis").hidden = !forecast?.basis;
  setText("etaRemaining", forecast?.remaining || "");
  setText("etaFinish", forecast?.detail || "");
  setText("etaBasis", forecast?.basis || "");
}
function connectionNote(message) {
  setText("connectionNote", message);
  $("connectionNote").hidden = !message;
  if (message) setText("batchNoticeStep", message);
}
function updateElapsed() {
  if (!elapsedSince) return setText("elapsed", "");
  const seconds = Math.max(0, Math.floor((Date.now() - elapsedSince) / 1000));
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds % 3600 / 60);
  setText("elapsed", "경과 시간 " + (hours ? hours + "시간 " : "") +
    minutes + "분 " + String(seconds % 60).padStart(2, "0") + "초");
}
setInterval(() => { if (elapsedSince) updateElapsed(); }, 1000);
function validationText(d) {
  const percent = n => Number((100 * n).toFixed(1)) + "%";
  const parts = [
    "같은 패널로 계층 탐색 모의 비교",
    d.panel + "종 중 " + d.budget + "종 탐색 (" + percent(d.budget / d.panel) + ")",
  ];
  if (d.budget >= d.panel || !d.runs?.length)
    return parts.concat("탐색 범위를 줄인 효과는 평가할 수 없습니다.").join(" · ");
  const series = key => d.runs.map(r => percent(r[key])).join(" / ");
  parts.push("상위 " + d.top + "종 회수율 " + series("recall"));
  if (d.summary) {
    const stats = d.summary.recall;
    parts.push(d.runs.length + "회 평균 " + percent(stats.mean) +
      " · 표준편차 " + (stats.sd * 100).toFixed(1) + "%p · 최저 " + percent(stats.worst));
  }
  if (d.valid != null) parts.push("유효 점수 " + d.valid + "/" + d.panel + "종 (최소 " + d.min_valid + "종)");
  if (d.panel !== 500) parts.push("참고값 · 검증 기준은 500종");
  else if (d.valid < d.min_valid) parts.push("유효 점수 부족");
  else if (d.top !== 25) parts.push("상위 후보 수 부족");
  else parts.push(d.passed ? "이 포켓 기준 통과" : "상위 후보 회수율 기준 미달");
  parts.push("무작위 대조 " + series("random_recall"),
    "다양성 대조 " + percent(d.runs[0].diversity_recall), "상위 골격 회수 " + series("scaffold_recall"));
  if (d.runs[0].full_seconds > 0) {
    const seconds = d.runs.reduce((total, run) => total + run.hierarchy_seconds, 0) / d.runs.length;
    parts.push("화합물별 기록 시간 합계 기준 전수 " +
      durationText(d.runs[0].full_seconds) + " / 계층 탐색 재현 평균 " + durationText(seconds));
  }
  return parts.join(" · ");
}
function renderContext(p) {
  const conditions = p ? [
    p.recommendation ? "지능형 · " + smartSiteName(p.recommendation) :
      p.pocket == null ? "여러 구조·포켓 비교" : "공통 포켓 #" + p.pocket,
    optionLabel("category", p.category) + " / " + optionLabel("profile", p.profile),
    p.route && optionLabel("route", p.route),
    optionLabel("strategy", p.strategy),
  ].filter(Boolean).join(" · ") : "";
  const target = p && targetName(p.accession);
  const context = [target, conditions].filter(Boolean).join(" · ");
  setText("batchContext", context + (job ? " · 작업 #" + job.slice(0,6) : "") +
    (p?.version ? " · 실행 자료 " + p.version : "") +
    (p?.version && version && p.version !== version ? " · 현재 자료 " + version : ""));
  const heading = displayedRun.status === "complete" ? "패널 도킹 결과" : "패널 도킹";
  setText("runTitle", [target, heading].filter(Boolean).join(" · "));
  setText("runDetails", [conditions, job && "작업 #" + job.slice(0,6)].filter(Boolean).join(" · "));
}
function panelFinalizing(s) {
  return !s.starting && s.status === "running" && (s.step === "패널 결과 정리 중" || (s.target > 0 && s.processed === s.target && !s.active_compounds?.length && !s.failed));
}
function pauseStatus(s) {
  if (s.active_compounds?.length) return "중단 요청됨 · " + s.active_compounds.length + "종 마무리 중";
  return !s.starting && s.status === "running" && s.step !== "도킹 준비" ? "중단 요청됨 · 현재 화합물 마무리 중" : "일시 중단 요청됨";
}
function updatePauseButton(id, stopping, sending = false) {
  $(id).disabled = Boolean(stopping || sending);
  setText(id, stopping ? "중단 요청됨" : sending ? "중단 요청 중…" : "도킹 일시 중단");
}
function closePausePrompt(focusId) {
  const hadFocus = $("pauseConfirm").contains(document.activeElement);
  $("pauseConfirm").hidden = true;
  delete $("pauseConfirm").dataset.ticket;
  $("pauseBatch").setAttribute("aria-expanded", "false");
  if (focusId && hadFocus) $(focusId).focus({ preventScroll: true });
}
function renderRunControls() {
  const s = displayedRun;
  if (s.status === "queued" || $("pauseConfirm").dataset.ticket !== s.active_ticket)
    closePausePrompt();
  const canPause = ["queued", "running"].includes(s.status) && !panelFinalizing(s);
  const sending = !!job && pauseInFlight === job;
  for (const id of ["pauseBatch", "bannerPause"]) {
    $(id).hidden = !canPause;
    updatePauseButton(id, s.stop, sending);
    if (s.status === "running" && !s.active_ticket) $(id).disabled = true;
    if (s.status === "queued" && !s.stop) {
      setText(id, "대기 취소");
      $(id).disabled = !s.ticket;
    }
  }
  for (const id of ["resumeBatch", "bannerResume"]) {
    $(id).hidden = !!s.restart_required || (!s.can_retry && !["paused", "failed", "cancelled"].includes(s.status));
    setText(id, s.can_retry ? "실패한 " + s.failed + "종 다시 계산" : version && s.request?.version && s.request.version !== version ? "기존 패널로 재개" : "도킹 재개");
    $(id).disabled = submitting;
  }
  if (!canPause || sending || s.stop) closePausePrompt($("batchMonitor").hidden ? "foldBatch" : "progressStatus");
}
function showParallel(s) {
  const plan = s.execution;
  const active = s.active_compounds || [];
  const visible = plan?.workers > 1 && s.status === "running" && !s.starting;
  $("parallelDetails").hidden = !visible;
  const list = $("activeCompounds");
  list.replaceChildren();
  if (!visible) return;
  setText("parallelPlan", "최대 " + plan.workers + "종 동시 계산 · 화합물당 CPU " +
    plan.threads + "개 · 설정 한도 " + plan.budget + "개");
  for (const item of active) {
    const line = node("li");
    const name = node("span", item.name);
    name.title = item.name + " · " + item.cid;
    const measured = Number.isFinite(item.vina_percent);
    const status = node("span", measured ? "Vina " + item.vina_percent + "%" : item.phase);
    const bar = node("progress");
    bar.setAttribute("aria-label", item.name + " " + item.phase);
    bar.max = 100;
    if (measured) bar.value = item.vina_percent;
    line.append(name, status, bar);
    list.append(line);
  }
}
function renderProgress(s) {
  displayedRun = s;
  const scheduled = ["queued","running"].includes(s.status);
  $("addEvaluation").hidden = !scheduled || submitting;
  evaluationQueue.watch(scheduled ? job : null);
  const active = ["loading", "submitting", "queued", "running"].includes(s.status);
  const hasCounts = Number.isInteger(s.processed) && s.target > 0;
  const stopping = active && s.stop;
  const label = stopping ? pauseStatus(s) : s.starting ? "준비 중" : (progressLabels[s.status] || s.status);
  const finalizing = panelFinalizing(s);
  const step = s.starting ? evaluationQueue.startupText(s) :
    finalizing ? "대상 화합물을 모두 처리했습니다. 결과를 정리하고 있습니다." : s.step;
  dialog.dataset.status = ["rejected", "missing"].includes(s.status) ? "failed" : s.status;
  $("batchNotice").dataset.status = dialog.dataset.status;
  const banner = $("batchNotice");
  banner.toggleAttribute("data-pinned", active || (monitorFolded && banner.hasAttribute("data-pinned")));
  dialog.dataset.active = String(active);
  renderContext(lastRequest);
  setText("progressStatus", label);
  setText("runState", step);
  showParallel(s);
  const pendingCount = s.active_compounds?.length;
  setText("pauseExplanation", (pendingCount ? "현재 " + pendingCount + "종을 계산하고 있습니다. " : "") +
    "이미 시작한 화합물까지 저장하고 멈춥니다. 재개하면 남은 화합물부터 계산합니다.");
  elapsedSince = s.status === "running" && Number.isFinite(s.elapsed_seconds)
    ? Date.now() - s.elapsed_seconds * 1000 : active && s.created ? s.created * 1000 : 0;
  updateElapsed();
  const phase = finalizing ? 3 : {
    submitting: 0, rejected: 0, queued: 0, running: s.starting || s.step === "도킹 준비" ? 1 : 2,
    paused: s.processed ? 2 : undefined, failed: s.processed ? 2 : undefined, complete: 3,
  }[s.status];
  Array.from($("progressPhases").children).forEach((item, i) => {
    item.className = i === phase ? "current" : i < phase ? "past" : "";
    if (i === phase) item.setAttribute("aria-current", "step");
    else item.removeAttribute("aria-current");
  });
  const bars = [$("batchProgress"), $("noticeProgress")];
  const docking = !finalizing && s.status === "running" && s.step.endsWith(" · Vina 도킹 중");
  const measured = docking && Number.isFinite(s.vina_percent);
  $("vinaMeter").hidden = !docking;
  if (measured) $("vinaProgress").value = s.vina_percent;
  else $("vinaProgress").removeAttribute("value");
  setText("vinaValue", measured ? s.vina_percent + "%" : "진행률 확인 중");
  setText("batchNoticeStep", measured ? step + " (" + s.vina_percent + "%)" : step);
  for (const bar of bars) bar.hidden = !hasCounts && !active;
  $("progressCounts").hidden = !hasCounts;
  $("batchOverview").hidden = !hasCounts;
  renderEta(s);
  let summary = label;
  if (hasCounts) {
    const processed = s.processed.toLocaleString("ko-KR");
    const target = s.target.toLocaleString("ko-KR");
    const retrying = s.retrying;
    const percent = retrying ? (s.status === "queued" ? "재시도 대기" : "재시도 중") : panelPercent(s.processed, s.target);
    const panelSize = s.total > s.target ? " · 전체 패널 " + s.total.toLocaleString("ko-KR") + "종" : "";
    setText("panelPercent", percent);
    setText("runCounts", retrying ? "이전 결과를 보관하고 실패 항목만 다시 계산합니다." :
      "대상 " + target + "종 중 " + processed + "종 처리" + panelSize);
    summary += " · " + percent + " (" + processed + " / " + target + "종)";
    for (const bar of bars) {
      bar.max = s.target;
      if (retrying) bar.removeAttribute("value");
      else bar.value = s.processed;
      bar.setAttribute("aria-valuetext", percent + " · " + $("runCounts").textContent);
    }
    setText("countAccepted", s.accepted.toLocaleString());
    setText("countExcluded", s.excluded.toLocaleString());
    setText("countFailed", s.failed.toLocaleString());
    setText("countRemaining", Math.max(0, s.target - s.processed).toLocaleString());
  } else {
    for (const bar of bars) {
      bar.removeAttribute("value");
      bar.removeAttribute("aria-valuetext");
    }
  }
  if (job && step && !s.starting && step !== lastStep && s.status !== "loading") {
    const entry = node("li");
    entry.append(node("time", new Date().toLocaleTimeString("ko-KR", { hour12: false })), step);
    const events = $("progressEvents");
    events.prepend(entry);
    if (events.children.length > 6) events.lastElementChild.remove();
    lastStep = step;
  }
  $("progressLog").hidden = !$("progressEvents").childElementCount;
  renderRunControls();
  $("batchResults").hidden = !hasCounts || (!s.processed && active);
  setText("batchResults", $("batchResults").disabled ? "결과 불러오는 중…" : (active ? "현재 결과 보기" : "결과 보기"));
  setText("foldBatch", active ? "접어 두기" : s.status === "rejected" ? "패널 설정으로 돌아가기" : "닫기");
  setText("batchNoticeText", summary);
  setText("openBatchProgress", active ? "진행 상황 보기" : "실행 요약 보기");
  const complete = s.status === "complete";
  setText("progressTitle", complete ? "패널 도킹 요약" : "패널 도킹 진행 상황");
  const actions = complete ? $("runHeading") : $("bannerActions");
  if ($("bannerResume").parentElement !== actions) actions.append($("bannerResume"));
  if ($("openBatchProgress").parentElement !== actions) {
    if (complete) actions.append($("openBatchProgress"));
    else actions.prepend($("openBatchProgress"));
  }
  banner.hidden = complete;
  setText("runSummary", complete && hasCounts ?
    s.processed.toLocaleString() + "종 처리 · 품질 통과 " + s.accepted.toLocaleString() +
    "종 · 제외 " + s.excluded.toLocaleString() + "종 · 실패 " + s.failed.toLocaleString() + "종" : "");
}
function openMonitor() {
  if (dialog.open) return;
  dialog.returnValue = "";
  if (displayedRun.status === "complete") $("batchResults").hidden = true;
  const fromQueue = location.hash === "#progress";
  if (fromQueue) {
    history.replaceState(history.state, "", location.pathname + location.search);
    evaluationQueue.showDetails();
  }
  dialog.showModal();
  $("progressTitle").focus();
  if (fromQueue) $("batchMonitor").scrollIntoView({block:"start"});
}
// Selecting this same run in the main queue changes only the fragment.
window.addEventListener("hashchange", () => {
  if (location.hash === "#progress" && job) openMonitor();
});
$("openBatchProgress").onclick = openMonitor;
const bannerSize = new ResizeObserver(() => {
  const height = $("batchNotice").offsetHeight;
  document.documentElement.style.setProperty("--run-banner-offset", (height + 16) + "px");
});
bannerSize.observe($("batchNotice"));
$("addEvaluation").onclick = () => {
  if (submitting || !job || !busy) return;
  dialog.close("add");
  returnToSetup();
};
function returnToSetup() {
  evaluationQueue.watch(null);
  selectRun(null).catch(error);
  showPane("libForm");
  estimate();
  $("libForm").scrollIntoView({block:"start"});
}
$("foldBatch").onclick = () => dialog.close();
$("batchResults").onclick = () => dialog.close("results");
dialog.addEventListener("cancel", (event) => {
  if ($("pauseConfirm").hidden) return;
  event.preventDefault();
  closePausePrompt("pauseBatch");
});
dialog.addEventListener("close", () => {
  closePausePrompt();
  monitorFolded = true;
  if (dialog.dataset.active !== "true") $("batchNotice").removeAttribute("data-pinned");
  if (displayedRun.status === "rejected") {
    returnToSetup();
    error(new Error(displayedRun.step));
  } else if (dialog.returnValue === "results") {
    $("batchOutput").focus({ preventScroll: true });
    $("batchOutput").scrollIntoView({ block: "start" });
  } else if (dialog.returnValue !== "add") $("openBatchProgress").focus();
});
function extendRun(group) {
  if (!busy && !submitting && lastRequest)
    submit({
      ...lastRequest,
      group,
      strategy: "full",
      budget: lastRequest.size,
      request_id: crypto.randomUUID(),
    });
}
$("fullBatch").onclick = () => extendRun(lastRequest.group);
async function poll(openWhenActive = false) {
  const id = job,
    v = ++runRev;
  clearTimeout(timer);
  if (!id) return;
  let s;
  try {
    s = await api("/runs/" + id, undefined, 10000);
  } catch (e) {
    if (v !== runRev) return;
    if (e.status === 404 || e.status === 422) {
      resetRun(null);
      busy = false;
      lock();
      renderProgress({ status: "missing", step: e.message });
    } else {
      renderEta({ status: "loading" });
      connectionNote("서버 연결을 다시 확인하고 있습니다. 연결되면 진행 상황이 갱신됩니다.");
      timer = setTimeout(poll, 3000);
    }
    if (openWhenActive && !monitorFolded) openMonitor();
    return;
  }
  if (v !== runRev) return;
  busy = ["queued", "running"].includes(s.status);
  lock();
  const p = s.request;
  lastRequest = p;
  connectionNote("");
  renderProgress(s);
  if (busy && openWhenActive && !monitorFolded) openMonitor();
  $("batchOutput").hidden = false;
  setText("propertySource", [
    "실행 " + id, "화합물 목록 " + p.version,
    "물성 자료 " + (s.property_reference || p.version),
    "탐색 강도 " + (p.exhaustiveness ?? "미기록"),
    "계산 환경 " + (p.engine ? JSON.stringify(p.engine) : "미기록"),
  ].join(" · "));
  $("representativeNote").hidden = p.pocket != null;
  $("resultCoverage").hidden = !s.total || (p.strategy === "full" && s.processed === s.total);
  if (s.total) setText("resultCoverage", (p.strategy !== "full" ? "표본 탐색" : "부분 결과") +
    " · " + s.processed + " / " + s.total + "종 처리 (" + (s.processed*100/s.total).toFixed(1) +
    "%). 미탐색은 계산하지 않은 화합물입니다.");
  $("fullBatch").hidden = s.status !== "complete" || s.total === s.processed;
  $("bundleLink").href = "/api/library/runs/" + id + "/results.zip";
  $("reportLink").href = "/api/library/runs/" + id + "/results.html";
  setText("bundleLink", (busy ? "현재 " : "") + "Excel + 3D 보고서 ZIP ↓");
  $("excelLink").href = "/api/library/runs/" + id + "/results.xlsx";
  $("csvLink").href = "/api/library/runs/" + id + "/results.csv";
  const d = s.show_replay ? s.validation : null;
  $("validation").textContent = d ? validationText(d) : "";
  if (s.activity?.endpoint) {
    const a = s.activity;
    const reasons = {
      mixed_sites: "구조나 포켓이 달라 EF5%를 계산하지 않았습니다.",
      tied_cutoff: "상위 5% 경계에 동점이 있어 EF5%를 계산하지 않았습니다.",
      insufficient: "비교하려면 총 20종 이상, 활성·비활성 각각 5종 이상이 필요합니다.",
    };
    const detail = a.ef5 == null ? (reasons[a.reason] || "비교 자료가 부족합니다.") :
      "상위 " + a.top_count + "종 중 활성 " + a.hits + "종 · EF5% " + a.ef5.toFixed(2) +
      " · 활성 골격 회수 " + Math.round(a.active_scaffold_recall * 100) + "%";
    $("validation").textContent += (d ? " · " : "") + "ChEMBL Ki와 비교 가능한 " +
      a.paired + "종 (활성 " + a.active + "종, 비활성 " + a.inactive + "종) · " + detail;
  }
  const resultKey = [s.processed, s.failed, s.accepted, s.status].join("|");
  if (last !== resultKey) {
    last = resultKey;
    results().catch((e) => {
      if (job !== id || last !== resultKey) return;
      last = null;
      if ($("batchResults").disabled) setText("resultPage", "결과 목록 연결을 다시 시도하고 있습니다.");
      error(e);
      if (!busy) timer = setTimeout(poll, 3000);
    });
  }
  if (busy) timer = setTimeout(poll, 1500);
}
async function submit(p) {
  resetRun(null);
  showPane("analysis");
  busy = false;
  submitting = true;
  lock();
  error(null);
  lastRequest = p;
  store("pd.library.pending", JSON.stringify(p));
  $("activeRun").hidden = false;
  renderProgress({ status: "submitting", step: "선택한 패널과 도킹 조건을 서버에 보내고 있습니다." });
  openMonitor();
  await sendSubmission(p);
}
async function sendSubmission(p) {
  let receipt;
  try {
    receipt = await api("/runs", p, 20000);
  } catch (e) {
    if (e.status && e.status < 500) {
      store("pd.library.pending", null);
      submitting = false;
      lock();
      connectionNote("");
      renderProgress({ status: "rejected", step: e.message });
      if (!dialog.open) {
        returnToSetup();
        error(e);
      }
    } else {
      connectionNote("접수 응답을 기다리고 있습니다. 같은 요청 번호로 다시 확인합니다.");
      timer = setTimeout(() => sendSubmission(p), 3000);
    }
    return;
  }
  rememberRun(receipt.id);
  store("pd.library.pending", null);
  submitting = false;
  busy = true;
  lock();
  connectionNote("");
  renderProgress({ status: "loading", step: "요청이 접수되었습니다. 대기열 상태를 확인하고 있습니다." });
  await poll();
}
function debounce(f, ms) {
  let t;
  return () => {
    clearTimeout(t);
    t = setTimeout(f, ms);
  };
}
$("libForm").onsubmit = (e) => {
  e.preventDefault();
  if (!accession()) return;
  if ($("siteMode").value === "single" &&
      (manualTarget?.acc !== accession() || manualTarget?.structure !== $("structures").value ||
       manualTarget?.pocket !== $("pockets").value)) {
    setText("targetMessage", "선택한 구조와 포켓을 다시 확인하세요.");
    return;
  }
  if (!busy && !submitting && !$("libLaunch").disabled)
    submit({ ...req(), request_id: crypto.randomUUID() });
};
for (const k of ["category", "profile", "size", "membership", "memberLimit", "route", "toxFilter"])
  $(k).onchange = () => {
    if (k === "category" && $("route").options.length)
      $("route").value = ["dermal", "skin", "cosmetic"].includes($("category").value) ? "dermal" : "systemic";
    memberPageSize = Number($("memberLimit").value);
    resetMembers();
    preview();
  };
$("lookup").oninput = () => {
  clearTimeout(lookupTimer);
  resetMembers();
  lookupTimer = setTimeout(() => preview(), 200);
};
$("memberJump").onchange = () => preview(Number($("memberJump").value) * memberPageSize);
$("retryMembers").onclick = () => preview();
function orderMembers(sort) {
  memberDirection = memberSort === sort && memberDirection === "asc" ? "desc" : "asc";
  memberSort = sort;
  showMemberOrder();
  resetMembers();
  preview();
}
for (const button of sortButtons) button.onclick = () => orderMembers(button.dataset.sort);
$("defaultOrder").onclick = () => orderMembers("default");
$("saveMembers").onclick = async () => {
  const { query, matches } = memberPage;
  if (savingMembers || !query || !matches || $("memberRows").inert) return;
  savingMembers = true;
  updateMemberNavigation();
  const message = $("saveMembersStatus");
  message.textContent = "전체 " + matches.toLocaleString() + "종을 현재 정렬 순서로 저장하고 있습니다.";
  try {
    const res = await fetch("/api/library/panel?" + query + "&export=xlsx", {
      cache: "no-store", signal: AbortSignal.timeout(120000),
    });
    if (!res.ok || !res.headers.get("Content-Type")?.includes("spreadsheetml.sheet")) throw Error();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await res.blob());
    a.download = res.headers.get("Content-Disposition")?.match(/filename="([^"]+)"/)?.[1] || "PocketDock.xlsx";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    message.textContent = matches.toLocaleString() + "종의 엑셀 파일을 다운로드합니다.";
  } catch {
    message.textContent = "엑셀 파일을 만들지 못했습니다. 서버 연결을 확인한 뒤 다시 저장하세요.";
  } finally {
    savingMembers = false;
    updateMemberNavigation($("memberRows").inert);
  }
};
$("prev").onclick = () => moveMemberPage(-1);
$("next").onclick = () => moveMemberPage(1);
$("prevCompound").onclick = () => moveCompound(-1);
$("nextCompound").onclick = () => moveCompound(1);
for (const k of ["strategy", "branch"]) $(k).onchange = estimate;
for (const k of ["budget", "intensity"]) $(k).oninput = estimate;
$("pockets").onchange = () => {
  nextTarget();
  setText("siteReason", "");
  reviewSelection();
  estimate();
};
$("retrySmart").onclick = () => lookupTarget(1);
$("siteMode").onchange = () => {
  const mode = $("siteMode").value;
  $("singleSiteControls").hidden = mode !== "single";
  $("smartSite").hidden = mode !== "smart";
  setText("siteModeNote", {
    auto: "화합물별로 최대 3개 후보를 비교합니다. 원래 결합한 성분은 포켓 선정 후 결과에서 확인할 수 있습니다.",
    single: "모든 화합물을 같은 수용체와 포켓에서 도킹합니다.",
    smart: "최대 48개 후보를 검사하고 통과한 최대 6개를 비교합니다. 관찰된 결합 부위와 실험 구조를 우선해 패널 전체에 포켓 하나를 사용합니다.",
  }[mode]);
  lookupTarget(1);
};
$("preset").onchange = () => {
  manualTarget = null;
  $("customTarget").hidden = !!$("preset").value;
  $("siteReason").textContent = "";
  if (!$("preset").value) lookupTarget(0);
  else lookupTarget(1);
};
const searchLibraryTarget = debounce(() => { if (!$("preset").value) lookupTarget(0); }, 250);
$("libProtein").oninput = () => {
  manualTarget = null;
  panelScope = null;
  Preflight.reset();
  showPocketReview();
  setText("targetMessage", "");
  nextTarget();
  clearEstimate();
  setText("smartTitle", "표적 검색 중…");
  setText("smartEvidence", "");
  $("targetHits").replaceChildren();
  $("structures").replaceChildren();
  $("pockets").replaceChildren();
  searchLibraryTarget();
};
$("recommendSite").onclick = async () => {
  const a = accession(),
    serial = nextTarget();
  if (!a || panelScope?.accession !== a || !panelScope.passed) return;
  clearEstimate();
  $("recommendSite").disabled = true;
  $("siteReason").textContent = "";
  try {
    const chosen = await selectCommonSite(a);
    if (serial !== targetRev) return;
    const structure = chosen.kind + "/" + chosen.sid;
    if (!Array.from($("structures").options).some(o => o.value === structure))
      throw Error("추천 구조를 목록에서 찾지 못했습니다.");
    $("structures").value = structure;
    await lookupTarget(2, chosen);
  } catch (e) {
    if (serial === targetRev) { $("siteReason").textContent = e.message; estimate(); }
  } finally {
    $("recommendSite").disabled = false;
  }
};
$("targetHits").onchange = () => { manualTarget = null; lookupTarget(1); };
$("structures").onchange = () => lookupTarget(2);
$("resultPocket").onchange = $("resultScope").onchange = () => {
  roff = 0;
  results(true).catch(error);
};
$("rprev").onclick = () => {
  roff = Math.max(0, roff - 40);
  results(true).catch(error);
};
$("rnext").onclick = () => {
  roff += 40;
  results(true).catch(error);
};
function askToPause() {
  if (!job || $("pauseBatch").hidden || $("pauseBatch").disabled) return;
  if (displayedRun.status === "queued") {
    evaluationQueue.cancel([{kind:"library", id:job, ticket:displayedRun.ticket, acc:displayedRun.request.accession}]);
    return;
  }
  openMonitor();
  $("pauseConfirm").dataset.ticket = displayedRun.active_ticket;
  $("pauseConfirm").hidden = false;
  $("pauseBatch").setAttribute("aria-expanded", "true");
  $("keepDocking").focus();
}
$("pauseBatch").onclick = askToPause;
$("bannerPause").onclick = askToPause;
$("keepDocking").onclick = () => closePausePrompt("pauseBatch");
$("confirmPause").onclick = async () => {
  const id = job;
  const ticket = $("pauseConfirm").dataset.ticket;
  if (!id || !ticket || $("pauseConfirm").hidden || $("pauseBatch").disabled) return;
  pauseInFlight = id;
  renderRunControls();
  try {
    await api("/runs/" + id + "/pause?active_ticket=" + encodeURIComponent(ticket), {}, 10000);
    if (id === job) await poll();
  } catch (e) {
    if (id !== job) return;
    await poll();
    if (id === job && busy && !displayedRun.stop)
      connectionNote("중단 요청을 확인할 수 없습니다. 다시 시도해 주세요. " + e.message);
  } finally {
    if (pauseInFlight === id) pauseInFlight = null;
    if (id === job) renderRunControls();
  }
};
async function resumeDocking() {
  if (!job || busy || submitting) return;
  openMonitor();
  submitting = true;
  lock();
  renderRunControls();
  try {
    connectionNote("이어서 도킹하도록 요청하고 있습니다.");
    await api("/runs/" + job + "/resume", {}, 10000);
    busy = true;
    await poll();
  } catch (e) {
    if (!e.status || e.status >= 500) {
      busy = true;
      renderProgress({ status: "loading", step: "재개 요청이 접수되었는지 확인하고 있습니다." });
      timer = setTimeout(poll, 3000);
    }
    connectionNote(e.message);
  } finally {
    submitting = false;
    lock();
    renderRunControls();
  }
}
$("resumeBatch").onclick = resumeDocking;
$("bannerResume").onclick = resumeDocking;
async function buildStatus() {
  let next = 15000;
  try {
    const state = await api("/build-status");
    const message = $("catalogUpdate");
    const changed = state.version && state.version !== version;
    message.hidden = state.stage === "ready" && !changed;
    $("useRelease").hidden = !changed;
    message.textContent = changed
      ? "새 구매 근거와 구조 필터를 반영한 패널이 준비되었습니다."
      : state.stage === "supplier"
        ? "추가 제품의 재고 표기 확인 중" +
          (state.confirmed_skus == null
            ? ""
            : " · 개별 SKU " +
              state.confirmed_skus.toLocaleString() +
              "개 확인")
        : state.stage === "index"
          ? "재고 확인 완료 · 구조 표준화와 유사성 군집 계산 중"
          : "";
    if (state.stage === "ready") next = 60000;
  } catch {
    next = 30000;
  }
  setTimeout(buildStatus, next);
}
$("useRelease").onclick = () => {
  if (!busy && !submitting) location.reload();
};
let canImport = false;
$("importLibrary").onclick = () => $("libraryFile").click();
$("libraryFile").onchange = async e => {
  const file = e.target.files[0];
  if (!file) return;
  $("importLibrary").disabled = true;
  setText("importNote", "파일 확인 중…");
  try {
    if (file.size > 4000000) throw Error("설치 파일 대신 화합물 목록 ZIP을 선택하세요.");
    const res = await fetch("/api/library/install", {method:"POST", body:file});
    if (!res.ok) throw Error((await res.json()).detail);
    location.reload();
  } catch (err) {
    setText("importNote", err.message);
    $("importLibrary").disabled = false;
    e.target.value = "";
  }
};
async function loadCatalog() {
  let state;
  try {
    state = await api("/build-status");
  } catch {
    $("catalogUpdate").hidden = false;
    setText("catalogUpdate", "앱에 연결할 수 없습니다. PocketDock 실행 창을 확인하세요. 6초 후 다시 연결합니다.");
    setTimeout(() => loadCatalog().catch(error), 6000);
    return;
  }
  if (!state.version) {
    $("libSetup").disabled = $("libDockSetup").disabled = true;
    canImport = state.stage !== "index";
    $("libraryRecovery").hidden = !canImport || $("panelNav").hidden;
    $("libForm").inert = $("members").inert = true;
    $("libForm").classList.add("not-ready");
    $("members").classList.add("not-ready");
    $("catalogUpdate").hidden = false;
    setText("catalogUpdate", state.stage === "unavailable" ?
      (state.detail?.includes("HTTP 403")
        ? "외부 사이트에서 다운로드를 거부했습니다(HTTP 403). 아래에서 연구팀 ZIP을 열어 주세요. 앱을 다시 설치할 필요는 없습니다."
        : (state.detail ? state.detail + " · " : "") + "목록 생성이 중단됐습니다. 연구팀 ZIP으로 복구할 수 있습니다.") :
      state.stage === "supplier" ? "공급사 재고 확인 중 · " + (state.confirmed_skus ?? 0) + "개 확인" :
      state.stage === "index" ? "구조 필터와 군집 계산 중입니다." :
      "화합물 목록을 준비하고 있습니다. 워크벤치는 지금 사용할 수 있습니다.");
    setTimeout(() => loadCatalog().catch(error), 6000);
    return;
  }
  canImport = false;
  $("libraryRecovery").hidden = true;
  for (const id of ["libForm","members"]) {
    $(id).classList.remove("not-ready");
    $(id).inert = false;
  }
  lock();
  const c = await api("/catalog");
  version = c.version;
  buildStatus();
  canImport = !!c.team_upgrade;
  $("libraryRecovery").hidden = !canImport || $("panelNav").hidden;
  $("catalogCount").textContent = "v" + c.filter_version + " · 재고 기록이 있는 화합물 " + c.compounds.toLocaleString() + "종";
  $("releaseVersion").hidden = !c.quarantined;
  setText("releaseVersion", "제품 정보 확인 필요 " + c.quarantined + "건");
  $("releaseInfo").hidden = false;
  for (const [k, v] of Object.entries(c.categories))
    $("category").add(opt(k, v));
  for (const [k, v] of Object.entries(c.profiles))
    $("profile").add(opt(k, v));
  $("profile").value = c.filter_version === 3 ? "loose" : "standard";
  if (c.filter_version >= 4) {
    $("routeField").hidden = $("toxFilter").hidden = false;
    for (const [k, v] of Object.entries(c.routes)) $("route").add(opt(k, v));
    for (const [k, v] of Object.entries(c.grades)) $("toxFilter").add(opt(k, k + " · " + v));
    $("membership").options[1].text = "보류·제외 전체";
    $("membership").add(opt("held", "보류만 보기"));
    $("size").add(opt(c.compounds, "적격 후보 전체"));
    const hold = Object.entries(c.models.endpoints)
      .filter(([key, m]) => m.can_hold && !key.startsWith("cyp") && !["cytotoxicity", "carcinogens_lagunin"].includes(key))
      .map(([key]) => endpointNames[key]);
    setText("modelNote", "자동 보류를 허용한 항목 · " + (hold.join(", ") || "없음") +
      "\n학습 구조와 유사도 " + c.models.domain + " 이상, 두 모델 모두 " + c.models.high +
      " 이상일 때 적용합니다. 나머지 예측은 검토용입니다.\n" + c.models.model + " · " + c.models.version +
      "\n골격 분리 평가 · 전체 경고 민감도 / 고위험 기준 오탐률" +
      Object.entries(c.models.endpoints).map(([key,m]) => "\n" + endpointNames[key] + " · " + (m.test
        ? (m.warning.sensitivity * 100).toFixed(1) + "% / " + ((1 - m.hold.specificity) * 100).toFixed(1) + "% (n=" + m.test + ")"
        : "평가 불가")).join(""));
  }
  if (lastRequest) { renderContext(lastRequest); renderRunControls(); }
  prepareSetup();
}
// Viewing a saved result should never start a new default pocket search.
let setupStarted = false;
function prepareSetup() {
  if (setupStarted || !version || $("panelNav").hidden) return;
  setupStarted = true;
  $("siteMode").onchange();
  preview().catch(error);
}
async function openArchive(id) {
  showPane("archive");
  try {
    const run = await api("/runs/" + id + "/archive?context=true");
    setText("archiveStatus", [run.acc, labels[run.status] || run.status,
      run.items.length.toLocaleString() + "종 처리", new Date(run.created * 1000).toLocaleString("ko-KR"),
      "작업 #" + id.slice(0, 6), "자료 " + run.version].filter(Boolean).join(" · "));
    $("archiveDownload").href = "/api/library/runs/" + id + "/archive.xlsx";
    $("archiveDownload").hidden = false;
    for (const record of run.items) {
      const row = $("oldRows").insertRow();
      for (const value of [record.name, labels[record.status] || record.status, record.energy ?? "—", [record.stage, record.detail].filter(Boolean).join(" · ")])
        row.insertCell().textContent = value;
    }
  } catch (e) {
    setText("archiveStatus", "기록을 열지 못했습니다. " + e.message);
  }
}
const panes = [...document.querySelectorAll("[data-pane]")];
function showPane(id) {
  const setup = id === "libForm" || id === "members";
  setRecordView(id === "archive" || (!setup && new URLSearchParams(location.search).has("run")));
  $("libraryHeading").hidden = $("panelNav").hidden = !setup;
  $("libraryRecovery").hidden = !canImport || !setup;
  for (const key of ["libForm", "members", "analysis", "archive"]) $(key).hidden = key !== id;
  for (const button of panes) button.setAttribute("aria-pressed", String(button.dataset.pane === id));
  if (setup) prepareSetup();
  if (id === "analysis") window.dispatchEvent(new Event("resize"));
}
for (const button of panes) button.onclick = () => showPane(button.dataset.pane);
$("planMode").onchange = () => {
  const mode = $("planMode").value;
  $("advanced").open = mode === "custom";
  if (mode === "custom") return;
  $("strategy").value = mode === "quick" ? "diverse" : "full";
  $("budget").value = "150";
  $("intensity").value = "4";
  $("branch").value = "";
  $("siteMode").value = mode === "compare" ? "auto" : "smart";
  $("siteMode").onchange();
};
$("libDockSetup").addEventListener("change", event => {
  if (["siteMode", "strategy", "budget", "intensity", "branch"].includes(event.target.id))
    $("planMode").value = "custom";
});
function openOldList() {
  const params = new URLSearchParams(location.search);
  if (params.has("run") || params.has("archive")) return false;
  if (!["#analysis", "#archive"].includes(location.hash)) return false;
  location.replace(location.hash === "#archive" ? "/projects?type=archive" : "/projects");
  return true;
}
window.addEventListener("hashchange", openOldList);
function startLibrary() {
  if (openOldList()) return;
  const params = new URLSearchParams(location.search);
  const id = (params.get("archive") || params.get("run") || "").replaceAll("-", "").toLowerCase();
  if (params.has("archive") || params.has("run")) {
    if (!/^[a-f0-9]{32}$/.test(id)) {
      error(new Error("실행 주소를 확인하세요. 연구노트에서 작업을 다시 열 수 있습니다."));
    } else if (params.has("archive")) {
      openArchive(id);
      return;
    } else {
      showPane("analysis");
      selectRun(id).catch(error);
    }
  } else {
    const pending = pendingPanel();
    if (pending) submit(pending);
  }
  loadCatalog().catch(error);
}
startLibrary();

document.addEventListener("queuechange", ({detail}) => {
  if (job && detail.some(x => x.kind === "library" && x.id === job)) poll();
});

document.addEventListener("settingschange", () => { if (!busy && !submitting) estimate(); });
