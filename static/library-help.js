"use strict";

(() => {
  let visible;
  let anchor;
  let leaveTimer;

  function hide() {
    clearTimeout(leaveTimer);
    if (visible) visible.hidden = true;
    resize.disconnect();
    visible = null;
    anchor = null;
  }

  const resize = new ResizeObserver(() => {
    if (anchor && !anchor.getClientRects().length) hide();
  });

  function position() {
    if (!visible) return;
    const rect = anchor.getBoundingClientRect();
    const width = document.documentElement.clientWidth;
    const height = document.documentElement.clientHeight;
    const above = rect.top - visible.offsetHeight - 5;
    const left = Math.min(rect.left, width - visible.offsetWidth - 8);
    const below = Math.min(rect.bottom + 5, height - visible.offsetHeight - 8);
    visible.style.left = Math.max(8, left) + "px";
    visible.style.top = Math.max(8, above >= 8 ? above : below) + "px";
  }

  function onScroll() {
    if (!visible) return;
    const rect = anchor.getBoundingClientRect();
    if (rect.bottom <= 0 || rect.right <= 0 || rect.top >= innerHeight || rect.left >= innerWidth)
      hide();
    else position();
  }

  for (const [index, term] of document.querySelectorAll("[data-help]").entries()) {
    const tip = document.createElement("span");
    tip.id = "library-help-" + index;
    tip.className = "library-tooltip";
    tip.setAttribute("role", "tooltip");
    tip.textContent = term.dataset.help;
    tip.hidden = true;
    document.body.append(tip);

    const control = term.control || term;
    const existing = control.getAttribute("aria-describedby");
    control.setAttribute("aria-describedby", existing ? existing + " " + tip.id : tip.id);
    if (control === term && !term.matches("summary, [tabindex]")) term.tabIndex = 0;

    function show() {
      hide();
      anchor = term;
      resize.observe(term);
      visible = tip;
      tip.hidden = false;
      position();
    }

    function leave() {
      if (visible !== tip) return;
      clearTimeout(leaveTimer);
      leaveTimer = setTimeout(() => {
        if (!term.matches(":hover") && !tip.matches(":hover") && !control.matches(":focus-visible"))
          hide();
      }, 120);
    }
    term.addEventListener("pointerenter", show);
    term.addEventListener("pointerleave", leave);
    control.addEventListener("focus", () => {
      if (control.tabIndex >= 0 && control.matches(":focus-visible")) show();
    });
    control.addEventListener("blur", leave);
    tip.addEventListener("pointerenter", () => clearTimeout(leaveTimer));
    tip.addEventListener("pointerleave", leave);
  }

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hide();
  });
  document.addEventListener("pointerdown", (event) => {
    if (!event.target.closest("[data-help], .library-tooltip")) hide();
  });
  window.addEventListener("scroll", onScroll, true);
  window.addEventListener("resize", onScroll);
})();
