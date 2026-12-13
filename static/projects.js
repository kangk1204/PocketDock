"use strict";
const $ = id => document.getElementById(id);
const keyOf = r => r.kind + "/" + r.id;
const dirty = new Set();
const states = {starting:"준비 중", running:"진행 중", queued:"대기", complete:"완료", paused:"일시 중단", cancelled:"취소", failed:"실패", no_match:"통과 없음"};
const modes = {manual:"포켓 지정", auto:"자동 비교", all:"전체 비교", full:"전수 도킹", diverse:"다양성 표본", hierarchy:"계층 탐색"};
const typeName = r => r.archive ? "이전 라이브러리" : r.kind === "library" ? "라이브러리" : "워크벤치";
const target = r => [...new Set([r.gene?.split(" ")[0], r.acc].filter(Boolean))].join(" · ");
const project = r => [r.favorite ? "★" : "", r.project].filter(Boolean).join(" ");
const inputLabel = r => r.ligand_label || r.detail || "";
let rows = [], matches = [], live, reportTimer, recordsRevision = 0;
const statusOf = r => live?.get(keyOf(r)) || r.status;
const title = r => [project(r), target(r), inputLabel(r), typeName(r), states[statusOf(r)] || r.status].filter(Boolean).join(" · ");
const info = r => [
  new Date(r.date).toLocaleString("ko-KR"), modes[r.mode] || r.mode, r.quality_caption && "포켓 검사 " + r.quality_caption,
  r.sid && r.sid !== "—" && r.sid.toUpperCase(), r.pocket && "포켓 " + r.pocket,
  Number.isInteger(r.processed) && !live?.has(keyOf(r)) && r.processed.toLocaleString() + "종 처리",
  r.screen && !live?.has(keyOf(r)) && (r.screen.docked === 0 ? "도킹 미실행" :
    Number.isInteger(r.screen.completed) && "통과 포즈가 있는 포켓 " + r.screen.completed + "개"),
  "작업 #" + r.id.slice(0,6),
].filter(Boolean).join(" · ");
const fullId = r => "실행 ID " + r.id + (r.version ? " · 라이브러리 " + r.version : "");

