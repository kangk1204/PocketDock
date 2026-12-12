"use strict";
(() => {
  const {view, facts, energies} = JSON.parse(document.getElementById("data").textContent);
  document.getElementById("title").textContent =
    view.accession + " · " + view.sid.toUpperCase() + " · " + energies[0].toFixed(2) + " kcal/mol";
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
  drawLibraryPose({...view, protein:view.structure}, view.accession, () => true).then(() => {
    message.hidden = true;
    setPoseVisible(true);
  }).catch(() => {
    message.textContent = "3D 화면을 열 수 없습니다. WebGL 설정을 확인하세요.";
  });
})();
