"use strict";
// Both pages use the catalog verdict returned by the server. Fetch coordinates
// only after an explicit selection, independently of the active docking input.
const Preflight = (() => {
  const root = document.getElementById("scopeSummary");
  const dialog = document.createElement("dialog");
  dialog.className = "pf-browser";
  dialog.setAttribute("aria-labelledby", "pfTitle");
  dialog.innerHTML = `
    <div class="pf-top"><h2 id="pfTitle"></h2><button type="button" data-pf="close">닫기</button></div>
    <div class="pf-tools">
      <input type="search" maxlength="100" aria-label="포켓 검색" placeholder="구조 ID, 포켓 번호, 방법, 잔기" data-pf="query">
      <select data-pf="status" aria-label="사전 판정"></select>
      <a data-pf="csv" download>검색 결과 CSV ↓</a>
    </div>
    <p class="note">목록의 점수는 HOTPocket의 예측값입니다. 사전 통과 후에도 구조 좌표와 도킹 포즈를 검사합니다.</p>
    <div class="pf-body">
      <div>
        <div class="pf-scroll"><table aria-label="포켓 사전 검사"><thead><tr>
          <th><button data-sort="structure">구조</button></th>
          <th><button data-sort="id">포켓</button></th>
          <th><button data-sort="score">점수</button></th>
          <th><button data-sort="confidence">평균 pLDDT</button></th>
          <th>사전 판정</th>
        </tr></thead><tbody></tbody></table></div>
        <div class="pf-pages"><button data-pf="prev">이전 페이지</button><span data-pf="page" role="status"></span><button data-pf="next">다음 페이지</button></div>
      </div>
      <div class="pf-preview">
        <strong data-pf="selected">포켓을 선택하세요.</strong>
        <div id="pfScene" hidden></div>
        <p data-pf="info" role="status">행을 누르면 이곳에 포켓과 주변 성분이 표시됩니다.</p>
        <div data-pf="actions"></div>
      </div>
    </div>`;
  document.body.append(dialog);
  const get = name => dialog.querySelector('[data-pf="' + name + '"]');
  const scene = dialog.querySelector("#pfScene");
  const make = (tag, text, cls = "") => Object.assign(document.createElement(tag),
    {textContent: text, className: cls});
  const button = (text, onclick) => Object.assign(make("button", text), {type:"button", onclick});
  const fmt = n => n.toLocaleString("ko-KR");
  const source = k => k === "AF2" ? "AlphaFold" : k;
  const label = r => [r.symbol, r.protein, r.accession].filter(Boolean).join(" · ");
  let scope, manual, viewer, listRequest, viewRequest, timer, offset, sort, direction;
  async function json(path, signal) {
    const response = await fetch(path, {signal});
    if (!response.ok) throw Error("자료를 불러오지 못했습니다.");
    return response.json();
  }
  const valid = (s, acc) => s?.accession === acc && Number.isInteger(s.passed) &&
    s.passed >= 0 && s.passed + s.excluded === s.pockets && Array.isArray(s.reasons) &&
    Array.isArray(s.kinds);
  function clearSelection() {
    viewRequest?.abort();
    viewer?.removeAllModels();
    scene.hidden = true;
    get("selected").textContent = "포켓을 선택하세요.";
    get("info").textContent = "행을 누르면 이곳에 포켓과 주변 성분이 표시됩니다.";
    get("actions").replaceChildren();
  }
  function close() {
    clearTimeout(timer);
    listRequest?.abort();
    clearSelection();
    dialog.close();
  }
  get("close").onclick = close;
  dialog.oncancel = close;
  function reset(text = "") {
    if (dialog.open) close();
    scope = manual = null;
    root.hidden = !text;
    root.replaceChildren();
    if (text) root.append(make("p", text, "note"));
  }
  function render(info, selectManual) {
    reset();
    scope = info;
    manual = selectManual;
    root.hidden = false;
    const ok = info.passed > 0;
    const top = make("div", "", "pf-top");
    top.append(make("h2", info.exploratory?.length && manual ? "표준 포켓 사전 검사" : "포켓 사전 검사"), make("span",
      ok ? "✓ 후보 있음" : info.pockets ? "표준 통과 없음" : "포켓 없음", "pf-badge"));
    root.dataset.pass = String(ok);
    const counts = make("div", "", "pf-counts");
    for (const [name, n] of [["구조",info.structures],["포켓 후보",info.pockets],["사전 통과",info.passed]]) {
      const cell = make("div");
      cell.append(make("span",name), make("strong",fmt(n)), "개");
      counts.append(cell);
    }
    root.append(top, make("p", [label(info), ...info.kinds.map(source)].join(" · "), "pf-id"), counts);
    const message = !info.pockets ? "현재 목록에 포켓이 없습니다. 다른 표적을 선택하세요." :
      !ok ? "표준 자동 비교에 사용할 수 있는 포켓이 없습니다." :
      "통과한 후보의 구조 좌표를 검사한 뒤 도킹합니다.";
    root.append(make("p", message, "pf-verdict"));
    if (!info.pockets) return;
    if (info.reasons.length) {
      const reasons = make("details");
      reasons.open = !ok;
      reasons.append(make("summary", "제외 사유 · " + fmt(info.excluded) + "개"));
      for (const r of info.reasons) {
        const row = button(r.reason, () => open(r.reason));
        row.append(make("strong", fmt(r.count) + "개 ›"));
        reasons.append(row);
      }
      reasons.append(make("small", "후보마다 처음 해당한 사유를 한 번만 셉니다."));
      root.append(reasons);
    }
    const actions = make("div", "", "pf-actions");
    actions.append(button("포켓 목록 보기", () => open()));
    if (manual && !ok) actions.append(make("small","목록에서 포켓을 직접 선택할 수 있습니다."));
    root.append(actions);
  }
  function open(reason = "") {
    sort = "score";
    direction = "desc";
    dialog.querySelector("h2").textContent = label(scope);
    get("query").value = "";
    get("status").replaceChildren(new Option("전체 후보","all"), new Option("사전 통과","passed"),
      new Option("사전 제외","excluded"), ...scope.reasons.map(r => new Option(r.reason,r.reason)));
    get("status").value = reason || "all";
    dialog.showModal();
    load(0);
  }
  async function load(start) {
    clearTimeout(timer);
    listRequest?.abort();
    clearSelection();
    const acc = scope.accession;
    const request = listRequest = new AbortController();
    offset = start;
    const status = get("status").value;
    const params = new URLSearchParams({sort, direction, q:get("query").value, offset, limit:20});
    if (["all","excluded","passed"].includes(status)) params.set("status", status);
    else params.set("exclusion", status);
    const url = "/api/preflight/" + acc + "?" + params;
    const tbody = dialog.querySelector("tbody");
    tbody.replaceChildren();
    get("page").textContent = "조회 중…";
    get("prev").disabled = get("next").disabled = true;
    get("csv").removeAttribute("href");
    for (const b of dialog.querySelectorAll("[data-sort]"))
      b.parentElement.setAttribute("aria-sort", sort !== b.dataset.sort ? "none" :
        direction === "asc" ? "ascending" : "descending");
    try {
      const page = await json(url, request.signal);
      if (request.signal.aborted) return;
      if (page.accession !== acc || page.items.some(r => r.accession !== acc)) throw Error();
      for (const row of page.items) {
        const tr = tbody.insertRow();
        const choose = () => select(row, tr);
        const name = button(row.sid.toUpperCase(), choose);
        name.setAttribute("aria-label", row.sid.toUpperCase() + " 포켓 " + row.id + " 보기");
        tr.insertCell().append(name,make("small",source(row.kind)));
        tr.insertCell().append("#" + row.id,make("small",row.method + " " + (row.label ?? "")));
        tr.insertCell().textContent = row.score == null ? "—" : String(row.score);
        tr.insertCell().textContent = row.kind !== "AF2" || row.confidence == null ? "—" : Number(row.confidence.toFixed(3)).toString();
        tr.insertCell().textContent = row.reason || "통과";
        tr.onclick = e => { if (!e.target.closest("button")) choose(); };
      }
      get("page").textContent = page.matches ? fmt(start+1) + "–" + fmt(start+page.items.length) +
        " / " + fmt(page.matches) : "검색 결과가 없습니다.";
      get("prev").disabled = !start;
      get("next").disabled = start + page.items.length >= page.matches;
      if (page.matches) get("csv").href = url + "&download=true";
      dialog.querySelector(".pf-scroll").scrollTop = 0;
    } catch {
      if (!request.signal.aborted) get("page").textContent = "목록을 불러오지 못했습니다. 다시 열어 주세요.";
    }
  }
  async function select(row, tr) {
    clearSelection();
    const request = viewRequest = new AbortController();
    const acc = scope.accession;
    for (const b of dialog.querySelectorAll("tbody button"))
      b.setAttribute("aria-pressed", String(tr.contains(b)));
    get("selected").textContent = row.sid.toUpperCase() + " · 포켓 #" + row.id + " · " + row.residue_count + "개 잔기";
    const info = get("info");
    info.textContent = "구조 좌표를 확인하고 있습니다…";
    try {
      const r = await json("/api/review/" + acc + "/" + row.id, request.signal);
      if (request.signal.aborted) return;
      if (r.accession !== acc || r.pocket !== row.id || r.kind !== row.kind || r.sid !== row.sid) throw Error();
      info.textContent = (row.reason || "사전 통과") + " · 5 Å 이내 제거 성분 · " + ReceptorContext.preview(r.receptor_context);
      if (manual) get("actions").append(button("이 포켓 직접 선택", () => {
        const action = manual;
        close();
        action(row);
      }));
      const response = await fetch("/api/structure/" + [acc,row.kind,row.sid].join("/"), {signal:request.signal});
      if (!response.ok) throw Error();
      const pdb = await response.text();
      if (request.signal.aborted) return;
      scene.hidden = false;
      viewer ??= createStructureViewer("pfScene");
      viewer.resize();
      viewer.addModel(pdb, "pdb");
      viewer.setStyle({}, {cartoon:{color:"#71c2b3"}});
      const selection = {or:r.selection.map(x => x.icode ? x : {chain:x.chain,resi:x.resi})};
      viewer.addStyle(selection, {stick:{radius:.2,color:"#ffbc60"}});
      viewer.zoomTo(selection);
      viewer.zoom(.64);
      viewer.render();
    } catch {
      if (request.signal.aborted) return;
      scene.hidden = true;
      info.textContent = get("actions").childElementCount ? info.textContent + " · 3D 표시 불가" :
        "이 포켓의 좌표를 확인하지 못했습니다. 연결 또는 잔기 매핑을 확인하세요.";
    }
  }
  get("query").oninput = () => {
    clearTimeout(timer);
    listRequest?.abort();
    get("csv").removeAttribute("href");
    clearSelection();
    dialog.querySelector("tbody").replaceChildren();
    get("prev").disabled = get("next").disabled = true;
    get("page").textContent = "조회 중…";
    timer = setTimeout(() => load(0), 220);
  };
  get("status").onchange = () => load(0);
  get("prev").onclick = () => load(Math.max(0,offset-20));
  get("next").onclick = () => load(offset+20);
  for (const b of dialog.querySelectorAll("[data-sort]")) b.onclick = () => {
    direction = sort === b.dataset.sort && direction === "desc" ? "asc" : "desc";
    sort = b.dataset.sort;
    load(0);
  };
  return {valid, render, reset};
})();