// Browser Back restores the view without putting search terms or project names in a URL.
const previous = history.state || {};
const requested = previous.type ?? new URLSearchParams(location.search).get("type");
let source = requested === "archive" ? "library" : requested || "";
if (!["workbench","library"].includes(source)) source = "";
let limit = previous.limit || 30;
$("search").value = previous.search || "";
$("archiveOnly").checked = requested === "archive";
$("order").value = previous.order || "new";
$("starred").checked = !!previous.starred;
for (const [code,label] of Object.entries(states)) $("status").add(new Option(label,code));
if (Object.hasOwn(states, previous.status)) $("status").value = previous.status;
for (const button of $("sources").children) {
  button.onclick = () => {
    if (source === button.value) return;
    source = button.value;
    $("archiveOnly").checked = false;
    resetPage();
  };
}
function filter() {
  const q = $("search").value.trim().toLowerCase();
  const status = $("status").value;
  const archived = $("archiveOnly").checked;
  const narrowed = !!(q || status || $("group").value || $("starred").checked || archived);
  // Source totals cover every run on this PC, including earlier library versions.
  // Search and status narrow the list below without changing those totals.
  const totals = {"":rows.length, workbench:0, library:0};
  let hasArchive = false;
  const counts = new Map();
  matches = rows.filter(({r}) => {
    totals[r.kind]++;
    if (r.archive) hasArchive = true;
    if (($("starred").checked && !r.favorite) ||
        (source && source !== r.kind) || (archived && !r.archive) ||
        ($("group").value && r.project !== $("group").value)) return false;
    if (q && ![title(r), info(r), fullId(r), r.gene, r.memo, r.purpose, r.mode, "#" + r.id]
      .join(" ").toLowerCase().includes(q)) return false;
    const code = statusOf(r);
    counts.set(code, (counts.get(code) || 0) + 1);
    return !status || code === status;
  });
  for (const button of $("sources").children) {
    button.setAttribute("aria-pressed", String(source === button.value));
    button.querySelector("span").textContent = totals[button.value].toLocaleString();
  }
  $("archiveFilter").hidden = source !== "library" || (!hasArchive && !archived);
  for (const option of $("status").options) {
    if (!option.value) continue;
    const count = counts.get(option.value) || 0;
    option.hidden = option.value !== status && !count;
    option.textContent = states[option.value] + " (" + count.toLocaleString() + ")";
  }
  if ($("order").value === "old") matches.reverse();
  const visible = matches.slice(0,limit);
  const host = $("items");
  const shown = new Set(visible.map(row => row.card));
  for (const card of [...host.children]) if (!shown.has(card)) card.remove();
  visible.forEach((row,index) => {
    if (!row.card) row.card = createCard(row.r);
    const alias = (row.r.gene || "").split(" ").slice(1).find(a => a && a.toLowerCase() === q);
    row.card.querySelector("strong").textContent = target(row.r) + (alias ? " · 별칭 일치 (" + alias + ")" : "");
    if (host.children[index] !== row.card) host.insertBefore(row.card,host.children[index] || null);
  });
  $("count").textContent = [
    narrowed && matches.length === visible.length && "조건에 맞는 기록 " + matches.length.toLocaleString() + "건",
    matches.length > visible.length && matches.length.toLocaleString() + "건 중 " + visible.length + "건 표시",
    dirty.size && "저장하지 않은 메모 " + dirty.size + "건",
  ].filter(Boolean).join(" · ");
  $("more").hidden = visible.length === matches.length;
  $("empty").hidden = !!matches.length;
  $("empty").textContent = narrowed ? "조건에 맞는 실행이 없습니다. 필터를 초기화해 보세요." :
    source === "workbench" ? "워크벤치에서 실행한 작업이 아직 없어요. 전체를 누르면 모든 기록을 볼 수 있어요." :
    source === "library" ? "라이브러리에서 실행한 패널이 아직 없어요. 전체를 누르면 모든 기록을 볼 수 있어요." :
    "워크벤치나 라이브러리에서 첫 실험을 실행하면 여기에 표시됩니다.";
  $("export").disabled = !matches.length || !!dirty.size;
  $("reset").hidden = !(narrowed || source || $("order").value === "old");
  const type = archived ? "archive" : source;
  const url = new URL(location.href);
  if (type) url.searchParams.set("type",type);
  else url.searchParams.delete("type");
  history.replaceState({status,limit,search:$("search").value,type,
    order:$("order").value,group:$("group").value,starred:$("starred").checked}, "", url);
}
function groups() {
  const current = $("group").value || history.state?.group;
  const names = [...new Set(rows.map(({r}) => r.project).filter(Boolean))].sort();
  $("group").replaceChildren(new Option("모든 프로젝트", ""), ...names.map(n=>new Option(n,n)));
  $("names").replaceChildren(...names.map(n=>new Option(n,n)));
  if (names.includes(current)) $("group").value = current;
  filter();
}
function showStatus(r, card) {
  const state = statusOf(r);
  const badge = card.querySelector(".kind");
  badge.dataset.status = state;
  badge.textContent = typeName(r) + " · " + (states[state] || state);
  card.querySelector("strong").textContent = target(r);
  card.querySelector(".project").textContent = project(r);
  card.querySelector(".ligand").textContent = inputLabel(r);
  card.querySelector(".meta").textContent = info(r) + (r.context_review ?
    " · 원본 구조 확인 권장" + (r.kind === "library" ? " "+r.context_review+"종" : "") : "");
  const link = card.querySelector(".note-head a");
  const active = ["starting", "running", "queued"].includes(state);
  link.textContent = r.archive ? "이전 기록 보기" : active ? "진행 상황 보기" :
    state === "complete" ? "결과 보기" : "기록 보기";
  link.href = (r.archive ? "/library?archive=" : r.kind === "library" ? "/library?run=" : "/?run=") + encodeURIComponent(r.id);
  link.setAttribute("aria-describedby", card.querySelector(".meta").id);
  const tools = card.querySelector(".repeat-tools");
  const stateKey = r.archive ? "archive" : r.report || "repeat";
  if (tools.dataset.state !== stateKey) {
    tools.dataset.state = stateKey;
    tools.replaceChildren();
    if (!r.archive) addActions(tools, r);
  }
}
function createCard(r) {
  const card = $("item").content.firstElementChild.cloneNode(true);
  card.querySelector(".meta").id = r.kind + "-" + r.id;
  const form = card.querySelector("form"), msg = form.querySelector("output");
  showStatus(r, card);
  card.querySelector(".run-id").textContent = fullId(r);
  if (r.note_unavailable) {
    card.querySelector("summary").textContent = "저장된 메모를 읽을 수 없습니다. 원본은 그대로 보관됩니다.";
    form.hidden = true;
  }
  for (const key of ["project","purpose","memo"]) form.elements[key].value = r[key] || "";
  form.elements.favorite.checked = r.favorite;
  form.oninput = () => {
    if (!dirty.has(form)) { dirty.add(form); msg.textContent = "저장 전"; filter(); }
  };
  form.onsubmit = async e => {
    e.preventDefault();
    const body = {...Object.fromEntries(new FormData(form)),favorite:form.elements.favorite.checked,revision:r.revision};
    form.inert = true;
    try {
      const saved = await request("projects/" + keyOf(r), body);
      Object.assign(r,saved);
      showStatus(r,card);
      msg.textContent = "저장했습니다.";
      dirty.delete(form);
      groups();
    } catch (e) { msg.textContent = e.message; }
    finally { form.inert=false; }
  };
  return card;
}
window.addEventListener("beforeunload",e=>{if(dirty.size){e.preventDefault();e.returnValue=true;}});
function resetPage() { limit = 30; filter(); }
$("search").oninput = resetPage;
for (const id of ["status","archiveOnly","group","starred","order"]) $(id).onchange = resetPage;
$("more").onclick = () => { limit += 30; filter(); };
$("reset").onclick = () => {
  source = $("search").value = $("status").value = $("group").value = "";
  $("starred").checked = $("archiveOnly").checked = false;
  $("order").value = "new";
  resetPage();
};
$("export").onclick = () => {
  const notes = matches.map(({r}) => [title(r),info(r),fullId(r),r.purpose,r.memo].join("\n"));
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob(["\ufeff",notes.join("\n\n────────\n\n")],{type:"text/plain;charset=utf-8"}));
  a.download = "PocketDock-notes.txt";
  a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),1000);
};
async function refreshRecords() {
  const revision = ++recordsRevision;
  clearTimeout(reportTimer);
  $("refresh").disabled = true;
  try {
    const data = await request("projects");
    if (revision !== recordsRevision) return;
    if (!Array.isArray(data.items)) throw Error();
    const old = new Map(rows.map(row => [keyOf(row.r),row]));
    rows = data.items.map(item => {
      const key = keyOf(item), row = old.get(key);
      old.delete(key);
      if (!row?.card) return {r:item};
      // Keep the DOM and original note revision while editing. A stale write
      // must still be rejected if another tab saved a different note.
      const editing = dirty.has(row.card.querySelector("form")) || row.card.querySelector("details").open;
      if (!editing && (item.revision > row.r.revision || item.note_unavailable !== row.r.note_unavailable)) return {r:item};
      for (const field of ["status","sid","pocket","report","processed","gene","context_review","original_report","screen","quality_caption"]) row.r[field] = item[field];
      showStatus(row.r,row.card);
      return row;
    });
    for (const row of old.values()) if (row.card && dirty.has(row.card.querySelector("form"))) rows.push(row);
    $("notice").textContent = [
      data.skipped && "읽을 수 없는 실행 " + data.skipped + "건이 있습니다.",
      data.names_unavailable && "단백질 이름을 불러오지 못해 UniProt ID로 표시합니다.",
    ].filter(Boolean).join(" ");
    groups();
    if (rows.some(({r}) => r.report === "writing")) reportTimer = setTimeout(refreshRecords, 3000);
  } catch {
    if (revision !== recordsRevision) return;
    $("notice").textContent = "기록을 불러오지 못했습니다. 서버 연결을 확인한 뒤 새로고침을 누르세요.";
    if (!rows.length) $("count").textContent = "";
  } finally {
    if (revision === recordsRevision) $("refresh").disabled = false;
  }
}
$("refresh").onclick = refreshRecords;
window.addEventListener("pageshow", e => { if (e.persisted) refreshRecords(); });
refreshRecords();
document.addEventListener("queuestatuschange", ({detail}) => {
  const before = live;
  live = new Map(detail.map(item => [keyOf(item), item.starting ? "starting" : item.running ? "running" : "queued"]));
  for (const {r,card} of rows) if (card && live.has(keyOf(r))) showStatus(r,card);
  if (before && (live.size !== before.size || [...before.keys()].some(key => !live.has(key)))) {
    refreshRecords();
  } else if (rows.length) filter();
});

