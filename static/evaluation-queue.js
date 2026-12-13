"use strict";
// The two result renderers use different URLs but belong to the same record list.
function setRecordView(open) {
  const current = open ? "/projects" : location.pathname;
  for (const link of document.querySelectorAll("header nav a")) {
    const active = link.pathname === current;
    link.classList.toggle("current", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const back = document.querySelector(".back-to-records");
  back.hidden = !open;
  back.onclick = event => {
    // Restore the search and scroll position only when the list was the previous page.
    const nav = window.navigation;
    const previous = nav?.currentEntry && nav.entries()[nav.currentEntry.index - 1]?.url;
    if (!previous || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const page = new URL(previous);
    if (page.origin !== location.origin || page.pathname !== "/projects") return;
    event.preventDefault();
    history.back();
  };
}

// The server owns ordering across tabs and across both evaluation types.
const evaluationQueue = (() => {
  // A run's progress dialog belongs to its page. The queue can be opened
  // independently, including while editing a note or setting up another run.
  const progressDialog = document.querySelector("dialog.run-progress");
  const details = progressDialog?.querySelector("[data-queue-details]");
  const closeDetails = details?.querySelector("[data-close-details]");
  let expanded = false;
  const bar = document.createElement("div");
  bar.className = "queue-bar";
  bar.hidden = true;
  bar.innerHTML = `
    <div class="queue-strip">
      <strong>실행 대기열</strong>
      <span class="queue-state" role="status"></span>
      <span class="queue-active"></span>
      <button type="button" id="openQueue" aria-haspopup="dialog" aria-controls="queueDialog">대기열 열기</button>
    </div>`;
  document.querySelector("header").after(bar);
  new ResizeObserver(() => {
    document.documentElement.style.setProperty("--queue-bar-height", bar.offsetHeight + "px");
  }).observe(bar);
  const overview = document.createElement("dialog");
  overview.id = "queueDialog";
  overview.className = "run-progress";
  overview.setAttribute("aria-labelledby","queueTitle");
  overview.innerHTML = `
    <div class="between progress-heading">
      <h2 id="queueTitle" tabindex="-1" autofocus>실행 대기열</h2>
      ${location.pathname === "/projects" ? "" : '<a class="notes-link" href="/projects">연구노트 열기</a>'}
      <button type="button" class="queue-close">닫기</button>
    </div>
    <div class="progress-body">
      <p class="queue-message" role="status" hidden></p>
      <details class="eval-queue" open hidden><summary>실행 순서</summary><ol aria-label="작업 실행 순서"></ol><p></p></details>
    </div>`;
  document.body.append(overview);
  const overviewTray = overview.querySelector(".eval-queue");
  const message = overview.querySelector(".queue-message");
  bar.querySelector("button").onclick = () => {
    overviewTray.open = true;
    overview.showModal();
    if (latest) render(overviewTray, latest);
    overviewTray.querySelector("ol").scrollTop = 0;
    overview.scrollTop = 0;
    refresh();
  };
  overview.querySelector(".queue-close").onclick = () => overview.close();
  const trays = [...document.querySelectorAll(".eval-queue")];
  let current = null, timer, revision = 0;
  const element = (tag, cls, text = "") => Object.assign(document.createElement(tag), {className:cls, textContent:text});
  const pending = new Set(), selected = new Set();
  let latest, drag, changing = false;
  const button = (cls, label, click) => {
    const node = element("button", cls, label);
    node.type = "button";
    node.onclick = click;
    return node;
  };
  const percentFormat = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 1 });
  function panelPercent(processed, target) {
    if (processed >= target) return "100%";
    const rate = 100 * processed / target;
    if (rate > 0 && rate < 0.1) return "0.1% 미만";
    return percentFormat.format(Math.min(rate, 99.9)) + "%";
  }
  function durationText(seconds) {
    if (seconds < 60) return "1분 미만";
    const minutes = Math.ceil(seconds / 60);
    const hours = Math.floor(minutes / 60);
    if (hours >= 24) return "약 " + Math.floor(hours / 24) + "일" + (hours % 24 ? " " + hours % 24 + "시간" : "");
    if (!hours) return "약 " + minutes + "분";
    return "약 " + hours + "시간" + (minutes % 60 ? " " + minutes % 60 + "분" : "");
  }
  async function change(path, body, method = "POST") {
    let res;
    try {
      res = await fetch("/api/queue/" + path, {
        method, headers:{"Content-Type":"application/json"},body:JSON.stringify(body),
        signal:AbortSignal.timeout(15000)
      });
    } catch {
      throw Error("처리 여부를 확인하지 못했습니다. 최신 대기열을 확인하세요.");
    }
    if (!res.ok) throw Error(res.status === 409 ? "다른 창에서 변경됐습니다. 최신 순서를 확인하세요." : "서버에서 변경을 확인하지 못했습니다.");
    return res.json();
  }
  async function command(path, body, method) {
    if (changing) return;
    changing = true;
    try { await change(path, body, method); }
    catch (e) { notice(e.message); }
    finally { changing = false; refresh(); }
  }
  function move(ticket, destination, rev) {
    if (rev !== latest.revision) return notice("대기열이 변경됐습니다. 순서를 다시 확인하세요.");
    const tickets = latest.items.filter(i=>!i.running).map(i=>i.ticket);
    const from = tickets.indexOf(ticket);
    if (from < 0 || destination < 0 || destination >= tickets.length || from === destination) return;
    tickets.splice(from, 1);
    tickets.splice(destination, 0, ticket);
    command("order", {revision:rev, tickets}, "PUT");
  }
  function controls(item, row) {
    const key = item.ticket;
    const group = element("div","eval-move");
    const input = element("input","");
    input.type = "checkbox";
    input.setAttribute("aria-label", (item.acc || "작업") + " #" + item.id.slice(0,6) + " 선택");
    input.onchange = () => {
      if (input.checked) selected.add(key);
      else selected.delete(key);
      for (const tray of trays) render(tray,latest);
    };
    group.append(input);
    for (const [delta, symbol] of [[-1,"↑"],[1,"↓"]]) {
      const b = button("", symbol, () => move(key, Number(row.dataset.index) + delta, latest.revision));
      b.setAttribute("aria-label", delta === -1 ? "한 칸 위로" : "한 칸 아래로");
      group.append(b);
    }
    row.draggable = true;
    row.ondragstart = e => {
      drag = {key, rev:latest.revision};
      e.dataTransfer.setData("text/plain", key);
      e.dataTransfer.effectAllowed = "move";
    };
    row.ondragend = () => { drag = null; document.querySelectorAll(".drop-zone").forEach(x=>x.classList.remove("drop-zone")); };
    row.ondragover = e => {
      if (!drag) return;
      e.preventDefault();
      row.classList.add("drop-zone");
    };
    row.ondragleave = () => row.classList.remove("drop-zone");
    row.ondrop = e => {
      e.preventDefault();
      if (drag) move(drag.key, Number(row.dataset.index), drag.rev);
      row.classList.remove("drop-zone");
    };
    row.append(group);
  }
  let clearNotice;
  function notice(message) {
    clearTimeout(clearNotice);
    for (const tray of trays) {
      let output = tray.querySelector(".eval-notice");
      if (!output) {
        output = element("div","eval-notice");
        output.setAttribute("role","status");
        tray.querySelector("summary").after(output);
      }
      output.textContent = message;
    }
    clearNotice = setTimeout(() => {
      for (const tray of trays) tray.querySelector(".eval-notice")?.remove();
      refresh();
    }, 5500);
  }
  function syncButtons() {
    for (const button of document.querySelectorAll(".eval-cancel")) {
      const sending = pending.has(button.dataset.ticket);
      button.disabled = sending;
      button.textContent = sending ? "취소 중…" : "취소";
    }
    for (const button of document.querySelectorAll(".eval-clear")) button.disabled = pending.size > 0;
  }
  async function cancel(items) {
    const targets = items.filter(x => x.ticket && !x.running && !pending.has(x.ticket));
    if (!targets.length) return;
    const one = targets[0];
    const question = targets.length === 1
      ? label(one) + " · #" + one.id.slice(0,6) + " 대기를 취소할까요?"
      : "대기 중인 " + targets.length + "건을 모두 취소할까요?";
    if (!window.confirm(question + "\n이미 계산을 시작한 작업은 계속 진행됩니다.")) return;
    targets.forEach(x => pending.add(x.ticket));
    syncButtons();
    try {
      const {cancelled} = await change("cancel", {tickets:targets.map(x=>x.ticket)});
      for (const target of targets) {
        target.cancelled = cancelled.includes(target.ticket);
        if (target.cancelled) selected.delete(target.ticket);
      }
      const skipped = targets.length - cancelled.length;
      notice("대기 " + cancelled.length + "건을 취소했습니다." +
        (skipped ? " " + skipped + "건은 상태가 바뀌어 건너뛰었습니다." : ""));
    } catch (e) { notice(e.message); }
    targets.forEach(x => pending.delete(x.ticket));
    syncButtons();
    refresh();
    document.dispatchEvent(new CustomEvent("queuechange", {detail:targets}));
  }
  // Both the live queue and saved results use the same identifiers and labels.
  const modes = {manual:"포켓 지정",auto:"자동 비교",all:"전체 비교",full:"전수 도킹",diverse:"다양성 표본",hierarchy:"계층 탐색"};
  const keyOf = item => item.kind + "/" + item.id;
  const label = item => (String(item.gene || item.acc || "").split(" ")[0] || "작업 정보 없음") +
    " · " + (item.kind === "library" ? "패널" : "워크벤치");
  function detail(item) {
    const input = item.ligand_label || item.detail || "";
    const description = item.kind === "workbench" ? input.replace(/ · #([a-f0-9]{12})$/, " · 화합물 #$1") : input;
    return [item.gene && item.gene !== item.acc && item.acc, modes[item.mode], item.quality_caption, description].filter(Boolean).join(" · ");
  }
  const linkTo = item => item.kind === "workbench" ? "/?run=" + encodeURIComponent(item.id)
    : "/library?run=" + encodeURIComponent(item.id) + "#progress";

  // Keep the selection across queue refreshes. If the row disappears or loses
  // its connection, the run's own status must still be readable.
  function syncDetails() {
    if (!details) return;
    const toggle = progressDialog.querySelector(".eval-queue:not([inert]) button.eval-link");
    closeDetails.hidden = !(current && toggle && expanded);
    details.hidden = Boolean(current && toggle && !expanded);
    if (!toggle) return;
    toggle.setAttribute("aria-expanded", String(!details.hidden));
    toggle.querySelector(".eval-open").textContent = details.hidden ? "상세 보기" : "상세 접기";
  }
  function toggleDetails() {
    expanded = !expanded;
    syncDetails();
    if (expanded) details.scrollIntoView({block:"start"});
  }
  closeDetails?.addEventListener("click", () => {
    const tray = progressDialog.querySelector(".eval-queue");
    tray.open = true;
    toggleDetails();
    tray.querySelector("button.eval-link")?.focus();
  });
  function receipt(item) {
    const fields = [];
    if (item.date) {
      const d = new Date(item.date);
      const date = d.toDateString() !== new Date().toDateString() ? d.toLocaleDateString("ko-KR") + " " : "";
      fields.push(date + d.toLocaleTimeString("en-GB",{hourCycle:"h23"}) + " 접수");
    }
    fields.push("작업 #" + item.id.slice(0,6));
    return fields.join(" · ");
  }

  function startupText(item) {
    const elapsed = item.startup_seconds || 0;
    const timing = elapsed < 20 ? "계산은 아직 시작되지 않았습니다." :
      item.startup_limit + "초 안에 준비되지 않으면 이 작업을 종료하고 오류를 표시합니다.";
    return item.step + " · " + elapsed + "초 경과. " + timing;
  }
  function queueState({items, paused, night_wait}) {
    const active = items.find(x => x.running);
    const waiting = items.length - Number(!!active);
    const info = paused ? (active ? "중단 준비 중" : "일시 중단") :
      night_wait ? (active ? "야간 종료 준비 중" : "야간 시작 대기") :
      active?.starting ? "준비 중 1건" : active ? "계산 중 1건" : items.length ? "시작 준비 중" : "대기 없음";
    return {active, waiting, status: items.length ? info + " · 대기 " + waiting + "건" : info};
  }
  function renderBar(data) {
    const {active, status} = queueState(data);
    const count = data.items.length;
    bar.hidden = !count && !data.paused;
    const state = bar.querySelector(".queue-state");
    if (state.textContent !== status) state.textContent = status;
    bar.querySelector(".queue-active").textContent = active ? label(active) +
      (active.retrying ? " · 재시도 중" : active.target ? " · " + panelPercent(active.processed,active.target) : "") : "";
    message.hidden = !!count;
    message.textContent = count ? "" : data.paused ?
      "대기 중인 작업이 없습니다. 새 작업을 바로 시작하려면 전체 재개를 누르세요." :
      "실행 중이거나 대기 중인 작업이 없습니다. 끝난 작업은 연구노트에서 확인하세요.";
  }
  function render(tray, data) {
    // Keep the compact bar live without rebuilding up to 100 hidden rows.
    if (tray === overviewTray && !overview.open) return;
    const {items, capacity, paused, usage, finish_at, preferences} = data;
    tray.hidden = !items.length && !paused && !tray.querySelector(".eval-notice");
    if (tray.hidden) {
      tray.querySelector("ol").replaceChildren();
      if (tray !== overviewTray) syncDetails();
      return;
    }
    const {waiting, status} = queueState(data);
    const position = items.findIndex(x => keyOf(x) === current);
    const summary = tray.querySelector("summary");
    const list = tray.querySelector("ol");
    const mode = {normal:"일반", continuous:"연속 실행", night:"야간 " + preferences.start + "–" + preferences.end}[preferences.mode];
    summary.textContent = "실행 순서";
    summary.append(element("span","eval-summary",status));
    if (data.completed) summary.append(element("span","eval-completed","앱을 연 뒤 " + data.completed + "건 완료"));
    let tools = tray.querySelector(".eval-tools");
    if (!tools) {
      const guide = element("div","eval-guide");
      guide.append(element("span","eval-help"),button("eval-locate","",()=>{
        const target = list.querySelector(".is-selected");
        if (!target) return;
        list.scrollTop += target.getBoundingClientRect().top - list.getBoundingClientRect().top;
        target.querySelector(".eval-link").focus({preventScroll:true});
      }));
      list.before(guide);
      tools = element("div","eval-tools");
      tools.append(element("span","eval-stats"),
        button("eval-toggle","",()=>command("control",{action:latest.paused ? "resume" : "pause"})),
        button("eval-selected","",()=>cancel(latest.items.filter(x=>selected.has(x.ticket)))),
        button("eval-clear","",()=>cancel(latest.items.filter(x=>!x.running))));
      list.after(tools);
    }
    const locate = tray.querySelector(".eval-locate");
    const panel = details && tray !== overviewTray;
    locate.hidden = position < 0 || (panel && items.length === 1);
    if (position >= 0) locate.textContent = "보고 있는 작업 " + (position+1) + "번째" +
      (position ? " · 앞에 " + position + "건" : "") + " ↓";
    tray.querySelector(".eval-help").textContent = paused ? "전체 재개를 누르면 위에서부터 이어서 실행합니다." :
      data.night_wait ? "야간 시간에 위에서부터 한 건씩 실행합니다." :
      panel ? "작업을 누르면 상세 진행 상황을 볼 수 있어요." : "위에서부터 한 건씩 자동으로 실행합니다.";
    tray.querySelector(".eval-guide").hidden = panel && items.length === 1 && !paused && !data.night_wait;
    tools.querySelector(".eval-toggle").textContent = paused ? "전체 재개" : "전체 일시 중단";
    const select = tools.querySelector(".eval-selected"), clear = tools.querySelector(".eval-clear");
    select.hidden = selected.size === 0;
    select.textContent = "선택 취소 (" + selected.size + "건)";
    clear.hidden = waiting < 2;
    clear.textContent = "대기 전체 취소 (" + waiting + "건)";
    tools.querySelector(".eval-stats").textContent = (paused || (finish_at ?
      "전체 완료 예상 " + new Date(finish_at*1000).toLocaleString("ko-KR",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}) :
      "전체 예상 시간 확인 중")) + "  ·  CPU " + (usage.cpu ?? "–") + "% (설정 " + preferences.cpu_percent +
      "%)  ·  메모리 " + usage.memory_mb + " MB";
    const existing = new Map([...list.children].map(row => [row.dataset.job, row]));
    let rank = 0;
    for (const [i, item] of items.entries()) {
      const key = item.ticket;
      const isCurrent = keyOf(item) === current;
      const inline = Boolean(panel && isCurrent && !item.unavailable);
      let row = existing.get(key);
      if (row && (row.classList.contains("is-unavailable") !== !!item.unavailable ||
                  row.firstChild.matches("button") !== inline)) {
        row.remove();
        row = null;
      }
      if (!row) {
        row = element("li", "eval-item");
        row.classList.toggle("is-unavailable", !!item.unavailable);
        row.dataset.job = key;
        const link = inline ? button("eval-link", "", toggleDetails) : element("a", "eval-link");
        link.draggable = false;
        if (inline) link.setAttribute("aria-controls", details.id);
        else if (!item.unavailable) link.href = linkTo(item);
        const copy = element("span","eval-copy");
        copy.append(element("strong","eval-title"),element("span","eval-viewing","보고 있는 작업"),
          element("span","eval-info",detail(item)),element("span","eval-time",receipt(item)));
        link.append(element("span","eval-number"), element("span","eval-rank"), copy, element("span","eval-meta"));
        row.append(link);
      }
      existing.delete(key);
      const link = row.firstChild;
      const [number, badge, copy, meta] = link.children;
      link.title = "작업 " + item.id + (item.pocket ? " · 포켓 " + item.pocket : "");
      row.classList.toggle("is-running",item.running);
      row.classList.toggle("is-selected",isCurrent);
      link.setAttribute("aria-current",String(isCurrent));
      copy.querySelector(".eval-viewing").hidden = !isCurrent;
      if (!item.running) {
        if (!row.querySelector(".eval-move")) controls(item, row);
        row.dataset.index = rank++;
        const group = row.querySelector(".eval-move");
        group.hidden = waiting === 1 && !selected.has(key);
        const [box, up, down] = group.children;
        box.checked = selected.has(key);
        up.disabled = rank === 1;
        down.disabled = rank === waiting;
      } else {
        row.querySelector(".eval-move")?.remove();
        row.draggable = false;
        row.ondragstart = row.ondragover = row.ondrop = null;
      }
      number.textContent = i+1;
      const next = !item.running && rank === 1 && !paused && !data.night_wait;
      row.classList.toggle("is-next",next);
      badge.textContent = item.stopping ? "중단 요청" : item.starting ? "준비 중" : item.running ? "계산 중" : next ? "다음" : "대기";
      copy.querySelector(".eval-title").textContent = label(item);
      if (item.running && item.target) {
        const bar = row.querySelector("progress") || element("progress","eval-progress");
        bar.setAttribute("aria-label", item.acc + " 패널 처리율");
        bar.max = item.target;
        if (item.retrying) bar.removeAttribute("value");
        else bar.value = item.processed;
        if (!bar.parentNode) row.append(bar);
      }
      let cancelButton = row.querySelector(".eval-cancel");
      if (item.running || item.stopping) {
        cancelButton?.remove();
      } else if (!cancelButton) {
        cancelButton = button("eval-cancel","취소",() => cancel([item]));
        cancelButton.dataset.ticket = key;
        cancelButton.setAttribute("aria-label", label(item) + " #" + item.id.slice(0,6) + " 대기 취소");
        row.append(cancelButton);
      }
      const parts = [];
      if (item.target) {
        parts.push(item.retrying ? (item.running ? "실패 항목 재시도 중" : "실패 항목 재시도 예정") :
          item.running ? panelPercent(item.processed, item.target) + " · " + item.processed + "/" + item.target + "종" : item.target + "종");
      }
      if (item.unavailable) parts.push("작업 정보 확인 필요");
      else if (item.starting) parts.push("준비 " + item.startup_seconds + "초 경과");
      else parts.push(item.seconds == null ? "예상 시간 확인 중" : durationText(item.seconds) + (item.running ? " 남음" : " 소요"));
      meta.replaceChildren(element("strong","",parts.join(" · ")));
      if (!item.unavailable) {
        if (item.running && !item.starting && item.execution?.workers > 1 && item.active_compounds?.length)
          meta.append(element("span","eval-step", (item.stopping ? "마무리 중 " : "동시 계산 ") +
            (item.active_compounds?.length || 0) + "종 · 화합물당 CPU " + item.execution.threads + "개"));
        else if (item.running && (!panel || item.starting))
          meta.append(element("span","eval-step",item.step + (item.starting ? "" : " · CPU " + item.cpu + "개")));
        if (inline) meta.append(element("span","eval-open"));
        else if (!isCurrent || (details && tray === overviewTray)) meta.append(element("span","eval-open","진행 상황 보기 ›"));
      }
      if (list.children[i] !== row) list.insertBefore(row,list.children[i] || null);
    }
    for (const row of existing.values()) row.remove();
    if (panel) syncDetails();
    syncButtons();
    tray.querySelector("p").textContent = mode + " · " + items.length + " / " + capacity + "건 · " +
      (items.length >= capacity ? "대기열이 가득 찼습니다. 한 건이 끝나면 추가할 수 있어요." :
       preferences.mode === "normal" ? "마지막 탭을 닫으면 30초 후 중단을 요청합니다. 이미 시작한 화합물의 계산은 마칩니다." :
       "탭을 닫아도 계산합니다. 검은 서버 창은 열어 두세요.") +
      (preferences.auto_exit ? " 모두 마치면 앱이 종료됩니다." : "");
  }
  async function refresh() {
    clearTimeout(timer);
    const stamp = ++revision;
    let delay = 8000, missingQueue = false;
    try {
      if (!document.hidden) {
        const res = await fetch("/api/queue", {cache:"no-store",signal:AbortSignal.timeout(5000)});
        missingQueue = res.status === 404;
        if (!res.ok) throw Error();
        const data = await res.json();
        if (stamp !== revision) return;
        const previous = latest;
        latest = data;
        if (!previous || previous.revision !== data.revision ||
            previous.items.some(i => i.starting) !== data.items.some(i => i.starting))
          document.dispatchEvent(new CustomEvent("queuestatuschange", {detail:data.items}));
        const {items} = data;
        for (const key of selected) if (!items.some(x=>x.ticket===key && !x.running)) selected.delete(key);
        renderBar(data);
        for (const tray of trays) {
          tray.inert = false;
          render(tray, data);
        }
        if (items.length) delay = 2500;
      }
    } catch {
      if (stamp !== revision) return;
      bar.hidden = false;
      const restart = "현재 서버에서 대기열을 열 수 없어요. 계산이 끝나면 서버 창을 닫고 새 버전으로 다시 실행하세요.";
      bar.querySelector(".queue-state").textContent = missingQueue ? restart : "연결 확인 중";
      bar.querySelector(".queue-active").textContent = "";
      message.hidden = false;
      message.textContent = missingQueue ? restart : "대기열을 새로 불러오지 못했습니다. 서버 창이 열려 있는지 확인하세요. 잠시 후 다시 시도합니다." +
        (latest?.items.length ? " 아래는 마지막으로 확인한 순서입니다." : "");
      for (const tray of trays) {
        tray.inert = true;
        tray.querySelector("summary").textContent = "대기열 연결 확인 중 · 마지막 조회 결과";
      }
      syncDetails();
    } finally {
      if (stamp === revision) timer = setTimeout(refresh,delay);
    }
  }
  document.addEventListener("settingschange",refresh);
  document.addEventListener("visibilitychange",refresh);
  window.addEventListener("pageshow", e => { if (e.persisted) refresh(); });
  refresh();
  return {refresh, cancel, panelPercent, durationText, startupText, showDetails() {
    overview.close();
    expanded = true;
    syncDetails();
  }, watch(id) {
    const key = id ? (document.body.classList.contains("library-page") ? "library/" : "workbench/") + id : null;
    if (current === key) return;
    current = key;
    expanded = false;
    if (details) details.hidden = !!key;
    if (closeDetails) closeDetails.hidden = true;
    if (key && progressDialog) {
      const tray = progressDialog.querySelector(".eval-queue");
      tray.open = true;
      tray.querySelector("ol").scrollTop = 0;
    }
    refresh();
  }};
})();
