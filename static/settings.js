"use strict";
(() => {
  const trigger = document.createElement("button");
  trigger.className = "settings-trigger";
  trigger.type = "button";
  trigger.textContent = "⚙ 환경설정";
  trigger.setAttribute("aria-haspopup", "dialog");
  document.querySelector(".navwrap").append(trigger);
  const panel = document.createElement("dialog");
  panel.className = "preferences";
  panel.setAttribute("aria-labelledby", "settingsHeading");
  panel.innerHTML = `
    <form>
      <div class="pref-heading"><h2 id="settingsHeading">환경설정</h2><button type="button" aria-label="닫기">×</button></div>
      <fieldset>
        <label class="pref-heading" for="cpuLimit">CPU 사용 한도 <strong></strong></label>
        <input type="range" min="10" max="100" id="cpuLimit" name="cpu_percent">
        <div class="preset-row">
          <button type="button" data-cpu="25">저전력 · 25%</button>
          <button type="button" data-cpu="50">균형 · 50%</button>
          <button type="button" data-cpu="100">고성능 · 100%</button>
        </div>
        <p class="cpu-count"></p>
        <p>다음 계산부터 적용합니다. 진행 중이거나 중단했던 패널은 기존 설정을 유지합니다. 실제 CPU 사용률은 달라질 수 있습니다.</p>
      </fieldset>
      <output role="status"></output>
      <button class="primary" type="submit">설정 저장</button>
    </form>`;
  document.body.append(panel);
  const form = panel.querySelector("form"), fields = form.elements;
  const output = form.querySelector("output"), save = form.querySelector(".primary");
  let prefs, available;
  function update() {
    const n = Number(fields.cpu_percent.value);
    form.querySelector("strong").textContent = n + "%";
    form.querySelector(".cpu-count").textContent = "논리 CPU " + available +
      "개 중 최대 " + Math.max(1, Math.floor(available*n/100)) + "개 사용";
    form.querySelectorAll("[data-cpu]").forEach(b => b.setAttribute("aria-pressed", Number(b.dataset.cpu) === n));
  }
  fields.cpu_percent.oninput = update;
  form.querySelectorAll("[data-cpu]").forEach(b => b.onclick = () => {
    fields.cpu_percent.value = b.dataset.cpu;
    update();
  });
  form.querySelector('[aria-label="닫기"]').onclick = () => panel.close();
  trigger.onclick = async () => {
    trigger.disabled = true;
    try {
      const res = await fetch("/api/settings", {cache:"no-store"});
      if (!res.ok) throw Error();
      ({preferences:prefs, available} = await res.json());
      fields.cpu_percent.value = prefs.cpu_percent;
      output.textContent = "";
      update();
      panel.showModal();
    } catch {
      alert("설정을 열 수 없습니다. 서버 창을 확인하세요.");
    } finally { trigger.disabled = false; }
  };
  form.onsubmit = async e => {
    e.preventDefault();
    save.disabled = true;
    try {
      const body = {...prefs, cpu_percent:Number(fields.cpu_percent.value)};
      const res = await fetch("/api/settings", {method:"PUT", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
      if (!res.ok) throw Error();
      panel.close();
      document.dispatchEvent(new Event("settingschange"));
    } catch {
      output.textContent = "설정을 저장하지 못했습니다. 서버 연결을 확인하세요.";
    } finally { save.disabled = false; }
  };
})();
