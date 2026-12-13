"use strict";
(() => {
  let socket, reconnect, away = false;
  function connect() {
    if (away || socket?.readyState === WebSocket.OPEN || socket?.readyState === WebSocket.CONNECTING) return;
    const ws = socket = new WebSocket("ws://" + location.host + "/api/tabs");
    ws.onclose = () => {
      if (ws === socket && !away) reconnect = setTimeout(connect, 2500);
    };
  }
  window.addEventListener("pagehide", () => {
    away = true;
    clearTimeout(reconnect);
    socket?.close();
  });
  window.addEventListener("pageshow", () => { away = false; connect(); });
  connect();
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
        <label for="panelMode">라이브러리 도킹 방식</label>
        <select id="panelMode" name="panel_mode">
          <option value="auto">자동 병렬 실행</option>
          <option value="serial">순차 실행</option>
        </select>
        <p>공통 또는 고정 포켓에서 전수 도킹과 다양성 표본을 실행하면 CPU와 여유 메모리에 맞춰 최대 4종을 함께 계산합니다.</p>
        <p>다음 계산부터 적용합니다. 진행 중이거나 중단했던 패널은 기존 설정을 유지합니다. 실제 CPU 사용률은 달라질 수 있습니다.</p>
      </fieldset>
      <fieldset>
        <label for="execMode">실행 모드</label>
        <select id="execMode" name="mode">
          <option value="normal">일반</option>
          <option value="continuous">연속 실행</option>
          <option value="night">야간 실행</option>
        </select>
        <div class="night-range">
          <label>시작<input type="time" name="start" required></label>
          <label>종료<input type="time" name="end" required></label>
        </div>
        <p class="pref-mode"></p>
      </fieldset>
      <label class="pref-check"><input type="checkbox" name="auto_exit">대기열을 모두 처리하면 PocketDock 종료</label>
      <label class="pref-check"><input type="checkbox" name="auto_report">완료 시 Excel과 오프라인 3D 보고서 저장</label>
      <div class="pref-actions"><output role="status"></output>
      <button class="primary" type="submit">설정 저장</button></div>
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
  function mode() {
    form.querySelector(".night-range").hidden = fields.mode.value !== "night";
    form.querySelector(".pref-mode").textContent = {
      normal:"마지막 탭을 닫고 30초가 지나면 이미 시작한 화합물의 계산을 마친 뒤 멈춥니다.",
      continuous:"브라우저를 닫아도 계산합니다. 검은 서버 창을 열어 두고 PC가 절전 모드로 들어가지 않게 해 주세요.",
      night:"탭을 닫아도 지정한 시간대에 계산합니다. PC와 서버를 켜 두세요. 종료 시각에는 이미 시작한 화합물의 계산을 마친 뒤 멈춥니다."
    }[fields.mode.value];
  }
  fields.mode.onchange = mode;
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
      fields.panel_mode.value = prefs.panel_mode || "auto";
      for (const key of ["mode","start","end"]) fields[key].value = prefs[key];
      fields.auto_exit.checked = prefs.auto_exit;
      fields.auto_report.checked = prefs.auto_report;
      mode();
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
      if (fields.start.value === fields.end.value) {
        output.textContent = "시작 시각과 종료 시각을 다르게 선택하세요.";
        return;
      }
      const body = {...prefs, cpu_percent:Number(fields.cpu_percent.value),
        panel_mode:fields.panel_mode.value, mode:fields.mode.value, start:fields.start.value, end:fields.end.value, auto_exit:fields.auto_exit.checked, auto_report:fields.auto_report.checked};
      const res = await fetch("/api/settings", {method:"PUT", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
      if (!res.ok) {
        const err = await res.json();
        output.textContent = typeof err.detail === "string" ? err.detail : "입력한 설정을 확인하세요.";
        return;
      }
      panel.close();
      document.dispatchEvent(new Event("settingschange"));
    } catch {
      output.textContent = "설정을 저장하지 못했습니다. 서버 연결을 확인하세요.";
    } finally { save.disabled = false; }
  };
})();