async function request(path, body, method = body ? "POST" : "GET") {
  const res = await fetch("/api/" + path, {method, headers:{"Content-Type":"application/json"},
    cache:"no-store", body:JSON.stringify(body)});
  const data = await res.json();
  if (!res.ok) throw Error(typeof data.detail === "string" ? data.detail : "조건을 다시 확인하세요.");
  return data;
}
function action(container, label, run) {
  const button = document.createElement("button");
  button.textContent = label;
  button.type = "button";
  button.onclick = async () => {
    button.disabled = true;
    try { await run(button); }
    catch (e) { alert(e.message); }
    finally { button.disabled = false; }
  };
  container.append(button);
}
function addActions(container, record) {
  const {kind,id} = record, source = {kind,id};
  const path = "reports/" + kind + "/" + id;
  function download() {
    const link = document.createElement("a");
    link.href = "/api/" + path;
    link.textContent = "Excel + 3D 보고서 ZIP ↓";
    container.prepend(link);
  }
  if (record.original_report) {
    const old = document.createElement("a");
    old.href = "/api/" + path + "?original=true";
    old.textContent = "이전 보고서 ↓";
    container.append(old);
  }
  if (record.report === "ready") download();
  else if (record.report === "writing") {
    const saving = document.createElement("span");
    saving.textContent = "보고서 저장 중…";
    container.append(saving);
  } else if (record.report) {
    action(container, record.report === "failed" ? "보고서 다시 만들기" : record.original_report ? "새 보고서 만들기" : "보고서 만들기", async button => {
      button.textContent = "저장 중…";
      try {
        const data = await request(path, {});
        if (data.status === "ready") {
          record.report = container.dataset.state = "ready";
          button.remove();
          download();
        } else await refreshRecords();
      } catch (e) { button.textContent = "보고서 다시 만들기"; throw e; }
    });
  }
  action(container, "같은 조건으로 실행", () => repeat(source, false));
  action(container, "표적 변경 · 일괄 실행", () => repeat(source, true));
  action(container, "템플릿 저장", async () => {
    const name = prompt("이 조건을 어떤 이름으로 저장할까요?", record.acc + " · " + (modes[record.mode] || ""));
    if (!name?.trim()) return;
    const saved = await request("templates", {...source,name:name.trim()});
    await loadTemplates(saved.id);
    $("templates").scrollIntoView({block:"center"});
  });
}
async function loadTemplates(current) {
  const list = await request("templates");
  $("templates").hidden = !list.length;
  $("templateList").replaceChildren(...list.map(x=>new Option([x.name,x.accession,x.quality_caption].filter(Boolean).join(" · "),x.id)));
  if (current) $("templateList").value = current;
}
$("useTemplate").onclick = () => repeat({kind:"template",id:$("templateList").value},true).catch(e=>alert(e.message));
$("deleteTemplate").onclick = async () => {
  if (!confirm("이 템플릿을 삭제할까요? 기존 실행과 결과는 유지됩니다.")) return;
  try { await request("templates/"+$("templateList").value,undefined,"DELETE"); await loadTemplates(); }
  catch (e) { alert(e.message); }
};
loadTemplates().catch(e => { $("notice").textContent = e.message; });

