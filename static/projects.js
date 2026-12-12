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
fetch("/api/projects",{cache:"no-store"}).then(r=>r.json()).then(data=>{
  data.items.forEach(add);groups();
  if(!data.items.length) $("notice").textContent="첫 실험을 실행하면 여기에 기록이 나타납니다.";
  if(data.skipped) $("notice").textContent="읽을 수 없는 실행 "+data.skipped+"건을 생략했습니다.";
}).catch(()=>{$("notice").textContent="실행 기록을 열지 못했습니다. 서버 연결을 확인하세요.";});
