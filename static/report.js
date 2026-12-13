"use strict";
(() => {
  const get = id => document.getElementById(id);
  const data = JSON.parse(get("data").textContent);
  const { request, rows, states } = data;
  const status = { complete: "완료", running: "진행 중", paused: "일시 중단", cancelled: "대기 취소", queued: "대기", failed: "실패" };
  const strategy = { full: "전수 도킹", diverse: "다양성 표본", hierarchy: "계층 탐색" };
  const site = request.recommendation ? "지능형 · " + smartSiteName(request.recommendation) : request.pocket ? "공통 포켓 #" + request.pocket : "여러 구조·포켓 자동 비교";
  const timestamp = new Date(data.exported).toLocaleString("ko-KR", { timeZoneName: "short" });
  get("title").textContent = request.accession + " · 패널 도킹 보고서";
  document.title = "PocketDock · " + get("title").textContent;
  get("settings").textContent = [data.category, data.profile, site, strategy[request.strategy],
    request.strategy === "full" ? "전체" : "최대 " + request.budget + "종",
    "구조 군집 " + (request.group ?? "전체"), "여백 " + (request.padding ?? "미기록") + " Å",
    "탐색 강도 " + request.exhaustiveness,
    "포켓 검사 " + (request.quality_policy === "standard" && request.quality_version
      ? "표준 · " + request.quality_version : "미기록")].join(" · ");
  if (request.execution) {
    const e = request.execution;
    get("settings").textContent += " · 최대 " + e.workers + "종 × CPU " + e.threads + "개";
    if (Number.isFinite(data.elapsed_seconds))
      get("settings").textContent += " · 패널 처리 " + Math.round(data.elapsed_seconds) + "초";
    if (Number.isFinite(data.compound_seconds))
      get("settings").textContent += " · 화합물별 시간 합계 " + Math.round(data.compound_seconds) + "초";
  }
  if (request.recommendation) {
    const evidence = document.createElement("p");
    evidence.textContent = smartEvidence(request.recommendation);
    get("settings").after(evidence);
  }
  get("stamp").textContent = timestamp + " 저장 · " + status[data.status] + " 시점의 결과";
  get("origin").textContent = "PocketDock " + data.report_version + " · 라이브러리 " + request.version + " · 물성 자료 " +
    Array.from(new Set(rows.map(r => r.property_version))).join(", ") + " · 실행 " + data.job +
    " · 계산 환경 " + (request.engine ? JSON.stringify(request.engine) : "미기록") +
    " · 패널 SHA-256 " + (data.panel_hash || "미기록") +
    " · 입력 조건 SHA-256 " + (data.context || "미기록") + (data.replay ? " · " + data.replay : "");
  const counts = { "패널": rows.length };
  for (const [code, label] of Object.entries(states)) {
    counts[label] = rows.filter(r => r.status === code).length;
    get("filter").add(new Option(label, code));
  }
  for (const [label, n] of Object.entries(counts)) {
    const group = document.createElement("span");
    const value = document.createElement("b");
    value.textContent = n.toLocaleString();
    group.append(label, value);
    get("summary").append(group);
  }

  if (rows.some(r => r.assessment)) {
    get("sort").add(new Option("구조 검토 등급별 독성 우선 순위", "toxicity"));
    get("settings").textContent += " · " + (rows.find(r => r.assessment).assessment.route === "dermal" ? "피부 국소" : "전신·경구");
  }
  const winners = new Map();
  const byRow = new Map();
  for (const r of rows) {
    const v = r.views.find(v => v.winner);
    if (!v) continue;
    const key = JSON.stringify([v.sid, v.id]);
    byRow.set(r, key);
    winners.set(key, [v.sid?.toUpperCase(), v.method, v.label, "#" + v.id].filter(Boolean).join(" · "));
  }
  const scope = get("pocketScope");
  for (const [key, label] of winners) scope.add(new Option(label, key));
  scope.hidden = winners.size < 2;
  scope.onchange = () => { get("sort").value = "asc"; refresh(); };
  const processed = rows.filter(r => r.status !== "unsearched").length;
  if (rows.length && (request.strategy !== "full" || processed < rows.length))
    get("stamp").textContent += " · " + (request.strategy !== "full" ? "표본 탐색" : "부분 결과") +
      " · 패널 " + (processed*100/rows.length).toFixed(1) + "% 처리. 미탐색은 계산하지 않은 화합물입니다.";
  let selection;
  let revision = 0;
  function message(text) {
    get("notice").textContent = text;
    get("notice").hidden = !text;
    setPoseVisible(!text);
    get("legend").hidden = !!text;
  }
  async function showSite() {
    const token = ++revision;
    const view = selection.views[get("sites").selectedIndex];
    const summary = get("poseSummary");
    summary.hidden = !view;
    summary.textContent = view ? poseText(view, selection.metrics) + (view.legacy ? " · 이전 기록 · 포즈 해시 미기록" : "") : "";
    if (!view) return message(selection.status === "unsearched" ? "아직 탐색하지 않은 화합물입니다." :
      [states[selection.status], selection.detail || "저장된 통과 포즈가 없습니다."].join(" · "));
    if (view.error) return message(view.error);
    const pocket = data.sites[view.site];
    message("3D 포즈를 준비하고 있습니다…");
    const current = () => token === revision;
    try {
      await drawLibraryPose({
        receptor_context: view.receptor_context, pocket_id: view.id, protein: data.proteins[pocket.protein], selection: pocket.selection, pose_sdf: view.sdf,
      }, selection.name, current);
      if (current()) message("");
    } catch (error) {
      if (current()) message("3D 화면을 열 수 없습니다. WebGL 설정을 확인하세요. " + error.message);
    }
  }
  get("sites").onchange = showSite;
  function fact(label, value, warn = false) {
    const group = document.createElement("div");
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = label;
    detail.textContent = value;
    if (warn) detail.className = "warning";
    group.append(term, detail);
    get("facts").append(group);
    return detail;
  }
  function select(r, tr) {
    selection = r;
    const previous = get("rows").querySelector(".selected");
    if (previous) {
      previous.classList.remove("selected");
      previous.querySelector("button").setAttribute("aria-pressed", "false");
    }
    tr.classList.add("selected");
    tr.querySelector("button").setAttribute("aria-pressed", "true");
    get("name").textContent = r.name;
    get("depiction").src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(r.svg);
    get("siteLabel").hidden = !r.views.length;
    get("sites").replaceChildren(...r.views.map(v => new Option([
      v.winner ? "대표" : "비교", v.sid?.toUpperCase(), v.method, v.label,
      "#" + v.id, v.energy.toFixed(2) + " kcal/mol",
    ].filter(Boolean).join(" · "), v.id, false, v.winner)));
    // The table shows the winner's score. Keep its error visible until the
    // reader explicitly chooses a different pose.
    get("sites").selectedIndex = r.views.findIndex(v => v.winner);
    get("facts").replaceChildren();
    fact("상태 · 선택 경로", [states[r.status], r.stage, r.detail, r.view_note].filter(Boolean).join(" · "));
    fact("물성 예측·계산값", propertyText(r));
    fact("독성 관련 기록", toxText(r));
    fact("입체구조 검토", stereoText(r), !!r.stereo.unassigned);
    for (const o of r.products) {
      const detail = fact(o.review ? "구매 보류 · 공급 구조 확인 필요" : "공급사 · 재고 기록",
        [o.name, o.vendor, o.sku, offerNote(o), o.smiles, ...(o.source_sheets || [])].filter(Boolean).join(" · "), o.review);
      if (!o.review && o.url?.startsWith("https://")) {
        const link = document.createElement("a");
        link.href = o.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "제품·재고 재확인";
        detail.append(" ", link);
      }
    }
    fact("구조 군집 · 파마코포어 군집", r.group + " · " + (r.pharm_group ?? "미지정"));
    fact("대표 포즈 · 구조 검토", auditText(r), r.warnings.length > 0 || !!r.interference?.length || !!r.standard_exclusions?.length);
    fact("입력과 대표 포즈", identityText(r));
    if (r.offer.observations?.length) fact("공급사 수용해도 (mM)",
      r.offer.observations.map(o => o.sheet + " 행 " + o.row + " · " + (o.water ?? "미기재")).join("\n"));
    showSite();
  }
  function refresh() {
    const term = get("search").value.trim().toLowerCase();
    const filter = get("filter").value;
    const tier = get("tier").value;
    const mixed = !scope.value && winners.size > 1;
    get("mixedWarning").hidden = !mixed;
    const order = get("sort");
    if (mixed) order.value = "name";
    order.disabled = mixed;
    const matches = rows.filter(r => (!scope.value || byRow.get(r) === scope.value) && (!tier || (r.tier === tier && (tier === "quarantined" || r.tier_rank))) && (!filter || r.status === filter) &&
      [r.name, r.cid, ...r.products.flatMap(o => [o.name || "", o.sku])].some(text => String(text).toLowerCase().includes(term)));
    const sort = get("sort").value;
    matches.sort((a, b) => {
      if (sort === "toxicity") {
        if (!a.tox_rank || !b.tox_rank) return Number(!a.tox_rank) - Number(!b.tox_rank);
        return a.tier.localeCompare(b.tier) || a.tox_rank - b.tox_rank;
      }
      if (sort === "name") return a.name.localeCompare(b.name);
      if (a.energy == null || b.energy == null) return Number(a.energy == null) - Number(b.energy == null);
      return (a.energy - b.energy) * (sort === "desc" ? -1 : 1);
    });
    get("count").textContent = matches.length + " / " + rows.length + "종";
    const body = get("rows");
    body.replaceChildren();
    get("list").scrollTop = 0;
    const next = matches.includes(selection) ? selection :
      matches.find(row => row.views.some(v => v.sdf && !v.error)) ?? matches[0];
    get("inspector").hidden = !next;
    if (!next) {
      revision++;
      selection = null;
      get("count").textContent = "검색 결과 없음";
      return;
    }
    let selectedRow;
    for (const r of matches) {
      const tr = body.insertRow();
      const button = document.createElement("button");
      button.textContent = button.title = r.name;
      button.setAttribute("aria-pressed", "false");
      tr.onclick = () => {
        select(r, tr);
        if (matchMedia("(max-width:850px)").matches) get("inspector").scrollIntoView();
      };
      const name = tr.insertCell();
      name.append(button);
      if (r.assessment) {
        const grade = document.createElement("small");
        grade.textContent = gradeText(r);
        name.append(document.createElement("br"), grade);
      }
      if (r.warnings.length || r.interference?.length) {
        const warning = document.createElement("small");
        warning.className = "warning";
        warning.textContent = [r.warnings[0], r.interference?.length ? "PAINS" : ""].filter(Boolean).join(" · ");
        name.append(warning);
      }
      tr.insertCell().textContent = r.energy == null ? "—" : r.energy.toFixed(2);
      tr.insertCell().textContent = states[r.status];
      if (next === r) selectedRow = tr;
    }
    if (next !== selection) select(next, selectedRow);
    else {
      selectedRow.classList.add("selected");
      selectedRow.querySelector("button").setAttribute("aria-pressed", "true");
    }
  }
  get("search").oninput = refresh;
  get("filter").onchange = refresh;
  get("sort").onchange = refresh;
  get("tier").onchange = refresh;
  refresh();
})();
