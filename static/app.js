"use strict";
const $ = (id) => document.getElementById(id);
let manualSite = null;
let target = null,
  structures = [],
  pockets = [],
  selected = null,
  geo = null,
  ligandMode = "smiles";
let viewer = null,
  poseModel = null,
  proteinText = "",
  runId = null,
  busy = false;
let generation = 0,
  queryVersion = 0,
  resultVersion = 0,
  pollTimer = null;
let bestViewer = null,
  scope = null;
const narrowScope = matchMedia("(max-width: 820px)");
function placeScope() {
  (narrowScope.matches ? $("compactScope") : $("autoOutput").parentElement)
    .insertBefore($("autoPanel"), narrowScope.matches ? null : $("autoOutput"));
}
placeScope();
narrowScope.addEventListener("change", placeScope);
function selectManual(row) {
  if (busy || submitting || target?.acc !== row.accession) return;
  manualSite = {kind:row.kind, sid:row.sid, pocket:row.id};
  $("runMode").value = "manual";
  $("advanced").open = true;
  $("runMode").onchange();
  $("runMode").focus();
}
function automatic() {
  return $("runMode").value !== "manual";
}
function policy() {
  return $("policyChoice").hidden ? "standard" : $("qualityPolicy").value;
}
function eligibleScope() {
  return policy() === "standard" ? scope?.passed :
    scope?.exploratory?.find(item => item.id === policy())?.passed;
}
$("qualityPolicy").onchange = () => { resetResults(); modeInfo(); updateLaunch(); };
function modeInfo() {
  const value = $("runMode").value;
  $("policyChoice").hidden = !(value === "auto" && scope?.passed === 0 && scope.exploratory?.length);
  $("manualFields").hidden = automatic();
  $("manualView").hidden = automatic();
  $("autoPanel").hidden = !automatic();
  $("autoOutput").hidden = !automatic();
  $("modeNote").textContent =
    value === "auto"
      ? "구조와 포켓을 비교한 뒤 대표 포즈를 고릅니다. 원래 결합한 성분은 결과에서 확인할 수 있습니다."
      : value === "all"
        ? "등록된 모든 후보를 순서대로 시도합니다. 후보가 많으면 오래 걸리며 실행 중 중단할 수 있습니다."
        : "직접 고른 구조와 포켓 한 곳에 도킹합니다.";
  $("scopeIntro").hidden = !!scope || !!target;
  if (automatic() || !geo) $("launchNote").hidden = true;
  if (target && automatic() && scope?.passed === 0) {
    $("launchNote").hidden = false;
    $("launchNote").textContent = policy() !== "standard"
      ? "탐색용 사전 통과 " + eligibleScope() + "개 · 자동 비교를 실행할 수 있습니다." : scope.pockets
      ? "사전 통과 0개 · 포켓 목록에서 직접 선택하거나 표적을 변경하세요."
      : "등록된 포켓이 없습니다.";
  }
  if (
    busy &&
    $("progressPanel").dataset.active === "true" &&
    $("progressPanel").open
  )
    return;
  $("launch").textContent =
    value === "auto"
      ? (policy() === "standard" ? "▷  자동 비교 실행" : "▷  탐색용 자동 비교 실행")
      : value === "all"
        ? "▷  전체 비교 실행"
        : "▷  선택한 포켓 도킹";
}
function placeResults(isAuto) {
  $("manualOutput").append($("results"));
}
let submitting = false,
  progressStart = 0,
  progressEnd = 0,
  trackingClock = false;
