"use strict";
// The server owns ordering across tabs and across both evaluation types.
const evaluationQueue = (() => {
  const trays = [...document.querySelectorAll(".eval-queue")];
  let current = null, timer, revision = 0;
  const element = (tag, cls, text = "") => Object.assign(document.createElement(tag), {className:cls, textContent:text});
  const pending = new Set();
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
    const results = await Promise.allSettled(targets.map(async x => {
      const path = x.kind === "library" ? "/api/library/runs/" + x.id + "/pause" : "/api/jobs/" + x.id + "/cancel";
      const response = await fetch(path + "?ticket=" + encodeURIComponent(x.ticket),
        {method:"POST",signal:AbortSignal.timeout(10000)});
      if (response.status === 409) return "changed";
      if (!response.ok) throw Error();
      return "cancelled";
    }));
    targets.forEach(x => pending.delete(x.ticket));
    const done = results.filter(r => r.value === "cancelled").length;
    for (const [i, target] of targets.entries()) {
      target.cancelled = results[i].value === "cancelled";
    }
    const changed = results.filter(r => r.value === "changed").length;
    const failed = targets.length - done - changed;
    const messages = [];
    if (done) messages.push("대기 " + done + "건을 취소했습니다.");
    if (changed) messages.push(changed + "건은 상태가 바뀌어 건너뛰었습니다.");
    if (failed) messages.push(failed + "건의 취소 여부를 확인하지 못했습니다. 목록을 다시 확인하세요.");
    notice(messages.join(" "));
    syncButtons();
    refresh();
    document.dispatchEvent(new CustomEvent("queuechange", {detail:targets}));
  }
  function render(tray, items, capacity) {
    tray.hidden = !items.length;
    if (tray.hidden) return;
    const active = items.find(x => x.running);
    const waiting = items.length - Number(!!active);
    const position = items.findIndex(x => x.id === current);
    const summary = tray.querySelector("summary");
    const info = position > 0 ? "내 앞에 " + position + "건" : active ? "계산 중 1건" : "시작 준비 중";
    summary.textContent = "실행 대기열   ·   " + info + "   ·   대기 " + waiting + "건";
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
        link.href = (item.kind === "library" ? "/library?run=" : "/?run=") + item.id;
        link.append(element("span","eval-rank"), element("span","eval-title"), element("span","eval-info"), element("span","eval-meta"));
        row.append(link);
      }
      existing.delete(key);
      const link = row.firstChild;
      const [badge, title, info, meta] = link.children;
      const selected = item.id === current;
      row.classList.toggle("is-running",item.running);
      row.classList.toggle("is-selected",selected);
      if (!item.running) ++rank;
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
      if (item.eta?.finish_at) parts.push("약 " + Math.max(1, Math.ceil((item.eta.finish_at - Date.now()/1000)/60)) + "분 남음");
      if (item.running && !item.target) parts.push(item.step);
      meta.textContent = [...parts, selected ? "보고 있는 작업" : "보기 ›"].join(" · ");
      if (list.children[i] !== row) list.insertBefore(row,list.children[i] || null);
    }
    for (const row of existing.values()) row.remove();
    let clear = tray.querySelector(".eval-clear");
    if (!clear) {
      clear = element("button","eval-clear","대기 전체 취소");
      clear.type = "button";
      list.after(clear);
    }
    const waitingItems = items.filter(x => !x.running && !x.stopping);
    clear.hidden = waitingItems.length < 2;
    clear.textContent = "대기 전체 취소 (" + waitingItems.length + "건)";
    clear.onclick = () => cancel(waitingItems);
    syncButtons();
    tray.querySelector("p").textContent = items.length + " / " + capacity + "건 · " +
      (items.length >= capacity ? "대기열이 가득 찼습니다. 한 건이 끝나면 추가할 수 있어요." :
       "접수 순서대로 한 건씩 실행합니다. 계산이 끝날 때까지 서버 창을 열어 두세요.");
  }
  async function refresh() {
    clearTimeout(timer);
    const stamp = ++revision;
    let delay = 8000;
    try {
      if (!document.hidden) {
        const res = await fetch("/api/queue", {cache:"no-store",signal:AbortSignal.timeout(5000)});
        if (!res.ok) throw Error();
        const {items, capacity} = await res.json();
        if (stamp !== revision) return;
        for (const tray of trays) render(tray, items, capacity);
        if (items.length) delay = 2500;
      }
    } catch {
      if (stamp === revision) for (const tray of trays)
        tray.querySelector("summary").textContent = "대기열 연결 확인 중 · 마지막 조회 결과";
    } finally {
      if (stamp === revision) timer = setTimeout(refresh,delay);
    }
  }
  document.addEventListener("visibilitychange",refresh);
  refresh();
  return {refresh, cancel, watch(id) {
    if (current === id) return;
    current = id;
    refresh();
  }};
})();
