"use strict";
// The server owns ordering across tabs and across both evaluation types.
const evaluationQueue = (() => {
  const trays = [...document.querySelectorAll(".eval-queue")];
  let current = null, timer, revision = 0;
  const element = (tag, cls, text = "") => Object.assign(document.createElement(tag), {className:cls, textContent:text});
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
      const key = item.kind + item.id;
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
      info.textContent = item.detail + " · #" + item.id.slice(0,6);
      if (item.running && item.target) {
        const bar = row.querySelector("progress") || element("progress","eval-progress");
        bar.setAttribute("aria-label", item.acc + " 패널 처리율");
        bar.max = item.target;
        bar.value = item.processed;
        if (!bar.parentNode) row.append(bar);
      }
      const parts = [];
      if (item.target) parts.push(item.running ? Math.floor(100 * item.processed / item.target) + "% · " + item.processed + "/" + item.target + "종" : item.target + "종");
      if (item.eta?.finish_at) parts.push("약 " + Math.max(1, Math.ceil((item.eta.finish_at - Date.now()/1000)/60)) + "분 남음");
      if (item.running && !item.target) parts.push(item.step);
      meta.textContent = [...parts, selected ? "보고 있는 작업" : "보기 ›"].join(" · ");
      if (list.children[i] !== row) list.insertBefore(row,list.children[i] || null);
    }
    for (const row of existing.values()) row.remove();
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
  return {refresh, watch(id) {
    if (current === id) return;
    current = id;
    refresh();
  }};
})();
