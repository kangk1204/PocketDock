"use strict";
// Same keyboard and pointer controls in the app and in self-contained reports.
for (const pane of document.querySelectorAll("[data-result-split]")) {
  const divider = document.createElement("div");
  pane.firstElementChild.after(divider);
  divider.className = "pose-divider";
  divider.tabIndex = 0;
  divider.setAttribute("role", "separator");
  divider.setAttribute("aria-label", "결과 표 너비");
  divider.setAttribute("aria-orientation", "vertical");
  divider.title = "드래그하거나 방향키로 너비 조정 · 두 번 눌러 초기화";
  let value = 45, pointer = null, frame;
  function adjust(v) {
    value = Math.min(60, Math.max(35, Math.round(v)));
    pane.style.setProperty("--list-size", value + "fr");
    pane.style.setProperty("--viewer-size", (100 - value) + "fr");
    divider.setAttribute("aria-valuenow", value);
    divider.setAttribute("aria-valuetext", value + "%");
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
  }
  divider.setAttribute("aria-valuemin", "35");
  divider.setAttribute("aria-valuemax", "60");
  adjust(value);
  divider.onpointerdown = e => {
    if (e.button || pointer !== null) return;
    pointer = e.pointerId;
    divider.setPointerCapture(pointer);
  };
  divider.onpointermove = e => {
    if (pointer !== e.pointerId) return;
    const bounds = pane.getBoundingClientRect();
    if (bounds.width > 0) adjust(100 * (e.clientX - bounds.left) / bounds.width);
  };
  divider.onlostpointercapture = () => { pointer = null; };
  divider.ondblclick = () => adjust(45);
  divider.onkeydown = event => {
    const next = {ArrowLeft:value-2, ArrowRight:value+2, Home:35, End:60, Enter:45}[event.key];
    if (Number.isFinite(next)) { event.preventDefault(); adjust(next); }
  };
}
