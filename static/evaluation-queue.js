"use strict";
// The server owns ordering across tabs and across both evaluation types.
const evaluationQueue = (() => {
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
  function duration(seconds) {
    const minutes = Math.max(1, Math.ceil(seconds / 60));
    return "약 " + (minutes >= 60 ? Math.floor(minutes / 60) + "시간 " : "") +
      (minutes % 60 ? (minutes % 60) + "분" : "");
  }
  async function change(path, body, method = "POST") {
    const res = await fetch("/api/queue/" + path, {
      method, headers:{"Content-Type":"application/json"},body:JSON.stringify(body)
    });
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
    input.setAttribute("aria-label", item.acc + " #" + item.id.slice(0,6) + " 선택");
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
      ? (one.gene || one.acc).split(" ")[0] + " · " + (one.kind === "library" ? "패널" : "워크벤치") +
        " · #" + one.id.slice(0,6) + " 대기를 취소할까요?"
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
  function render(tray, data) {
    const {items, capacity, paused, usage, finish_at, preferences} = data;
    tray.hidden = !items.length && !paused && !tray.querySelector(".eval-notice");
    if (tray.hidden) return;
    const active = items.find(x => x.running);
    const waiting = items.length - Number(!!active);
    const position = items.findIndex(x => x.id === current);
    const summary = tray.querySelector("summary");
    const info = !items.length && !paused ? "대기 없음" : paused ? (active ? "중단 준비 중" : "일시 중단") : data.night_wait ? (active ? "야간 종료 준비 중" : "야간 시작 대기") : active ? "계산 중 1건" : "시작 준비 중";
    const mode = {normal:"일반", continuous:"연속 실행", night:"야간 " + preferences.start + "–" + preferences.end}[preferences.mode];
    summary.textContent = "실행 관리  ·  " + mode + "  ·  " + info + "  ·  대기 " + waiting + "건  ·  이번 세션 완료 " + data.completed + "건" +
      (position > 0 ? "  ·  내 앞에 " + position + "건" : "");
    let tools = tray.querySelector(".eval-tools");
    if (!tools) {
      tools = element("div","eval-tools");
      tools.append(element("span","eval-stats"),
        button("eval-toggle","",()=>command("control",{action:latest.paused ? "resume" : "pause"})),
        button("eval-selected","",()=>cancel(latest.items.filter(x=>selected.has(x.ticket)))),
        button("eval-clear","",()=>cancel(latest.items.filter(x=>!x.running))));
      summary.after(tools);
    }
    tools.querySelector(".eval-toggle").textContent = paused ? "전체 재개" : "전체 일시 중단";
    const select = tools.querySelector(".eval-selected"), clear = tools.querySelector(".eval-clear");
    select.hidden = selected.size === 0;
    select.textContent = "선택 취소 (" + selected.size + "건)";
    clear.hidden = waiting < 2;
    clear.textContent = "대기 전체 취소 (" + waiting + "건)";
    tools.querySelector(".eval-stats").textContent = (paused ? paused : finish_at ?
      "전체 완료 예상 " + new Date(finish_at*1000).toLocaleString("ko-KR",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}) :
      "전체 예상 시간 확인 중") + "  ·  CPU " + (usage.cpu ?? "–") + "% (설정 " + preferences.cpu_percent +
      "%)  ·  메모리 " + usage.memory_mb + " MB";
    const list = tray.querySelector("ol");
    const existing = new Map([...list.children].map(row => [row.dataset.job, row]));
    let rank = 0;
    for (const [i, item] of items.entries()) {
      const key = item.ticket;
      let row = existing.get(key);
      if (!row) {
        row = element("li", "eval-item");
        row.dataset.job = key;
        const link = element("a", "eval-link");
        link.draggable = false;
        link.href = (item.kind === "library" ? "/library?run=" : "/?run=") + item.id;
        link.append(element("span","eval-rank"), element("span","eval-title"), element("span","eval-info"), element("span","eval-meta"));
        row.append(link);
      }
      existing.delete(key);
      const link = row.firstChild;
      const [badge, title, info, meta] = link.children;
      const isCurrent = item.id === current;
      row.classList.toggle("is-running",item.running);
      row.classList.toggle("is-selected",isCurrent);
      if (!item.running) {
        if (!row.querySelector(".eval-move")) controls(item, row);
        row.dataset.index = rank++;
        const [box, up, down] = row.querySelector(".eval-move").children;
        box.checked = selected.has(key);
        up.disabled = rank === 1;
        down.disabled = rank === waiting;
      } else {
        row.querySelector(".eval-move")?.remove();
        row.draggable = false;
        row.ondragstart = row.ondragover = row.ondrop = null;
      }
      badge.textContent = item.stopping ? "중단 요청" : item.running ? "계산 중" : "대기 " + rank;
      title.textContent = item.gene.split(" ")[0] + " · " + (item.kind === "library" ? "패널" : "워크벤치");
      info.textContent = "#" + item.id.slice(0,6) + " · " + item.detail;
      info.title = info.textContent;
      if (item.running && item.target) {
        const bar = row.querySelector("progress") || element("progress","eval-progress");
        bar.setAttribute("aria-label", item.acc + " 패널 처리율");
        bar.max = item.target;
        bar.value = item.processed;
        if (!bar.parentNode) row.append(bar);
      }
      let button = row.querySelector(".eval-cancel");
      if (item.running || item.stopping) {
        button?.remove();
      } else if (!button) {
        button = element("button","eval-cancel","취소");
        button.type = "button";
        button.dataset.ticket = key;
        button.setAttribute("aria-label", title.textContent + " #" + item.id.slice(0,6) + " 대기 취소");
        button.onclick = () => cancel([item]);
        row.append(button);
      }
      const parts = [];
      if (item.target) parts.push(item.running ? Math.floor(100 * item.processed / item.target) + "% · " + item.processed + "/" + item.target + "종" : item.target + "종");
      parts.push(item.seconds == null ? "예상 시간 확인 중" : duration(item.seconds) + (item.running ? " 남음" : ""));
      if (item.running) parts.push(item.step + " · CPU " + item.cpu + "개");
      meta.textContent = [...parts, isCurrent ? "보고 있는 작업" : "보기 ›"].join(" · ");
      if (list.children[i] !== row) list.insertBefore(row,list.children[i] || null);
    }
    for (const row of existing.values()) row.remove();
    syncButtons();
    tray.querySelector("p").textContent = items.length + " / " + capacity + "건 · " +
      (items.length >= capacity ? "대기열이 가득 찼습니다. 한 건이 끝나면 추가할 수 있어요." :
       preferences.mode === "normal" ? "마지막 탭을 닫으면 30초 후 중단을 요청합니다. 현재 화합물이나 워크벤치 작업은 마칩니다." :
       "탭을 닫아도 계산합니다. 검은 서버 창은 열어 두세요.") +
      (preferences.auto_exit ? " 모두 마치면 앱이 종료됩니다." : "");
  }
  async function refresh() {
    clearTimeout(timer);
    const stamp = ++revision;
    let delay = 8000;
    try {
      if (!document.hidden) {
        const res = await fetch("/api/queue", {cache:"no-store",signal:AbortSignal.timeout(5000)});
        if (!res.ok) throw Error();
        const data = await res.json();
        if (stamp !== revision) return;
        const wasActive = latest?.items.some(x=>x.running);
        latest = data;
        if (wasActive && !data.items.some(x=>x.running)) document.dispatchEvent(new Event("queueidle"));
        const {items} = data;
        for (const key of selected) if (!items.some(x=>x.ticket===key && !x.running)) selected.delete(key);
        for (const tray of trays) render(tray, data);
        if (items.length) delay = 2500;
      }
    } catch {
      if (stamp === revision) for (const tray of trays)
        tray.querySelector("summary").textContent = "대기열 연결 확인 중 · 마지막 조회 결과";
    } finally {
      if (stamp === revision) timer = setTimeout(refresh,delay);
    }
  }
  document.addEventListener("settingschange",refresh);
  document.addEventListener("visibilitychange",refresh);
  refresh();
  return {refresh, cancel, watch(id) {
    if (current === id) return;
    current = id;
    refresh();
  }};
})();
