"use strict";
(() => {
  const {view, compound, facts, energies, candidates=[], interactions} = JSON.parse(document.getElementById("data").textContent);
  document.getElementById("title").textContent =
    view.accession + " · 대표 " + view.sid.toUpperCase() + " · " + energies[0].toFixed(2) + " kcal/mol";
  document.getElementById("compound").textContent = compound || "화합물 미기록";
  function append(parent, tag, text) {
    const node = document.createElement(tag);
    node.textContent = text ?? "미기록";
    document.getElementById(parent).append(node);
  }
  for (const [term, value] of facts) {
    append("facts", "dt", term);
    append("facts", "dd", value);
  }
  for (const energy of energies) append("scores", "li", energy);
  const message = document.getElementById("notice");
  const list = document.getElementById("choices");
  let revision = 0;
  async function select(item) {
    const serial = ++revision;
    const active = () => serial === revision;
    setPoseVisible(false);
    const picked = item.winner ? view : item;
    message.hidden = false;
    message.textContent = item.error || "3D 포즈를 준비하고 있습니다…";
    for (const button of list.children)
      button.setAttribute("aria-pressed", String(button.dataset.pocket === String(item.pocket_id)));
    document.getElementById("picked").textContent = [item.winner ? "대표" : "선택", item.sid.toUpperCase(),
      "포켓 #" + item.pocket_id, item.energy.toFixed(2) + " kcal/mol"].join(" · ");
    const contacts = item.winner ? interactions : item.interactions;
    document.getElementById("contacts").textContent = contacts ?
      "접촉 잔기 " + contacts.residues.length + "개 · 입체 충돌 경고 " + contacts.clash_pairs + "쌍" :
      "접촉 정보 미기록";
    if (item.error) return;
    try {
      await drawLibraryPose({...picked, protein:picked.structure}, view.accession, active);
      if (!active()) return;
      message.hidden = true;
      setPoseVisible(true);
    } catch {
      if (active()) message.textContent = "3D 화면을 열 수 없습니다. WebGL 설정을 확인하세요.";
    }
  }
  if (candidates.length) {
    document.getElementById("alternatives").hidden = false;
    document.getElementById("runInfo").open = false;
    for (const item of candidates) {
      const button = document.createElement("button");
      button.dataset.pocket = item.pocket_id;
      button.textContent = (item.winner ? "대표 · " : "") + item.sid.toUpperCase() + " · #" + item.pocket_id;
      const score = document.createElement("b");
      score.textContent = item.energy.toFixed(2) + " kcal/mol";
      button.append(score);
      button.onclick = () => select(item);
      list.append(button);
    }
  }
  select(candidates.find(r => r.winner) || {...view,winner:true,energy:energies[0]});
})();
