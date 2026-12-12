"use strict";
// All views use the same archived HETATM rows, with no distance-inferred bonds.
const ReceptorContext = (() => {
  const palette = {
    pose:"#ff69a6", reference:"#66dff3", ligand:"#be9aff", water:"#5f9bff",
    metal:"#f4dd55", cofactor:"#a0e667", linked:"#fa8a55", other:"#a3b8c6"
  };
  const node = (tag, text, className) => {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (className) el.className = className;
    return el;
  };
  function groupsOf(ctx) {
    const groups = new Map();
    for (const c of ctx?.components || []) {
      if (!groups.has(c.category)) groups.set(c.category, []);
      groups.get(c.category).push(c);
    }
    return groups;
  }
  function preview(ctx) {
    if (ctx?.status !== "preview") return "원본 성분 미평가";
    return Array.from(groupsOf(ctx).values(), g => g[0].label + " " + g.length + "개").join(" · ")
      || "확인된 성분 없음";
  }
  function mount(root, ctx, pdb, update) {
    root.replaceChildren();
    root.className = "rc-review";
    const evaluated = ctx?.status === "evaluated";
    const header = node("div", "", "rc-summary");
    header.append(node("strong", "원본 구조 검토"), node("span", evaluated ? ctx.summary : "미평가"));
    root.append(header);
    if (!evaluated) {
      root.append(node("p", "이 포즈와 대조할 원본 성분 정보가 부족합니다."));
      return;
    }
    const records = pdb.split(/\r?\n/).filter(row => row.startsWith("HETATM"));
    const groups = groupsOf(ctx);
    const buttons = new Map();
    const bar = node("div", "", "rc-layers");
    const status = node("p");
    status.setAttribute("role","status");
    const rows = node("div", "", "rc-components");
    const details = node("details");
    const title = node("summary","성분별 거리 보기 · " + ctx.components.length + "개");
    details.append(title, node("p","도킹 화합물까지 가장 가까운 중원자 간 거리입니다. 성분을 누르면 해당 위치가 확대됩니다."), rows);
    const layer = (key, text, items) => {
      const b = node("button",text);
      b.type = "button";
      b.dataset.layer = key;
      b.style.setProperty("--layer",palette[key]);
      b.setAttribute("aria-pressed",String(key === "pose"));
      bar.append(b);
      const lines = items.flatMap(c => c.atoms.map(i => records[i]));
      async function apply(on, component) {
        if (b.disabled || !root.contains(b)) return;
        b.disabled = true;
        try {
          if (lines.some(row => !row)) throw Error("coordinates");
          const focus = component?.atoms.map(i => records[i]);
          await update(key, on, lines, palette[key], focus);
          b.setAttribute("aria-pressed", String(on));
          status.textContent = "";
        } catch {
          status.textContent = "성분 좌표를 표시하지 못했습니다. 구조와 포켓을 다시 선택하세요.";
        } finally { b.disabled = false; }
      }
      buttons.set(key, apply);
      b.onclick = () => apply(b.getAttribute("aria-pressed") !== "true");
    };
    layer("pose", "도킹 화합물", []);
    for (const [key, items] of groups) layer(key, items[0].label+" "+items.length, items);
    root.append(bar, status);
    if (ctx.reference === "ambiguous") root.append(node("p","기준 리간드를 한 분자로 특정할 수 없습니다."));
    if (groups.has("metal") || groups.has("cofactor") || groups.has("linked"))
      root.append(node("p","금속·보조인자 또는 공유결합 성분이 결합에 관여하는지 원본 구조를 확인하세요."));
    if (ctx.components.some(c => c.overlap && c.category === "reference"))
      root.append(node("p","기준 리간드가 있던 자리에 새 화합물이 놓였습니다. 실제 결합 여부는 실험으로 확인하세요."));
    if (ctx.components.some(c => c.overlap && c.category === "water"))
      root.append(node("p","원래 물이 있던 자리에 화합물의 일부가 놓였습니다."));
    for (const c of ctx.components) {
      const b = node("button", [c.name,c.chain,c.resi+c.icode].join(" "));
      b.type = "button";
      b.title = c.label + " · " + (c.pocket_A == null ? "포켓에서 5 Å 초과" : "포켓까지 "+c.pocket_A.toFixed(2)+" Å");
      b.append(node("span", (c.overlap ? "겹침 · " : "")+c.distance_A.toFixed(3)+" Å"));
      b.onclick = () => buttons.get(c.category)(true, c);
      rows.append(b);
    }
    if (ctx.components.length) root.append(details);
    root.append(node("p", "포켓 주변 5 Å와 도킹 화합물에 겹치는 성분을 표시합니다. 1.8 Å 이내의 겹침은 점수와 순위에 영향을 주지 않습니다."));
  }
  return {mount, preview};
})();
