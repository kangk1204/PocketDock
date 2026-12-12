"use strict";
function createStructureViewer(id, options = {}) {
  const surface = document.getElementById(id);
  const scene = $3Dmol.createViewer(surface, {
    backgroundColor: "#102d31",
    upperZoomLimit: 10000,
    ...options,
  });
  let pendingZoom = 0,
    frame = 0,
    lastFrame = 0;
  let drag = null;
  function stopZoom() {
    cancelAnimationFrame(frame);
    pendingZoom = frame = lastFrame = 0;
  }
  function zoomFrame(now) {
    if (!surface.clientHeight || document.hidden) return stopZoom();
    const dt = lastFrame ? Math.min(now - lastFrame, 64) : 16;
    const step =
      Math.abs(pendingZoom) < 0.001
        ? pendingZoom
        : pendingZoom * (1 - Math.exp(-dt / 48));
    scene.zoom(Math.exp(step));
    pendingZoom -= step;
    lastFrame = now;
    frame = pendingZoom ? requestAnimationFrame(zoomFrame) : 0;
  }
  // Intercept wheel before 3Dmol's native wheel handler reaches the canvas.
  surface.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (!e.deltaY || drag) return;
      const unit =
        e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? surface.clientHeight : 1;
      const delta = Math.max(-0.35, Math.min(0.35, -e.deltaY * unit * 0.002));
      if (pendingZoom * delta < 0) pendingZoom = 0;
      pendingZoom = Math.max(-1, Math.min(1, pendingZoom + delta));
      if (!frame) {
        lastFrame = 0;
        frame = requestAnimationFrame(zoomFrame);
      }
    },
    { capture: true, passive: false },
  );
  function endPan() {
    if (!drag) return;
    const { id } = drag;
    drag = null;
    surface.classList.remove("panning");
    if (surface.hasPointerCapture(id)) surface.releasePointerCapture(id);
  }
  surface.addEventListener("pointerdown", (e) => {
    stopZoom();
    if (e.pointerType !== "mouse" || e.button !== 2) return;
    e.preventDefault(); // Suppress the compatibility mousedown that starts native right-button zoom.
    surface.setPointerCapture(e.pointerId);
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY };
    surface.classList.add("panning");
  });
  surface.addEventListener("pointermove", (e) => {
    if (drag?.id !== e.pointerId) return;
    if (!(e.buttons & 2)) return endPan();
    scene.translateScene(e.clientX - drag.x, e.clientY - drag.y);
    drag.x = e.clientX;
    drag.y = e.clientY;
  });
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
    surface.addEventListener(type, (e) => {
      if (drag?.id === e.pointerId) endPan();
    });
  }
  surface.addEventListener("contextmenu", (e) => e.preventDefault());
  window.addEventListener("blur", () => {
    endPan();
    stopZoom();
  });
  return scene;
}