async function targets(text) {
  const keys = [...new Set(text.toUpperCase().split(/[\s,;]+/).filter(Boolean))];
  if (!keys.length || keys.length > 100) throw Error("표적을 1~100개 입력하세요.");
  const found = new Map();
  for (const key of keys) {
    const hits = await request("proteins?q=" + encodeURIComponent(key));
    const exact = hits.filter(x => x.acc === key);
    const matches = exact.length ? exact : hits.filter(x => (x.genes || "").split(" ")[0].toUpperCase() === key);
    const ids = new Set(matches.map(x => x.acc));
    if (ids.size !== 1) throw Error(key + " 표적을 특정할 수 없습니다. UniProt ID를 입력하세요.");
    const hit = matches[0];
    if (hit.available === false)
      throw Error([hit.symbol, hit.acc].filter(Boolean).join(" · ") + "의 구조가 현재 목록에 없습니다.");
    if (!exact.length && hits.some(x => x.match === "alias" && x.acc !== hit.acc))
      throw Error(key + "은 다른 표적의 별칭이기도 합니다. " + hit.symbol + "의 UniProt ID " + hit.acc + "를 확인해 입력하세요.");
    found.set(hit.acc, [(hit.genes || "").split(" ")[0], hit.acc].filter(Boolean).join(" · "));
  }
  return found;
}
let registering = false, repeatRevision = 0, registration;

