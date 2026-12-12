"use strict";
let reviewRequest;
function showPocketReview(acc, pocket) {
  const panel = document.getElementById("pocketReview");
  reviewRequest?.abort();
  panel.hidden = !acc || !pocket;
  panel.replaceChildren();
  if (panel.hidden) return;
  const controller = new AbortController();
  reviewRequest = controller;
  const title = document.createElement("summary");
  title.textContent = "구조와 포켓 확인 중…";
  panel.append(title);
  fetch("/api/review/" + encodeURIComponent(acc) + "/" + pocket, {signal:controller.signal})
    .then(response => {
      if (!response.ok) throw Error();
      return response.json();
    }).then(r => {
      if (controller.signal.aborted) return;
      if (r.accession !== acc || r.pocket !== Number(pocket)) throw Error();
      const lines = [];
      if (r.incomplete.length) lines.push("원자 구성 확인 · " + r.incomplete.join(", "));
      if (r.low.length) lines.push("점유율 50% 미만 · " + r.low.join(", "));
      lines.push(...r.gaps);
      const list = document.createElement("dl");
      function metric(label, value) {
        const dt = document.createElement("dt"), dd = document.createElement("dd");
        dt.textContent = label;
        dd.textContent = value;
        list.append(dt, dd);
      }
      metric("구조", r.kind === "AF2" ? "AlphaFold 예측" : r.experimental_method || "실험법 미기록");
      if (r.resolution != null) metric("해상도", r.resolution + " Å");
      if (r.rfree != null) metric("R-free", r.rfree.toFixed(3));
      metric("표적 잔기", r.target_count + " / " + r.count + "개");
      if (r.min_occupancy != null) metric("최저 점유율", Number((r.min_occupancy * 100).toFixed(1)) + "%");
      if (r.ca_mean != null) metric(r.kind === "AF2" ? "평균 pLDDT" : "평균 B 인자",
        r.ca_mean + (r.kind === "AF2" ? "" : " Å²") + " · Cα " + r.ca_count + "개");
      const ctx = r.receptor_context;
      if (ctx?.reference === "ambiguous") lines.push("기준 리간드 확인 필요");
      if (ctx?.status === "preview") {
        metric("수용체 준비", "기존 리간드와 물, 금속, 보조인자를 제외하고 계산합니다.");
        const refs = ctx.components.filter(c => c.category === "reference");
        if (refs.length) metric("기준 리간드", refs.map(c => c.name+" "+c.chain+" "+c.resi+c.icode).join(", "));
      }
      title.textContent = "원본 구조 확인 · " + r.sid.toUpperCase() + " #" + pocket +
        (lines.length ? " · 확인할 항목 " + lines.length + "개" : "");
      const preview = document.createElement("small");
      preview.textContent = "5 Å 이내 · " + ReceptorContext.preview(ctx);
      title.append(preview);
      panel.append(list);
      for (const line of lines) {
        const warning = document.createElement("p");
        warning.textContent = line;
        panel.append(warning);
      }
      const note = document.createElement("small");
      note.textContent = "표적 잔기는 포켓에서 선택한 단백질에 속하는 잔기입니다. " +
        (r.kind === "AF2" ? "pLDDT가 높을수록 예측 위치의 신뢰도가 높습니다." :
        "점유율은 포켓 중원자 중 가장 낮은 값입니다. B 인자는 포켓의 Cα 위치가 얼마나 퍼져 있는지 나타냅니다.");
      panel.append(note);
    }).catch(() => {
      if (!controller.signal.aborted) title.textContent = "구조 정보를 불러오지 못했습니다.";
    });
}