const jobLabels = {
  loading: "상태 확인 중",
  submitting: "접수 요청 중",
  queued: "실행 대기 중",
  running: "계산 진행 중",
  complete: "계산 완료",
  failed: "실행 실패",
  cancelled: "취소됨",
  no_match: "추천할 후보 없음",
};
function elapsedTime() {
  if (!progressStart) return "";
  const secs = Math.max(
    0,
    Math.floor(((progressEnd || Date.now()) - progressStart) / 1000),
  );
  return (
    "경과 " +
    Math.floor(secs / 60) +
    "분 " +
    String(secs % 60).padStart(2, "0") +
    "초"
  );
}
setInterval(() => {
  if (trackingClock) $("elapsed").textContent = elapsedTime();
}, 1000);
let cancelState = "";
function showProgress(job, record) {
  const active = ["loading", "submitting", "queued", "running"].includes(
    job.status,
  );
  const panel = $("progressPanel");
  $("addEvaluation").hidden = !["running","queued"].includes(job.status) || submitting;
  evaluationQueue.watch(active ? record.id : null);
  if (active && !panel.open) {
    cancelState = "";
    $("stopNote").hidden = true;
    $("progressLog").open = false;
    delete panel.dataset.phase;
    panel.showModal();
    $("progressTitle").focus();
  }
  panel.dataset.active = String(active);
  trackingClock = active;
  progressStart = job.submitted_at ? job.submitted_at * 1000 : record.date;
  progressEnd = active ? 0 : (job.updated_at || 0) * 1000;
  $("elapsed").textContent = active || progressEnd ? elapsedTime() : "";
  const stopping = active && (job.cancel_requested || cancelState === "sent");
  const label = stopping
    ? "중단 요청됨"
    : job.screen?.stopped && job.status === "complete"
      ? "중단 전 계산 결과 저장 완료"
      : job.starting ? "준비 중" : jobLabels[job.status] || job.status;
  const title = runLabel(record) + " · " + label;
  if ($("progressStatus").textContent !== title)
    $("progressStatus").textContent = title;
  const step = stopping
    ? "중단을 요청했습니다. " + job.step
    : job.starting ? evaluationQueue.startupText(job) : [job.step, job.error].filter(Boolean).join(" · ");
  if ($("progressStep").textContent !== step)
    $("progressStep").textContent = step;
  panel.dataset.status = job.status;
  $("connectionNote").hidden = true;
  const phase =
    job.status === "loading"
      ? 0
      : active
        ? job.phase === "save"
          ? 3
          : ["compute", "dock"].includes(job.phase) || job.screen
            ? 2
            : job.status === "running"
              ? 1
              : 0
        : ["complete", "no_match"].includes(job.status)
          ? 3
          : Number(panel.dataset.phase || 0);
  panel.dataset.phase = phase;
  [...$("progressPhases").children].forEach((item, i) => {
    item.className = i === phase ? "current" : i < phase ? "past" : "";
    if (i === phase) item.setAttribute("aria-current", "step");
    else item.removeAttribute("aria-current");
  });
  $("vinaMeter").hidden = job.phase !== "dock";
  if (Number.isFinite(job.vina_percent)) {
    $("vinaProgress").value = job.vina_percent;
    $("vinaValue").textContent = job.vina_percent + "%";
  } else {
    $("vinaProgress").removeAttribute("value");
    $("vinaValue").textContent = "준비 중";
  }
  const c = job.screen;
  $("progressCounts").hidden = !c;
  if (c) {
    const metrics = [
      ["좌표 검사", c.inspected ?? c.attempted],
      ["도킹 시도", c.docked ?? c.attempted],
      ["품질 통과", c.completed],
      ["제외", c.excluded ?? 0],
    ];
    $("progressCounts").replaceChildren(
      ...metrics.map(([label, count]) => {
        const item = el("span", label);
        item.prepend(el("b", Number(count || 0).toLocaleString()));
        return item;
      }),
    );
  }
  $("progressLog").hidden = !job.recent_steps?.length;
  if (job.recent_steps) {
    const log = job.recent_steps.map((e) => {
      const line = el("li", "");
      line.append(
        el(
          "time",
          new Date(e.at * 1000).toLocaleTimeString("ko-KR", { hour12: false }),
        ),
        e.step,
      );
      return line;
    });
    $("progressEvents").replaceChildren(...log);
  }
  const canStop =
    job.status === "queued" || (["auto", "all"].includes(record.mode) && job.status === "running");
  $("stopConfirm").querySelector("p").textContent = job.status === "queued"
    ? "대기 중인 작업을 취소할까요?"
    : "비교를 중단할까요? 이미 계산 중인 후보는 마친 뒤 중단합니다.";
  $("stopJob").hidden = !canStop || cancelState === "confirm";
  $("stopJob").dataset.ticket = job.status === "queued" ? job.ticket || "" : "";
  $("stopJob").disabled = stopping || cancelState === "sending" || (job.status === "queued" && !job.ticket);
  $("stopJob").textContent = stopping
    ? "중단 요청됨"
    : cancelState === "sending"
      ? "중단 요청 중…"
      : job.status === "queued" ? "대기 취소" : "비교 중단";
  $("stopConfirm").hidden = !canStop || stopping || cancelState !== "confirm";
  if (!active || stopping) $("stopNote").hidden = true;
  $("openResult").hidden = active;
  $("openResult").textContent = !runId
    ? "설정으로 돌아가기"
    : job.status === "complete"
      ? "결과 보기"
      : "실행 내역 보기";
  if (active) $("launch").textContent = label + "…";
  else modeInfo();
}
const progressPanel = $("progressPanel");
$("addEvaluation").onclick = () => {
  if (submitting || !runId) return;
  busy = false;
  resetResults();
  $("workspace").hidden = $("workHeading").hidden = false;
  $("resultTitle").textContent = "도킹 결과";
  cancelState = "";
  modeInfo();
  evaluationQueue.watch(null);
  history.replaceState(null, "", "/");
  $("workspace").scrollIntoView({block:"start"});
  $("message").textContent = "이전 작업은 계속 진행됩니다. 조건을 바꾸고 실행하면 대기열에 추가됩니다.";
};
progressPanel.addEventListener("cancel", (event) => {
  if (progressPanel.dataset.active === "true") event.preventDefault();
});
$("openResult").onclick = () => {
  progressPanel.close();
  if (runId) {
    $("results").focus({ preventScroll: true });
    $("results").scrollIntoView({ behavior: "smooth", block: "start" });
  }
};
$("stopJob").onclick = () => {
  const ticket = $("stopJob").dataset.ticket;
  if (ticket) {
    evaluationQueue.cancel([{kind:"workbench", id:runId, ticket, acc:records.find(r => r.id === runId)?.acc || "워크벤치"}]);
    return;
  }
  cancelState = "confirm";
  $("stopNote").hidden = true;
  $("stopJob").hidden = true;
  $("stopConfirm").hidden = false;
  $("keepRunning").focus();
};
$("keepRunning").onclick = () => {
  cancelState = "";
  $("stopConfirm").hidden = true;
  $("stopJob").hidden = false;
  $("stopJob").focus();
};
$("confirmStop").onclick = async () => {
  if (cancelState !== "confirm" || !busy || !runId) return;
  const id = runId;
  cancelState = "sending";
  $("stopConfirm").hidden = true;
  $("stopJob").hidden = false;
  $("stopJob").disabled = true;
  $("stopJob").textContent = "중단 요청 중…";
  try {
    await api("/api/jobs/" + id + "/cancel", {
      method: "POST",
      signal: AbortSignal.timeout(10000),
    });
    if (id === runId && busy) cancelState = "sent";
  } catch {
    if (id === runId && busy) {
      cancelState = "";
      $("stopNote").hidden = false;
      $("stopNote").textContent =
        "중단 접수 여부를 다시 확인합니다. 계산이 계속되면 중단을 다시 요청할 수 있습니다.";
    }
  }
};
function runLabel(r) {
  return [r.name, r.acc !== r.name && r.acc, r.ligand_label || "리간드 확인 중",r.quality_caption].filter(Boolean).join(" · ");
}
let records;
function validRecord(r) {
  return (
    r &&
    /^[0-9a-f]{32}$/.test(r.id) &&
    typeof r.sid === "string" &&
    typeof r.name === "string" &&
    Number.isFinite(r.date)
  );
}
try {
  records = JSON.parse(localStorage.getItem("pocketdock.jobs") || "[]").filter(
    validRecord,
  );
} catch {
  records = [];
}
function save() {
  try {
    localStorage.setItem("pocketdock.jobs", JSON.stringify(records, (key, value) => key === "ligand_label" ? undefined : value));
  } catch {
    /* Keep tracking in memory if browser storage is unavailable. */
  }
}
function el(tag, text, cls) {
  const n = document.createElement(tag);
  n.textContent = text;
  if (cls) n.className = cls;
  return n;
}
async function api(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const e = await response.json().catch(() => ({}));
    const error = Error(
      typeof e.detail === "string" ? e.detail : "요청을 처리할 수 없습니다.",
    );
    error.hasDetail = typeof e.detail === "string";
    error.status = response.status;
    throw error;
  }
  return response.json();
}
let checkedLigand = "", previewTimer, previewRevision = 0;
function checkLigand() {
  const token = ++previewRevision;
  clearTimeout(previewTimer);
  checkedLigand = "";
  $("inputPreview").hidden = true;
  const format = ligandMode;
  const value = format === "smiles" ? $("smiles").value.trim() : $("sdf").files[0];
  $("fileName").textContent = format === "sdf" ? value?.name || "" : "";
  const note = $("smilesCheck");
  note.textContent = value ? "입력 구조 확인 중…" : "";
  updateLaunch();
  if (!value) return;
  previewTimer = setTimeout(async () => {
    try {
      if (value.size > 150000) throw Error("SDF는 150 KB 이하로 올려 주세요.");
      const ligand = format === "smiles" ? value : await value.text();
      const response = await fetch("/api/smiles-preview", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({ligand, format}),
      });
      const data = await response.json();
      if (token !== previewRevision) return;
      if (!response.ok) throw Error(typeof data.detail === "string" ? data.detail : "리간드 입력을 확인하세요.");
      checkedLigand = value;
      $("inputPreview").src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(data.svg);
      $("inputPreview").hidden = false;
      note.textContent = "중원자 " + data.atoms + "개 · " + data.smiles +
        (data.missing ? " · 입체정보 " + data.missing + "곳 미지정. 생성된 배치는 실제 제품과 다를 수 있습니다." : "");
    } catch (error) {
      if (token === previewRevision) note.textContent = error.message;
    }
    updateLaunch();
  }, 250);
}
function updateLaunch() {
  const ligand =
    ligandMode === "smiles" ? $("smiles").value.trim() : $("sdf").files[0];
  $("launch").disabled =
    busy ||
    submitting ||
    (automatic() ? !target || !eligibleScope() : !geo) ||
    !ligand || checkedLigand !== ligand ||
    !$("exhaust").checkValidity() ||
    !$("padding").checkValidity();
}
function clearSite() {
  if (!automatic()) $("launchNote").hidden = true;
  showPocketReview();
  $("metricLabel").textContent = "HOTPocket 점수";
  selected = null;
  geo = null;
  $("message").textContent = "";
  ["mScore", "mResidues", "method"].forEach((id) => ($(id).textContent = "—"));
  $("pocketDetails").textContent =
    "포켓을 선택하면 잔기와 중심 좌표가 표시됩니다.";
  updateLaunch();
}
function clearDisplay() {
  if (viewer) {
    viewer.removeAllModels();
    viewer.render();
  }
  poseModel = null;
  proteinText = "";
  $("poseLegend").hidden = true;
  $("mId").textContent = "—";
  $("viewName").textContent = "구조 선택";
}
function resetResults() {
  if (busy || submitting) return;
  $("manualView").hidden = automatic();
  trackingClock = false;
  if (progressPanel.open) progressPanel.close();
  resultVersion++;
  clearTimeout(pollTimer);
  runId = null;
  busy = false;
  $("results").hidden = true;
  updateLaunch();
}
function renderStructure(reset = false) {
  if (!viewer || !proteinText) return;
  viewer.setStyle(
    { model: 0 },
    { cartoon: { color: "#72c7b7", thickness: 0.34 } },
  );
  if (geo) {
    const selection = {
      model: 0,
      or: geo.selection.map((r) =>
        r.icode ? r : { chain: r.chain, resi: r.resi },
      ),
    };
    viewer.addStyle(selection, {
      stick: { color: "#ffb459", radius: 0.19 },
      cartoon: { color: "#e8aa59" },
    });
  }
  if (reset) {
    viewer.zoomTo({ model: 0 });
    viewer.rotate(17, "y");
    viewer.rotate(40, "z");
    viewer.zoom(1.15);
  }
  viewer.render();
}
async function choosePocket(index) {
  const stamp = ++generation;
  resetResults();
  clearSite();
  if (poseModel && viewer) {
    viewer.removeModel(poseModel);
    poseModel = null;
    $("poseLegend").hidden = true;
  }
  const row = pockets[index];
  if (!row) {
    renderStructure();
    return;
  }
  selected = row;
  manualSite = { ...structures[$("struc").selectedIndex], pocket: row.id };
  $("pocket").selectedIndex = index;
  try {
    const value = await api("/api/geometry/" + target.acc + "/" + row.id);
    if (stamp !== generation) return;
    geo = value;
    $("launchNote").hidden = false;
    $("launchNote").textContent = (row.exclusion ? "사전 제외 · " + row.exclusion + ". " : "") +
      "직접 선택은 자동 비교의 품질 검사를 생략합니다.";
    showPocketReview(target.acc, row.id);
    $("mResidues").textContent = geo.selection.length + "개";
    const observed = row.method === "BioLiP2";
    $("metricLabel").textContent = observed ? "관찰 리간드" : "HOTPocket 점수";
    $("mScore").textContent = observed
      ? row.label
      : Number.isFinite(row.score) ? row.score.toFixed(3) : "미기록";
    $("method").textContent = row.method === "prank" ? "P2Rank" : row.method;
    $("pocketDetails").replaceChildren(
      el(
        "div",
        "중심 좌표 (Å)   " +
          geo.center.map((v) => v.toFixed(2)).join("   /   "),
      ),
      el("div", row.residues, "reslist"),
    );
    if (row.kind === "AF2")
      $("pocketDetails").append(
        el("div", "평균 pLDDT " + (Number.isFinite(row.confidence) ? row.confidence.toFixed(1) : "미기록")),
      );
    renderStructure();
    updateLaunch();
  } catch (e) {
    if (generation === stamp) $("message").textContent = e.message;
  }
}
function targetDescription(row, structure) {
  const aliasNote = row.match === "alias" && (row.matchedPrimary
    ? row.matchedPrimary + "과 다른 단백질입니다." : "별칭으로 선택한 표적입니다.");
  return [row.symbol, row.acc, row.protein || row.name, structure, aliasNote].filter(Boolean).join(" · ");
}
async function chooseStructure(index, savedPocket) {
  const stamp = ++generation;
  resetResults();
  clearSite();
  clearDisplay();
  $("pocket").replaceChildren();
  $("pocket").disabled = true;
  const item = structures[index];
  if (!item) return;
  manualSite = item;
  $("targetNote").textContent = targetDescription(target, item.kind + " " + item.sid.toUpperCase());
  const path = [target.acc, item.kind, item.sid].join("/");
  $("viewSource").textContent =
    item.kind === "PDB" ? "EXPERIMENTAL · PDB" : "PREDICTED · ALPHAFOLD V1";
  $("viewName").textContent = target.symbol || target.acc;
  $("viewerMessage").textContent = "구조와 포켓을 불러오는 중…";
  try {
    const rows = await api("/api/pockets/" + path);
    if (generation !== stamp) return;
    const resp = await fetch("/api/structure/" + path);
    if (!resp.ok) throw Error("구조 좌표를 불러올 수 없습니다.");
    const pdb = await resp.text();
    if (generation !== stamp) return;
    proteinText = pdb;
    pockets = rows;
    $("mId").textContent = item.sid.toUpperCase();
    $("viewerMessage").textContent = "";
    if (viewer) {
      viewer.addModel(pdb, "pdb");
      renderStructure(true);
    } else {
      $("viewerMessage").textContent = "3D 표시에는 WebGL이 필요합니다.";
    }
    if (!rows.length) {
      $("pocket").add(new Option("매핑된 포켓 없음", ""));
      $("message").textContent =
        "이 구조에 표적 잔기가 확인된 포켓이 없습니다. 다른 구조를 선택하세요.";
      return;
    }
    rows.forEach((r, i) => {
      const method = r.method === "prank" ? "P2Rank" : r.method;
      const label =
        r.method === "BioLiP2"
          ? "실험 · " + r.label
          : method + " · " + (Number.isFinite(r.score) ? r.score.toFixed(3) : "미기록");
      $("pocket").add(new Option(i + 1 + " · " + label, i));
    });
    $("pocket").disabled = false;
    const indexToLoad = savedPocket == null ? 0 : rows.findIndex(r => r.id === savedPocket);
    if (indexToLoad < 0) {
      $("pocket").selectedIndex = -1;
      $("message").textContent = "이전 포켓을 찾지 못했습니다. 포켓을 다시 선택하세요.";
      return;
    }
    await choosePocket(indexToLoad);
  } catch (e) {
    if (generation === stamp) {
      $("message").textContent = e.message;
      $("viewerMessage").textContent = "구조 로드 실패";
    }
  }
}
async function chooseTarget(row, preferred, restoring = false) {
  if (row.available === false) return;
  queryVersion++;
  const stamp = ++generation;
  if (target !== row) manualSite = null;
  target = row;
  scope = null;
  Preflight.reset("포켓 사전 검사 중…");
  modeInfo();
  if (!restoring) resetResults();
  clearSite();
  clearDisplay();
  $("matches").hidden = true;
  $("search").value = row.symbol || row.acc;
  $("targetNote").textContent = targetDescription(row, row.pdb && preferred && "PDB " + row.pdb.toUpperCase());
  $("pocket").replaceChildren();
  $("pocket").disabled = true;
  $("struc").replaceChildren();
  $("struc").disabled = true;
  try {
    const counts = await api("/api/coverage/" + row.acc);
    if (stamp !== generation) return;
    if (!Preflight.valid(counts, row.acc)) throw Error("표적의 사전 검사 정보를 확인할 수 없습니다. 다시 선택하세요.");
    scope = counts;
    $("qualityPolicy").replaceChildren(new Option("표준","standard"),
      ...(scope.exploratory || []).map(arm => new Option(arm.label,arm.id)));
    Preflight.render(scope, selectManual);
    modeInfo();
    updateLaunch();
    if (automatic()) return;
    const items = await api("/api/structures/" + row.acc);
    if (stamp !== generation) return;
    structures = items;
    structures.forEach((s, i) =>
      $("struc").add(
        new Option(
          s.kind +
            " · " +
            s.sid.toUpperCase() +
            (s.observed ? " · 실험 포켓" : ""),
          i,
        ),
      ),
    );
    $("struc").disabled = !items.length;
    const saved = manualSite;
    const sid = saved?.sid ?? preferred;
    const i = sid ? items.findIndex(s => s.sid === sid && (!saved || s.kind === saved.kind)) : 0;
    $("struc").selectedIndex = i;
    if (i < 0 && (saved || row.pdb)) throw Error("이전 구조를 찾지 못했습니다. 구조를 다시 선택하세요.");
    if (items.length) {
      $("struc").selectedIndex = Math.max(0, i);
      await chooseStructure($("struc").selectedIndex, saved?.pocket);
    }
  } catch (e) {
    if (stamp === generation) {
      if (!scope) Preflight.reset("사전 검사 정보를 불러오지 못했습니다.");
      $("message").textContent = e.message;
    }
  }
}
$("runMode").onchange = () => {
  resetResults();
  modeInfo();
  if (target) chooseTarget(target);
  else updateLaunch();
};
let searchTimer;
$("search").oninput = () => {
  const version = ++queryVersion,
    q = $("search").value.trim();
  ++generation;
  target = null;
  scope = null;
  Preflight.reset();
  modeInfo();
  resetResults();
  clearSite();
  clearDisplay();
  $("struc").replaceChildren();
  $("pocket").replaceChildren();
  $("struc").disabled = $("pocket").disabled = true;
  $("targetNote").textContent = "검색 결과에서 표적을 선택하세요.";
  $("matches").hidden = true;
  clearTimeout(searchTimer);
  if (!q) return;
  searchTimer = setTimeout(async () => {
    try {
      const rows = await api("/api/proteins?q=" + encodeURIComponent(q));
      if (queryVersion !== version) return;
      $("matches").replaceChildren();
      $("matches").hidden = false;
      const first = rows[0];
      if (first?.available === false) {
        const alias = rows.find(r => r.match === "alias" && r.acc !== first.acc);
        $("targetNote").textContent = [first.symbol, first.acc].filter(Boolean).join(" · ") +
          "의 구조가 현재 목록에 없습니다." +
          (alias ? " " + alias.symbol + " (" + alias.acc + ")은 다른 단백질입니다." : "");
      } else if (rows.some(r => r.match === "alias"))
        $("targetNote").textContent = "별칭이 일치하는 단백질이 있습니다. 유전자명과 UniProt ID를 확인한 뒤 선택하세요.";
      for (const r of rows) {
        const b = el("button", [r.symbol, r.acc].filter(Boolean).join(" · "));
        b.type = "button";
        if (r.auto_select) b.dataset.exact = "true";
        if (r.match === "alias") b.append(el("span", "별칭 일치", "targetTag"));
        if (r.match === "symbol") b.append(el("span", "유전자명 일치", "targetTag"));
        b.append(el("div", r.protein || r.name, "note"));
        if (r.pdb) b.prepend("PDB " + r.pdb.toUpperCase() + " · ");
        if (!r.available) {
          b.disabled = true;
          b.append(el("div", "현재 목록에 구조 없음", "targetUnavailable"));
        }
        b.onclick = () => {
          const matchedPrimary = r.match === "alias" && first.match === "symbol" &&
            first.symbol + " (" + first.acc + ")";
          if (r.pdb) {
            $("runMode").value = "manual";
            $("advanced").open = true;
          }
          chooseTarget({...r, matchedPrimary}, r.pdb);
        };
        $("matches").append(b);
      }
      if (!rows.length)
        $("matches").append(
          el("div", "일치하는 인간 단백질이 없습니다.", "note"),
        );
    } catch (e) {
      if (queryVersion === version) $("message").textContent = e.message;
    }
  }, 200);
};
$("search").onkeydown = (e) => {
  if (e.key === "Enter" && !e.isComposing && !$("matches").hidden) {
    e.preventDefault();
    $("matches").querySelector("button[data-exact]")?.click();
  }
};
$("struc").onchange = (e) => chooseStructure(Number(e.target.value));
$("pocket").onchange = (e) => choosePocket(Number(e.target.value));
$("reset").onclick = () => renderStructure(true);
function mode(value) {
  ligandMode = value;
  const smi = value === "smiles";
  $("smiles").hidden = !smi;
  $("upload").hidden = smi;
  $("example").hidden = !smi;
  $("smilesMode").classList.toggle("on", smi);
  $("sdfMode").classList.toggle("on", !smi);
  checkLigand();
}
$("smilesMode").onclick = () => mode("smiles");
$("sdfMode").onclick = () => mode("sdf");
$("example").onclick = () => {
  $("smiles").value = "Cn1c(=O)c2c(ncn2C)n(C)c1=O";
  checkLigand();
};
$("smiles").addEventListener("input", checkLigand);
checkLigand();
$("sdf").addEventListener("change", checkLigand);
["exhaust", "padding"].forEach((id) =>
  $(id).addEventListener("input", updateLaunch),
);
function fileLink(id, filename, label) {
  const link = el("a", label);
  link.href = "/api/jobs/" + id + "/" + filename;
  link.download = filename;
  return link;
}
async function showInteractions(body, id, stamp, saved, representative = true) {
  const section = el("section", "", "contact-report");
  section.append(el("h3", representative ? "대표 포즈의 잔기 접촉" : "선택한 포즈의 잔기 접촉"));
  body.append(section);
  try {
    const r =
      saved ||
      (await api("/api/jobs/" + id + "/interactions.json", {
        signal: AbortSignal.timeout(20000),
      }));
    if (stamp !== resultVersion) return;
    const metrics = el("dl", "", "contact-metrics");
    for (const [label, value] of [
      ["최단 원자 거리", r.min_distance_A.toFixed(2) + " Å"],
      ["접촉 잔기", r.residues.length + "개"],
      ["수소결합 후보", r.polar_pairs.length + "쌍"],
      ["입체 충돌 경고", r.clash_pairs + "쌍"],
    ]) {
      const group = el("div", "");
      group.append(el("dt", label), el("dd", value));
      if (label === "입체 충돌 경고" && r.clash_pairs > 0)
        group.className = "clash-warning";
      metrics.append(group);
    }
    section.append(
      metrics,
      el(
        "p",
        "리간드 각 중원자에서 가장 가까운 단백질 중원자까지 거리의 중앙값은 " +
          r.median_nearest_A.toFixed(2) +
          " Å입니다.",
        "note",
      ),
    );
    if (r.polar_pairs.length) {
      section.append(el("h4", "수소결합 후보 원자쌍"));
      const list = el("ul", "");
      for (const pair of r.polar_pairs) {
        const direction =
          pair.donor_sides.length === 2
            ? "양방향 가능"
            : pair.donor_sides[0] === "protein"
              ? "단백질이 공여체"
              : "리간드가 공여체";
        list.append(
          el(
            "li",
            pair.residue +
              " " +
              pair.protein_atom +
              " ↔ 리간드 " +
              pair.ligand_atom +
              " · " +
              pair.distance_A.toFixed(2) +
              " Å · " +
              direction,
          ),
        );
      }
      section.append(list);
    }
    if (r.residues.length) {
      const details = el("details", "");
      details.append(
        el(
          "summary",
          "잔기별 거리와 접촉 포즈 수 · " + r.residues.length + "개 잔기",
        ),
      );
      const table = el("table", "");
      const head = table.createTHead().insertRow();
      for (const col of [
        "체인·잔기",
        "단백질 ↔ 리간드 원자",
        "최단거리",
        "접촉 포즈",
      ])
        head.append(el("th", col));
      for (const row of r.residues) {
        const tr = table.insertRow();
        for (const cell of [
          row.residue,
          row.protein_atom + " ↔ " + row.ligand_atom,
          row.distance_A.toFixed(2) + " Å",
          row.contact_poses + " / " + r.pose_count,
        ])
          tr.insertCell().textContent = cell;
      }
      details.append(table);
      section.append(details);
    }
    const method = el("details", "");
    method.append(
      el("summary", "계산 기준과 해석"),
      el(
        "p",
        "도킹에 사용한 수용체 전체에서 선택한 포켓의 첫 포즈와 수용체의 중원자 간 거리 4.5 Å 이내를 접촉으로 셉니다. 접촉 포즈 수는 같은 수용체에 저장된 포즈 중 해당 잔기와 접촉한 개수입니다. 용액에서의 점유율이나 결합력을 뜻하지 않습니다.",
      ),
      el(
        "p",
        "수소결합 후보는 준비된 N/O 공여체와 N/O 수용체가 3.5 Å 이내인 원자쌍입니다. 거리만으로 판정하며 수소결합 각도는 반영하지 않습니다.",
      ),
      el(
        "p",
        "중원자 간 거리가 두 원자의 반데르발스 반지름 합의 75% 미만이면 입체 충돌 경고로 집계합니다. 같은 화합물의 실험 결합 포즈와 대응 원자가 있어야 RMSD로 실험 자세 재현성을 평가할 수 있습니다.",
      ),
    );
    section.append(method);
    if (representative) section.append(fileLink(id, "interactions.json", "대표 포즈 잔기 접촉 JSON"));
  } catch (e) {
    if (stamp === resultVersion)
      section.append(
        el("p", "잔기 접촉 분석을 불러오지 못했습니다. " + e.message, "note"),
      );
  }
}
function setupBox(options) {
  const button = $("boxToggle");
  button.hidden = true;
  button.onclick = null;
  button.setAttribute("aria-pressed", "false");
  const axes = ["x", "y", "z"];
  if (!options || axes.some(a => !Number.isFinite(options["center_" + a]) ||
      !Number.isFinite(options["size_" + a]) || options["size_" + a] <= 0)) return;
  const dimensions = axes.map(a => options["size_" + a].toFixed(1)).join(" × ") + " Å";
  button.textContent = "탐색 범위 보기 · " + dimensions;
  button.hidden = false;
  button.onclick = () => {
    const visible = button.getAttribute("aria-pressed") !== "true";
    button.setAttribute("aria-pressed", String(visible));
    button.textContent = (visible ? "탐색 범위 숨기기 · " : "탐색 범위 보기 · ") + dimensions;
    bestViewer.removeAllShapes();
    if (visible) {
      const corners = Array.from({length:8}, (_, i) => Object.fromEntries(axes.map((a,j) =>
        [a, options["center_" + a] + (i & (1 << j) ? 0.5 : -0.5) * options["size_" + a]])));
      corners.forEach((start, i) => {
        for (const step of [1,2,4]) if (!(i & step))
          bestViewer.addLine({start, end:corners[i + step], color:"#90ddff"});
      });
      bestViewer.zoomTo({model:0});
    } else {
      bestViewer.zoomTo({model:1});
      bestViewer.zoom(0.55);
    }
    bestViewer.render();
  };
}
function drawSavedView(data) {
  $("bestStage").hidden = false;
  if (!bestViewer) bestViewer = createStructureViewer("bestViewer");
  bestViewer.removeAllModels();
  bestViewer.removeAllShapes();
  setupBox(data.vina);
  const receptor = bestViewer.addModel(data.structure, "pdb");
  receptor.setStyle({}, { cartoon: { color: "#72c7b7" } });
  const site = {
    or: data.selection.map((r) =>
      r.icode ? r : { chain: r.chain, resi: r.resi },
    ),
  };
  bestViewer.addStyle(
    { model: 0, ...site },
    { stick: { color: "#ffb459", radius: 0.16 } },
  );
  let focus = { model: 0, ...site };
  if (data.pose) {
    const ligand = bestViewer.addModel(data.pose_sdf, "sdf");
    ligand.setStyle({}, { stick: { color: "#ff69b0", radius: 0.3 } });
    focus = { model: 1 };
  }
  const models = new Map();
  const root = $("bestContext");
  if (data.pose) ReceptorContext.mount(root, data.receptor_context, data.structure, (key, on, lines, color, zoom) => {
    if (key === "pose") {
      bestViewer.setStyle({model:1}, on ? {stick:{color, radius:0.3}} : {});
    } else {
      if (!models.has(key)) models.set(key, bestViewer.addModel(lines.join("\n")+"\nEND\n","pdb"));
      const model = models.get(key);
      model.setStyle({}, on ? {sphere:{color, radius:0.48}} : {});
      if (zoom) {
        const serial = zoom.map(line => Number(line.slice(6,11)));
        bestViewer.zoomTo({model:model.getID(),serial});
        bestViewer.zoom(0.55);
      }
    }
    bestViewer.render();
  });
  else root.replaceChildren();
  bestViewer.resize();
  bestViewer.zoomTo(focus);
  bestViewer.zoom(0.55);
  bestViewer.render();
}
async function showRepresentative(id, stamp, record, job) {
  const base = "/api/jobs/" + id + "/";
  const info = await api(base + "result.json");
  if (stamp !== resultVersion) return;
  const body = $("resultBody"),
    w = job.winner;
  if (info.accession !== record.acc || info.pocket.id !== w.id || info.pocket.sid !== w.sid)
    throw Error("저장한 대표 구조가 실행 기록과 일치하지 않습니다.");
  const evidence = el("details","");
  evidence.append(el("summary", "평가 내역과 대표 포즈 정보"), ...body.children,
    el("p", [w.kind, w.sid.toUpperCase(), "#" + w.id, info.structure_title].filter(Boolean).join(" · "), "note"));
  const q = info.quality;
  if (q) evidence.append(el("p", [
    w.kind === "AF2" ? "포켓 평균 pLDDT " + q.mean_plddt : "해상도 " + q.resolution + " Å",
    "표적 접촉 잔기 " + q.target_contacts + "개",
    "포켓 4.5 Å 이내 리간드 중원자 " + Math.round(q.pocket_contact_fraction * 100) + "%",
    q.removed_overlap && !info.receptor_context && "제거 성분 겹침 · " + q.removed_overlap,
  ].filter(Boolean).join(" · "), "note"));
  body.append(el("h3", runLabel(record), "winner"),
    el("p", "통과한 포즈 중 Vina 점수가 가장 낮은 후보가 대표입니다. 점수는 같은 구조와 포켓에서 비교하세요.", "note"), evidence);
  if (job.screen.stopped)
    body.append(el("p", "중단 시점까지의 부분 결과입니다."));
  const details = document.createElement("details");
  // Open on arrival: this table is the result, not an appendix to it. Leaving it
  // collapsed hid the per-candidate scores behind a click on the first screen.
  details.open = true;
  details.append(el("summary", "후보별 결과 · 상위 " + job.top.length + "개"));
  const table = document.createElement("table"),
    header = table.createTHead().insertRow();
  header.append(
    el("th", "구조"),
    el("th", "포켓"),
    el("th", "kcal/mol"),
    el("th", "포즈 간 RMSD 중앙값 (Å)"),
  );
  table.className = "candidate-table";
  const caption = $("selectedCaption");
  caption.setAttribute("role", "status");
  let request;
  async function selectCandidate(row) {
    request?.abort();
    const controller = new AbortController();
    request = controller;
    const current = () => stamp === resultVersion && request === controller;
    const representative = row.id === w.id;
    const name = [representative ? "대표" : "선택", row.sid.toUpperCase(), "포켓 #" + row.id,
      row.energy.toFixed(2) + " kcal/mol"].join(" · ");
    const detail = $("selectionDetails");
    detail.replaceChildren();
    $("bestContext").replaceChildren();
    for (const button of table.querySelectorAll("button")) {
      button.setAttribute(
        "aria-pressed",
        String(button.dataset.pocket === String(row.id)),
      );
    }
    $("boxToggle").hidden = true;
    $("bestStage").hidden = true;
    caption.textContent = name + " · 좌표 로딩 중…";
    try {
      const data = await api(base + "candidates/" + row.id + "/view", {
        signal: controller.signal,
      });
      if (!current()) return;
      if (data.pocket_id !== row.id || (data.job && data.job !== id) ||
          (data.accession && data.accession !== record.acc) || (data.sid && data.sid !== row.sid) ||
          (data.kind && data.kind !== row.kind) || (data.energy != null && data.energy !== row.energy))
        throw Error("선택한 후보와 좌표가 일치하지 않습니다.");
      if (representative || data.interactions) {
        void showInteractions(detail, id, stamp, data.interactions || info.interactions, representative);
      } else {
        detail.append(el("p","이 후보의 잔기 접촉 기록이 없습니다.", "note"));
      }
      drawSavedView({...data, vina: data.vina ?? (row.id === w.id && data.source === "original" ? info.vina : null)});
      const description =
        data.source === "catalog"
          ? "포켓 위치 · 이전 실행의 리간드 좌표 미보관"
          : data.source === "recalculated"
            ? "동일 조건으로 재계산한 포즈 1"
            : "도킹 포즈 1";
      caption.textContent = name + " · " + description;
    } catch (error) {
      if (!current()) return;
      $("boxToggle").hidden = true;
      $("bestStage").hidden = true;
      caption.textContent =
        name + " · 구조를 표시할 수 없습니다. 행을 눌러 다시 시도하세요.";
    }
  }
  const candidates = table.createTBody();
  for (const r of job.top) {
    const tr = candidates.insertRow();
    const button = el("button", r.sid.toUpperCase(), "candidate-choice");
    button.type = "button";
    button.dataset.pocket = r.id;
    button.setAttribute(
      "aria-label",
      r.sid.toUpperCase() + " " + r.method + " " + r.label + " 구조 보기",
    );
    const cell = tr.insertCell();
    cell.append(button);
    if (r.id === w.id) cell.append(el("small", "대표"));
    tr.onclick = () => selectCandidate(r);
    tr.insertCell().append(r.method + " " + r.label, el("small", "#" + r.id));
    tr.insertCell().textContent = r.energy.toFixed(2);
    const rmsd = tr.insertCell();
    if (Number.isFinite(r.pose_rmsd_median_A)) {
      rmsd.textContent =
        r.pose_rmsd_median_A.toFixed(2) + " · " + r.pose_rmsd_n + "개 비교";
    } else {
      const reason = {
        single_pose: "통과 포즈 1개",
        symmetry_limit: "대칭 대응 한도 초과",
        unavailable: "계산 불가",
      };
      rmsd.textContent =
        "— " + (reason[r.pose_rmsd_status] || "이전 실행 · 좌표 미보관");
    }
  }
  details.append(
    table,
    el(
      "p",
      "각 행에서 최저 점수의 통과 포즈를 기준으로 나머지 통과 포즈까지의 리간드 중원자 RMSD를 계산합니다. 값이 작을수록 이 실행에서 비슷한 자세가 나왔다는 뜻입니다. 실험 구조와의 오차는 이 값으로 알 수 없습니다.",
      "note",
    ),
  );
  $("candidatePane").append(
    details,
    fileLink(id, "result.zip", "대표 결과 ZIP"),
    fileLink(id, "comparison.csv", "시도 내역 CSV"),
    fileLink(id, "poses.pdbqt", "대표 도킹 포즈"),
  );
  $("workComparison").hidden = false;
  await selectCandidate(w);
}
async function observe(id) {
  clearTimeout(pollTimer);
  const stamp = ++resultVersion;
  runId = id;
  $("results").hidden = false;
  const body = $("resultBody");
  const record = records.find((r) => r.id === id);
  body.replaceChildren(el("p", "저장된 실행 확인 중…"));
  $("workComparison").hidden = true;
  for (const key of ["candidatePane","selectedCaption","selectionDetails","bestContext"]) $(key).replaceChildren();
  $("boxToggle").hidden = true;
  bestViewer?.removeAllModels();
  if (poseModel && viewer) {
    viewer.removeModel(poseModel);
    viewer.render();
    poseModel = null;
  }
  $("poseLegend").hidden = true;
  placeResults(record?.mode === "auto" || record?.mode === "all");
  $("bestStage").hidden = true;
  let received = false;
  try {
    const job = await api("/api/jobs/" + id, {
      cache: "no-store",
      signal: AbortSignal.timeout(10000),
    });
    received = true;
    if (stamp !== resultVersion) return;
    if (job.accession && record.acc && record.acc !== job.accession)
      throw Error("실행 기록과 결과의 UniProt ID가 다릅니다. 연구노트에서 다시 확인하세요.");
    if (job.accession) record.acc = job.accession;
    record.ligand_label = job.ligand_label;
    record.quality_caption = job.quality_caption;
    showProgress(job, record);
    if (record.status !== job.status) {
      record.status = job.status;
      save();
    }
    body.replaceChildren();
    if (job.status !== "complete") body.append(el("p", job.step));
    busy = job.status === "queued" || job.status === "running";
    updateLaunch();
    if (job.screen) {
      const c = job.screen;
      const counts =
        "excluded" in c
          ? "좌표 검사 " +
            c.inspected +
            " · 도킹 시도 " +
            c.docked +
            " · 최종 통과 " +
            c.completed +
            " · 품질 제외 " +
            c.excluded.toLocaleString() +
            " · 실행 실패 " +
            c.failed
          : "시도 " +
            c.attempted +
            " · 성공 " +
            c.completed +
            " · 실패 " +
            c.failed;
      body.append(
        el(
          "p",
          "전체 후보 " + c.total.toLocaleString() + "개 · " + counts,
          "note",
        ),
      );
      if (c.reasons?.length)
        body.append(
          el(
            "p",
            "주요 제외 사유 · " +
              c.reasons.map(([why, n]) => why + " (" + n + "개)").join(" / "),
            "note",
          ),
        );
    }
    if (busy) {
      pollTimer = setTimeout(() => observe(id), 1000);
      return;
    }
    if (["failed", "cancelled", "no_match"].includes(job.status)) {
      body.prepend(el("p", runLabel(record), "note"));
      if (job.status === "no_match" && job.screen?.docked === 0 && job.screen.catalog_passed == null)
        body.append(el("p", "도킹을 시작하지 않아 점수가 없습니다.", "note"));
      if (job.error) body.append(el("div", job.error, job.status === "failed" ? "error" : "note"));
      if (job.screen)
        body.append(fileLink(id, "comparison.csv", "비교 내역 CSV"));
      return;
    }
    if (job.winner) {
      await showRepresentative(id, stamp, record, job);
      return;
    }
    body.prepend(
      el(
        "div",
        runLabel(record) +
          " · " +
          record.sid.toUpperCase() +
          " · " +
          new Date(record.date).toLocaleString("ko-KR"),
        "note",
      ),
    );
    body.append(el("p", "지정한 포켓의 Vina 점수순입니다. 자동 비교의 접촉·충돌 기준은 적용하지 않았습니다.", "note"));
    const table = document.createElement("table"),
      head = table.createTHead().insertRow();
    head.append(
      el("th", "포즈"),
      el("th", "Vina 점수 (kcal/mol)"),
      el("th", "포즈 1 대비 RMSD (Å)"),
    );
    job.energies.forEach((energy, i) => {
      const r = table.insertRow();
      r.insertCell().textContent = i + 1;
      r.insertCell().textContent = energy.toFixed(3);
      const value = job.pose_rmsd_values_A?.[i];
      r.insertCell().textContent = Number.isFinite(value)
        ? value.toFixed(2) + (i === 0 ? " (기준)" : "")
        : "—";
    });
    body.append(
      table,
      el(
        "p",
        "같은 수용체 좌표계에서 각 포즈의 리간드 중원자가 포즈 1에서 얼마나 이동했는지 나타냅니다. 분자 대칭을 고려하며 리간드를 따로 정렬하지 않습니다.",
        "note",
      ),
    );
    if (!Array.isArray(job.pose_rmsd_values_A)) {
      body.append(
        el(
          "p",
          job.pose_rmsd_status === "symmetry_limit"
            ? "대칭 원자 대응 수가 계산 한도를 넘어 RMSD를 표시할 수 없습니다."
            : "저장된 포즈의 좌표 또는 원자 대응을 확인할 수 없어 RMSD를 표시할 수 없습니다.",
          "note",
        ),
      );
    }
    void showInteractions($("selectionDetails"), id, stamp);
    for (const [file, label] of [
      ["result.zip", "도킹 원본 ZIP"],
      ["poses.pdbqt", "도킹 포즈 (.pdbqt)"],
    ]) {
      const a = el("a", label);
      a.href = "/api/jobs/" + id + "/" + file;
      a.download = file;
      body.append(a);
    }
    const view = await api("/api/jobs/" + id + "/saved-view");
    if (stamp !== resultVersion) return;
    if (view.job !== id || view.accession !== record.acc || view.pocket_id !== record.pocket ||
        view.sid.toUpperCase() !== record.sid.toUpperCase())
      throw Error("실행 기록과 좌표 식별자가 일치하지 않습니다.");
    $("manualView").hidden = true;
    $("candidatePane").append(...Array.from(body.children).slice(1));
    $("selectedCaption").textContent = view.sid.toUpperCase() + " · 포켓 #" + view.pocket_id + " · 포즈 1 · " + job.energies[0].toFixed(2) + " kcal/mol";
    $("workComparison").hidden = false;
    drawSavedView({...view, pose:true});

  } catch (e) {
    if (stamp === resultVersion) {
      $("boxToggle").hidden = true;
      $("bestStage").hidden = true;
      if (
        !received &&
        (!e.status || e.status >= 500 || [408, 429].includes(e.status))
      ) {
        if (!progressPanel.open && busy) {
          showProgress(
            { status: "loading", step: "서버에서 작업 상태를 조회합니다." },
            record,
          );
        }
        if (busy)
          $("progressStatus").textContent =
            runLabel(record) + " · 서버 연결 확인 중";
        $("connectionNote").hidden = false;
        $("connectionNote").textContent =
          "마지막으로 확인한 단계입니다. 2초 뒤 작업 상태를 다시 조회합니다.";
        pollTimer = setTimeout(() => observe(id), 2000);
        return;
      }
      if (!received) {
        record.status = "failed";
        save();
        showProgress({ status: "failed", step: e.message }, record);
      }
      body.replaceChildren(el("p", e.message, "error"));
      busy = false;
      updateLaunch();
    }
  }
}
const pendingKey = "pocketdock.pending";
function persistPending(value) {
  try {
    if (value) sessionStorage.setItem(pendingKey, JSON.stringify(value));
    else sessionStorage.removeItem(pendingKey);
  } catch {
    /* This tab can still track the request in memory. */
  }
}
function submitFailed(record, e) {
  submitting = busy = false;
  showProgress({ status: "failed", step: e.message }, record);
  $("message").textContent = e.message;
  updateLaunch();
}
async function submitPending(pending, delay = 2000) {
  const { data, record } = pending;
  try {
    const { id } = await api("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
      signal: AbortSignal.timeout(20000),
    });
    record.id = id;
    history.replaceState(null, "", "/?run=" + encodeURIComponent(id));
    records = [record, ...records.filter((r) => r.id !== id)];
    save();
    persistPending(null);
    submitting = false;
    showProgress(
      { status: "queued", step: "서버가 작업을 접수했습니다." },
      record,
    );
    await observe(id);
  } catch (e) {
    if (
      !e.status ||
      (e.status >= 500 && !([502, 507].includes(e.status) && e.hasDetail))
    ) {
      $("connectionNote").hidden = false;
      $("connectionNote").textContent =
        "접수 응답을 확인할 수 없습니다. " +
        delay / 1000 +
        "초 뒤 같은 요청 번호로 다시 확인합니다.";
      pollTimer = setTimeout(
        () => submitPending(pending, Math.min(16000, delay * 2)),
        delay,
      );
    } else {
      persistPending(null);
      submitFailed(record, e);
    }
  }
}
$("launch").onclick = async () => {
  if ($("launch").disabled || busy || submitting || !target || (!automatic() && !selected)) return;
  if (!automatic() && (!geo || pockets[$("pocket").selectedIndex]?.id !== selected.id ||
      structures[$("struc").selectedIndex]?.sid !== selected.sid)) {
    $("message").textContent = "선택한 구조와 포켓을 다시 확인하세요.";
    return;
  }
  resetResults();
  submitting = true;
  busy = true;
  updateLaunch();
  $("message").textContent = "";
  const row = selected,
    acc = target.acc,
    name = target.symbol || acc,
    runMode = $("runMode").value,
    submitted = Date.now();
  showProgress(
    { status: "submitting", step: "서버에 도킹 작업을 요청하고 있습니다." },
    { name, date: submitted },
  );

  try {
    if (ligandMode === "sdf" && $("sdf").files[0].size > 150000)
      throw Error("SDF는 150 KB 이하로 올려 주세요.");
    const data = {
      accession: acc,
      mode: runMode,
      quality_policy: policy(),
      quality_version: scope.quality_version,
      pocket: runMode === "manual" ? row.id : null,
      format: ligandMode,
      ligand:
        ligandMode === "smiles"
          ? $("smiles").value.trim()
          : await $("sdf").files[0].text(),
      exhaustiveness: Number($("exhaust").value),
      padding: Number($("padding").value),
    };
    const id = crypto.randomUUID().replaceAll("-", "");
    data.request_id = id;
    const record = {
      id,
      acc,
      name,
      sid: runMode === "manual" ? row.sid : "자동 비교",
      mode: runMode,
      pocket: data.pocket,
      date: submitted,
      status: "queued",
    };
    const pending = { data, record };
    history.replaceState(null, "", "/");
    persistPending(pending);
    await submitPending(pending);
  } catch (e) {
    submitFailed({ name, date: submitted }, e);
  }
};
function openOldHistory() {
  if (location.hash !== "#history" || new URLSearchParams(location.search).has("run")) return false;
  location.replace("/projects");
  return true;
}
window.addEventListener("hashchange", openOldHistory);
(async () => {
  if (openOldHistory()) return;
  try {
    viewer = createStructureViewer("viewer", { antialias: true });
    new ResizeObserver(() => {
      viewer.resize();
      viewer.render();
    }).observe($("viewer"));
  } catch {
    viewer = null;
  }
  modeInfo();
  save();
  const stamp = queryVersion;
  let pending;
  try {
    const stored = JSON.parse(sessionStorage.getItem(pendingKey));
    if (
      validRecord(stored?.record) &&
      stored.data?.request_id === stored.record.id
    )
      pending = stored;
  } catch {
    /* Ignore incomplete browser history. */
  }
  const linkId = new URLSearchParams(location.search).get("run")?.replaceAll("-", "").toLowerCase();
  let linked;
  if (linkId) {
    // Opening a saved link must never submit another job from the same tab.
    pending = null;
    try {
      const data = await api("/api/projects?summary=true", {cache:"no-store",signal:AbortSignal.timeout(10000)});
      linked = data.items.find(r => r.kind === "workbench" && r.id === linkId);
      if (linked) {
        linked.name = linked.gene?.split(" ")[0] || linked.name || linked.acc;
        records = [linked, ...records.filter(r => r.id !== linkId)];
        save();
      }
    } catch {
      linked = records.find(r => r.id === linkId);
      $("message").textContent = "서버 기록을 불러오지 못했습니다. 연결을 확인해 주세요.";
      if (!linked) return;
    }
    if (!linked) {
      $("message").textContent = "요청한 실행 기록을 찾지 못했습니다.";
      return;
    }
  }
  if (runId || busy || submitting) return;
  const recent = pending?.record || linked;
  const tracking = recent && (pending || ["running", "queued"].includes(recent.status));
  if (linked && !tracking) {
    // A stored result owns its inputs and pose. Do not show a new form with
    // default inputs or start a second target lookup beside it.
    $("workspace").hidden = $("workHeading").hidden = true;
    setRecordView(true);
    $("resultTitle").textContent = "워크벤치 결과 · 작업 #" + linked.id.slice(0,6);
    await observe(linked.id);
    return;
  }
  if (tracking) {
    busy = true;
    submitting = Boolean(pending);
    showProgress(
      {
        status: "loading",
        step: "이 탭의 실행 상태를 다시 확인하고 있습니다.",
      },
      recent,
    );
    updateLaunch();
    if (pending) void submitPending(pending);
    else void observe(recent.id);
  }
  try {
    const hits = await api(
      "/api/proteins?q=" + encodeURIComponent(recent?.acc || "BRD4"),
      { signal: AbortSignal.timeout(8000) },
    );
    const hit = hits.find(r => r.available && (recent?.acc
      ? r.acc === recent.acc : r.symbol === "BRD4" && r.auto_select));
    if (stamp === queryVersion && hit) await chooseTarget(hit, recent?.sid || "2oss", true);
  } catch (e) {
    $("message").textContent = e.message;
  }
})();

document.addEventListener("queuechange", ({detail}) => {
  for (const item of detail) {
    if (!item.cancelled || item.kind !== "workbench") continue;
    const record = records.find(r => r.id === item.id);
    if (record) record.status = "cancelled";
  }
  if (busy && runId && detail.some(x => x.kind === "workbench" && x.id === runId)) observe(runId);
});