function releaseRegistration(socket) {
  if (registration === socket) registration = undefined;
  socket?.close();
}

async function protectRegistration() {
  const prior = registration;
  const socket = new WebSocket("ws://" + location.host + "/api/tabs?registering=true");
  registration = socket;
  try {
    await new Promise((resolve, reject) => {
      const fail = () => reject(Error("대기열에 연결하지 못했습니다. 서버 창을 확인하세요."));
      const timer = setTimeout(fail, 8000);
      socket.onopen = () => { clearTimeout(timer); resolve(); };
      socket.onerror = socket.onclose = () => { clearTimeout(timer); fail(); };
    });
    return socket;
  } catch (error) {
    releaseRegistration(socket);
    throw error;
  } finally {
    // Keep the old reservation until the replacement has been accepted.
    prior?.close();
  }
}

$("repeat").onclose = () => {
  if (!$("repeat").open) releaseRegistration(registration);
};
$("closeRepeat").onclick = () => $("repeat").close();
$("repeat").oncancel = e => { if (registering) e.preventDefault(); };
window.addEventListener("beforeunload", e => { if (registering) {e.preventDefault();e.returnValue="";} });
async function repeat(source, change) {
  const stamp = ++repeatRevision;
  let info, socket;
  try {
    socket = await protectRegistration();
    if (stamp !== repeatRevision) return;
    info = await request("repeats/preview",source);
  } catch (error) {
    releaseRegistration(socket);
    if (stamp === repeatRevision) throw error;
    return;
  }
  if (stamp !== repeatRevision) return;
  const area = $("targetList"), start = $("repeatSubmit"), message = $("repeatStatus");
  const list = $("resolved"), token = crypto.randomUUID();
  const pending = new Map(), submitted = new Set();
  if (info.quality_policy && info.quality_policy !== "standard") change = false;
  $("repeatHeading").textContent = change ? "표적 선택" : "같은 조건으로 실행";
  $("repeatHint").textContent = [info.accession,info.detail,modes[info.mode],info.quality_caption,
    info.pocket && "포켓 #" + info.pocket,"탐색 강도 " + info.exhaustiveness].filter(Boolean).join(" · ");
  $("changeTarget").hidden = !change;
  $("sitePolicy").textContent = info.quality_policy && info.quality_policy !== "standard"
    ? "탐색용 조건은 같은 표적에서만 다시 실행할 수 있습니다." : info.pocket ?
    (info.kind === "library" ? "다른 표적은 공통 포켓을 새로 선정합니다." : "다른 표적은 자동 비교로 포켓을 선택합니다.") :
    "표적별로 해당 단백질의 구조와 포켓을 비교합니다.";
  area.value = info.accession;
  area.disabled = false;
  const reset = () => {
    pending.clear();
    message.textContent = "";
    for (const li of [...list.children]) if (!li.querySelector("a")) li.remove();
    start.hidden = false;
    start.textContent = change ? "표적 확인" : "대기열에 추가";
    if (!change) pending.set(info.accession, document.createElement("li"));
  };
  reset();
  area.oninput = reset;
  start.onclick = async () => {
    if (registering) return;
    registering = start.disabled = area.disabled = $("closeRepeat").disabled = true;
    try {
      if (socket.readyState !== WebSocket.OPEN) socket = await protectRegistration();
      if (!pending.size) {
        message.textContent = "표적 확인 중…";
        const found = await targets(area.value);
        for (const accession of submitted) found.delete(accession);
        if (!found.size) throw Error("이미 등록한 표적입니다. 다른 표적을 입력하세요.");
        const queue = await request("queue");
        if (found.size > queue.capacity - queue.items.length)
          throw Error("대기열에 " + (queue.capacity - queue.items.length) + "건을 더 넣을 수 있습니다.");
        for (const [acc,label] of found) {
          const li = document.createElement("li");
          li.textContent = label;
          pending.set(acc,li);
          list.append(li);
        }
        message.textContent = "표적과 ID를 확인한 뒤 추가하세요.";
        start.textContent = found.size + "건 대기열에 추가";
        return;
      }
      const count = pending.size;
      let n = 0;
      for (const [accession,li] of pending) {
        if (!li.parentNode) list.append(li);
        message.textContent = (++n) + " / " + count + " · " + accession + " 조건 확인 중";
        try {
          const job = await request("repeats",{...source,accession,request_id:token});
          const link = document.createElement("a");
          link.href = (job.kind === "library" ? "/library?run=" : "/?run=") + job.id;
          link.textContent = accession + " · 실행 열기 →";
          li.classList.remove("warning");
          li.replaceChildren(link);
          submitted.add(accession);
          pending.delete(accession);
          evaluationQueue.refresh();
        } catch(e) {
          li.textContent = accession + " · " + e.message;
          li.className = "warning";
        }
      }
      message.textContent = (count - pending.size) + "건 등록" + (pending.size ? " · " + pending.size + "건 확인 필요" : " · 창을 닫고 화면 위의 ‘대기열 열기’를 눌러 순서를 확인하세요.");
      refreshRecords();
      start.hidden = !pending.size;
      if (!pending.size) {
        releaseRegistration(socket);
      } else {
        if (change) {
          area.value = [...pending.keys()].join("\n");
          message.textContent += " · 등록되지 않은 표적을 수정하거나 다시 시도하세요.";
        }
        start.textContent = "등록되지 않은 표적 다시 시도";
      }
    } catch (e) { message.textContent = e.message; }
    finally {
      registering = start.disabled = $("closeRepeat").disabled = false;
      area.disabled = start.hidden;
    }
  };
  $("repeat").showModal();
  if (change) area.select();
}
