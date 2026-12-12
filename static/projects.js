"use strict";
const $ = id => document.getElementById(id);
const rows = [];
const dirty = new Set();
const states = {complete:"완료",running:"진행 중",queued:"대기",paused:"중단됨",failed:"실패",cancelled:"취소",no_match:"통과 없음"};
const title = r => [r.favorite ? "★" : "", r.project || "미분류", r.acc, r.ligand_label, r.kind === "library" ? "라이브러리" : "워크벤치", states[r.status] || r.status].filter(Boolean).join(" · ");
const info = r => [new Date(r.date).toLocaleString("ko-KR"),r.mode,r.sid,r.pocket && "#" + r.pocket,r.version,r.id].filter(Boolean).join(" · ");
const modes = {manual:"포켓 지정", auto:"자동 비교", all:"전체 비교", full:"전수 도킹", diverse:"다양성 표본", hierarchy:"계층 탐색"};
function filter() {
  const q = $("search").value.trim().toLowerCase();
  let count = 0;
  for (const {r,card} of rows) {
    card.hidden = ($("starred").checked && !r.favorite) ||
      ($("group").value && r.project !== $("group").value) ||
      ![title(r),info(r),r.memo,r.purpose].join(" ").toLowerCase().includes(q);
    if (!card.hidden) count++;
  }
  $("count").textContent = count + "건 표시 · 저장된 내용만 내보냅니다.";
  $("export").disabled = !count || !!dirty.size;
}
function groups() {
  const current = $("group").value;
  const names = [...new Set(rows.map(({r}) => r.project).filter(Boolean))].sort();
  $("group").replaceChildren(new Option("모든 프로젝트", ""), ...names.map(n=>new Option(n,n)));
  $("names").replaceChildren(...names.map(n=>new Option(n,n)));
  if (names.includes(current)) $("group").value = current;
  filter();
}
function add(r) {
  const card = $("item").content.firstElementChild.cloneNode(true);
  const form = card.querySelector("form"), msg = form.querySelector("output");
  const label = card.querySelector("strong");
  const updateTitle = () => {
    label.textContent = [r.favorite ? "★" : "", r.project || "미분류", r.acc].filter(Boolean).join(" · ");
  };
  updateTitle();
  card.querySelector(".kind").textContent = (r.kind === "library" ? "라이브러리" : "워크벤치") + " · " + (states[r.status] || r.status);
  card.querySelector(".ligand").textContent = r.ligand_label || "";
  card.querySelector(".meta").textContent = [new Date(r.date).toLocaleString("ko-KR"),modes[r.mode] || r.mode,r.sid && r.sid !== "—" && r.sid.toUpperCase(),r.pocket && "포켓 " + r.pocket].filter(Boolean).join(" · ");
  card.querySelector(".run-id").textContent = "실행 ID " + r.id + (r.version ? " · 라이브러리 " + r.version : "");
  card.querySelector("a").href = r.archive ? "/library?archive=" + r.id + "#archive" : (r.kind === "library" ? "/library?run=" : "/?run=") + r.id + (r.kind === "library" ? "#analysis" : "");
  for (const key of ["project","purpose","memo"]) form.elements[key].value = r[key];
  form.elements.favorite.checked = r.favorite;
  form.oninput = () => { dirty.add(form); msg.textContent="저장 전"; filter(); };
  form.onsubmit = async e => {
    e.preventDefault();
    const body = {...Object.fromEntries(new FormData(form)),favorite:form.elements.favorite.checked,revision:r.revision};
    form.inert = true;
    try {
      const response = await fetch("/api/projects/"+r.kind+"/"+r.id,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
      const saved = await response.json();
      if (!response.ok) throw Error(typeof saved.detail==="string"?saved.detail:"저장할 수 없습니다.");
      Object.assign(r,saved);
      updateTitle();
      msg.textContent="저장했습니다.";
      dirty.delete(form);
      groups();
    } catch (e) { msg.textContent=e.message; }
    finally { form.inert=false; }
  };
  if (!r.archive) addActions(card.querySelector(".repeat-tools"), r);
  rows.push({r,card});
  $("items").append(card);
}
window.addEventListener("beforeunload",e=>{if(dirty.size){e.preventDefault();e.returnValue=true;}});
$("search").oninput=$("group").onchange=$("starred").onchange=filter;
$("export").onclick=()=>{
  const notes=rows.filter(x=>!x.card.hidden).map(({r})=>[title(r),info(r),r.purpose,r.memo].join("\n"));
  const a=document.createElement("a");
  a.href=URL.createObjectURL(new Blob(["\ufeff",notes.join("\n\n────────\n\n")],{type:"text/plain;charset=utf-8"}));
  a.download="PocketDock-notes.txt";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
};
let recordsRevision = 0;
function refreshRecords() {
 const revision = ++recordsRevision;
 if (dirty.size || document.querySelector("#items details[open]")) {
   $("notice").textContent = "작업 상태가 바뀌었습니다. 메모를 저장한 뒤 새로고침하세요.";
   return;
 }
 fetch("/api/projects",{cache:"no-store"}).then(r=>r.json()).then(data=>{
  if (revision !== recordsRevision || dirty.size || document.querySelector("#items details[open]")) return;
  $("items").replaceChildren();
  rows.length=0;
  $("notice").textContent="";
  data.items.forEach(add);groups();
  if(!data.items.length) $("notice").textContent="첫 실험을 실행하면 여기에 기록이 나타납니다.";
  if(data.skipped) $("notice").textContent="읽을 수 없는 실행 "+data.skipped+"건을 생략했습니다.";
}).catch(()=>{$("notice").textContent="실행 기록을 열지 못했습니다. 서버 연결을 확인하세요.";});

}
refreshRecords();
document.addEventListener("queueidle",refreshRecords);
document.addEventListener("queuechange",refreshRecords);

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
  if (record.report === "ready") download();
  else if (record.report) {
    action(container, record.report === "failed" ? "보고서 다시 만들기" : "보고서 만들기", async button => {
      button.textContent = "저장 중…";
      try {
        const data = await request(path, {});
        if (data.status === "ready") { button.remove(); download(); }
        else button.textContent = "보고서 저장 확인";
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
  $("templateList").replaceChildren(...list.map(x=>new Option(x.name + " · " + x.accession,x.id)));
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
    found.set(hit.acc, [(hit.genes || "").split(" ")[0], hit.acc].filter(Boolean).join(" · "));
  }
  return found;
}
let registering = false;
$("closeRepeat").onclick = () => $("repeat").close();
$("repeat").oncancel = e => { if (registering) e.preventDefault(); };
window.addEventListener("beforeunload", e => { if (registering) {e.preventDefault();e.returnValue="";} });
async function repeat(source, change) {
  const info = await request("repeats/preview",source);
  const area = $("targetList"), start = $("repeatSubmit"), message = $("repeatStatus");
  const list = $("resolved"), token = crypto.randomUUID();
  const pending = new Map();
  $("repeatHeading").textContent = change ? "표적 선택" : "같은 조건으로 실행";
  $("repeatHint").textContent = [info.accession,info.detail,modes[info.mode],
    info.pocket && "포켓 #" + info.pocket,"탐색 강도 " + info.exhaustiveness].filter(Boolean).join(" · ");
  $("changeTarget").hidden = !change;
  $("sitePolicy").textContent = info.pocket ?
    (info.kind === "library" ? "다른 표적은 공통 포켓을 새로 선정합니다." : "다른 표적은 자동 비교로 포켓을 선택합니다.") :
    "표적별로 해당 단백질의 구조와 포켓을 비교합니다.";
  area.value = info.accession;
  area.disabled = false;
  const reset = () => {
    pending.clear();
    message.textContent = "";
    list.replaceChildren();
    start.hidden = false;
    start.textContent = change ? "표적 확인" : "대기열에 추가";
    if (!change) pending.set(info.accession, document.createElement("li"));
  };
  reset();
  area.oninput = reset;
  start.onclick = async () => {
    if (registering) return;
    registering = start.disabled = area.disabled = $("closeRepeat").disabled = true;
    let batch;
    try {
      if (!pending.size) {
        message.textContent = "표적 확인 중…";
        const found = await targets(area.value);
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
      if (count > 1) {
        // An open registration keeps auto-exit from interrupting a batch.
        batch = new WebSocket("ws://" + location.host + "/api/tabs?registering=true");
        await new Promise((resolve, reject) => {
          batch.onopen = resolve;
          batch.onerror = () => reject(Error("일괄 실행에 연결하지 못했습니다. 서버 창을 확인하세요."));
        });
      }
      let n = 0;
      for (const [accession,li] of pending) {
        if (!li.parentNode) list.append(li);
        message.textContent = (++n) + " / " + count + " · " + accession + " 조건 확인 중";
        try {
          const job = await request("repeats",{...source,accession,request_id:token});
          const link = document.createElement("a");
          link.href = (job.kind === "library" ? "/library?run=" : "/?run=") + job.id;
          link.textContent = accession + " · 실행 열기 →";
          li.replaceChildren(link);
          pending.delete(accession);
          evaluationQueue.refresh();
        } catch(e) {
          li.textContent = accession + " · " + e.message;
          li.className = "warning";
        }
      }
      message.textContent = (count - pending.size) + "건 등록" + (pending.size ? " · " + pending.size + "건 확인 필요" : " · 실행 관리에서 순서를 변경할 수 있습니다.");
      refreshRecords();
      start.hidden = !pending.size;
      start.textContent = "등록되지 않은 표적 다시 시도";
    } catch (e) { message.textContent = e.message; }
    finally {
      batch?.close();
      registering = start.disabled = $("closeRepeat").disabled = false;
      area.disabled = !!list.querySelector("a");
    }
  };
  $("repeat").showModal();
  if (change) area.select();
}
