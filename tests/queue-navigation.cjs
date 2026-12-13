// Run with playwright-core and Chrome installed: node --test tests/queue-navigation.cjs
// All requests stay inside the browser test. No local server or research data needed.
const {test, before, after} = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require("playwright-core");

const base = "http://127.0.0.1:19123";
let browser;
before(async () => { browser = await chromium.launch({channel: "chrome"}); });
after(async () => { await browser?.close(); });
async function fixture(t) {
  const page = await browser.newPage({reducedMotion: "reduce"});
  t.after(() => page.close());
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  const jobs = ["workbench", "library", "workbench"].map((kind, i) => ({
    kind, id: String(i + 1).repeat(32), ticket: String(i + 4).repeat(32),
    acc: "P00533", gene: "EGFR", status: "queued", step: "대기", running: false,
    date: Date.now() + i, project: "", purpose: "", memo: ""
  }));
  const queue = {
    revision: "initial", items: structuredClone(jobs), capacity: 100, usage: {},
    preferences: {mode: "normal", cpu_percent: 50}
  };
  const responses = new Map();
  const registrations = new Set();
  await page.routeWebSocket(/\/api\/tabs(?:\?.*)?$/, socket => {
    if (!socket.url().includes("registering=true")) return;
    registrations.add(socket);
    socket.onClose(() => registrations.delete(socket));
  });
  await page.route("**/*", async route => {
    const {pathname} = new URL(route.request().url());
    const file = {"/": "index.html", "/projects": "projects.html", "/library": "library.html"}[pathname];
    if (file || pathname.startsWith("/static/"))
      return route.fulfill({path: path.join(__dirname, "../static", file || pathname.slice(8))});
    if (responses.has(pathname)) return responses.get(pathname)(route);
    if (pathname === "/api/queue") return route.fulfill({json: queue});
    if (pathname === "/api/projects") return route.fulfill({json: {items: jobs}});
    if (pathname === "/api/jobs/" + jobs[2].id) return route.fulfill({json: jobs[2]});
    if (pathname === "/api/library/build-status") return route.fulfill({json:{stage:"unavailable"}});
    return route.fulfill({json: []});
  });

  return {page, jobs, queue, responses, errors, registrations};
}

test("Add evaluation → research notes keeps the mixed queue and unsaved memo", async t => {
  const {page, jobs, queue, responses, errors} = await fixture(t);
  let release;
  const loading = new Promise(resolve => { release = resolve; });
  responses.set("/api/proteins", async route => {
    await loading;
    await route.fulfill({json: []});
  });
  await page.goto(base + "/?run=" + jobs[2].id);
  await page.locator("#progressPanel .eval-item.is-selected").waitFor();
  await page.locator("#addEvaluation button").click();
  // A late target lookup used to reopen the progress dialog over the menu.
  const loaded = page.waitForResponse(r => r.url().includes("/api/proteins"));
  release();
  await (await loaded).finished();
  await page.getByRole("link", {name: "연구노트", exact: true}).click();
  const note = page.locator("#items article").first();
  await note.locator("summary").click();
  const memo = note.locator("textarea");
  await memo.fill("작성 중인 메모");
  await page.getByRole("button", {name: "대기열 열기"}).click();
  const dialog = page.locator("#queueDialog");
  await dialog.waitFor();
  const links = dialog.locator(".eval-link");
  assert.deepEqual(await links.evaluateAll(list => list.map(a => new URL(a.href).searchParams.get("run"))),
    jobs.map(job => job.id));
  // The queue starts a job before its saved record has been updated.
  queue.items[0].running = true;
  queue.revision = "started";
  await page.evaluate(() => document.dispatchEvent(new Event("settingschange")));
  await dialog.locator(".is-running").waitFor();
  await dialog.getByRole("button", {name: "닫기"}).click();
  assert.match(await note.locator(".kind").textContent(), /진행 중/);
  assert.equal(await memo.inputValue(), "작성 중인 메모");
  assert.deepEqual(errors, []);
});

test("A slow preview cannot replace a later choice or change its submitted ID", async t => {
  const {page, jobs, responses, errors} = await fixture(t);
  let release;
  const delayed = new Promise(resolve => { release = resolve; });
  const submissions = [];
  responses.set("/api/repeats/preview", async route => {
    const {kind, id} = route.request().postDataJSON();
    if (id === jobs[0].id) await delayed;
    await route.fulfill({json:{kind, accession:"P00533", detail:kind, mode:"full", exhaustiveness:4}});
  });
  responses.set("/api/repeats", route => {
    submissions.push(route.request().postDataJSON());
    return route.fulfill({json:jobs[1]});
  });
  await page.goto(base + "/projects");
  const buttons = page.locator("#items").getByText("같은 조건으로 실행");
  const first = page.waitForRequest(req => req.url().endsWith("/preview"));
  await buttons.nth(0).click();
  await first;
  await buttons.nth(1).click();
  await page.locator("#repeat[open]").waitFor();
  const oldResponse = page.waitForResponse(res => res.url().endsWith("/preview"));
  release();
  await (await oldResponse).finished();
  await page.locator("#repeatSubmit").click();
  await page.locator("#resolved a").waitFor();
  assert.equal(submissions.length, 1);
  assert.equal(submissions[0].id, jobs[1].id);
  assert.equal(submissions[0].kind, jobs[1].kind);
  assert.deepEqual(errors, []);
});

test("An unreadable pending panel cannot break startup or submit stale data", async t => {
  const {page, responses, errors} = await fixture(t);
  let writes = 0;
  responses.set("/api/library/runs", route => {
    if (route.request().method() === "POST") writes++;
    return route.fulfill({json:[]});
  });
  for (const pending of ["{", "[]", '{"request_id":"bad"}']) {
    await page.goto(base+"/projects");
    await page.evaluate(raw => sessionStorage.setItem("pd.library.pending", raw), pending);
    await page.goto(base+"/library");
    await page.locator("#catalogUpdate:not([hidden])").waitFor();
    assert.equal(await page.evaluate(() => sessionStorage.getItem("pd.library.pending")), null);
    assert.deepEqual(errors, []);
    assert.equal(writes, 0);
  }
});

test("A bad row stays in order, only valid rows link to progress, then recovers", async t => {
  const {page, jobs, queue, errors} = await fixture(t);
  const broken = queue.items[1];
  Object.assign(broken,{unavailable:true, acc:null, gene:null, detail:"저장된 작업 정보를 읽을 수 없습니다."});
  await page.goto(base+"/projects");
  await page.locator("#openQueue").click();
  const rows = page.locator("#queueDialog .eval-item");
  assert.equal(await rows.count(), 3);
  assert.equal(await rows.nth(1).locator("a[href]").count(), 0);
  assert.match(await rows.nth(1).innerText(), /읽을 수 없습니다/);
  assert.equal(await rows.nth(2).locator("a").getAttribute("href"), "/?run="+jobs[2].id);
  queue.items[1] = jobs[1];
  await page.evaluate(() => evaluationQueue.refresh());
  assert.equal(await rows.nth(1).locator("a").getAttribute("href"), "/library?run="+jobs[1].id+"#progress");
  assert.deepEqual(errors, []);
});

test("The old history link opens Notes, with safe offline and reconnect handling in the queue", async t => {
  const {page, queue, responses, errors} = await fixture(t);
  await page.goto(base+"/#history");
  await page.waitForURL(base+"/projects");
  await page.locator("#openQueue").click();
  const tray = page.locator("#queueDialog .eval-queue");
  await tray.locator("li").first().waitFor();
  responses.set("/api/queue", route => route.fulfill({status:503,body:"offline"}));
  await page.evaluate(() => evaluationQueue.refresh());
  assert.equal(await tray.evaluate(e => e.inert), true);
  assert.match(await page.locator(".queue-state").innerText(), /연결 확인/);
  responses.set("/api/queue", route => route.fulfill({status:404,body:"missing endpoint"}));
  await page.evaluate(() => evaluationQueue.refresh());
  assert.match(await page.locator(".queue-state").innerText(), /계산이 끝나면 서버 창/);
  queue.items.reverse();
  queue.revision = "after";
  responses.delete("/api/queue");
  await page.evaluate(() => evaluationQueue.refresh());
  assert.equal(await tray.evaluate(e => e.inert), false);
  assert.doesNotMatch(await page.locator(".queue-state").innerText(), /서버 창/);
  assert.equal(await tray.locator("li").first().getAttribute("data-job"), queue.items[0].ticket);
  assert.deepEqual(errors, []);
});

test("Selection follows a ticket across reorder, dispatch and another tab's cancellation", async t => {
  const {page, queue, jobs, responses, errors} = await fixture(t);
  const cancelled = [];
  responses.set("/api/queue/cancel", route => {
    const {tickets} = route.request().postDataJSON();
    cancelled.push(...tickets);
    queue.items = queue.items.filter(item => !tickets.includes(item.ticket));
    return route.fulfill({json:{cancelled:tickets}});
  });
  await page.goto(base+"/projects");
  await page.locator("#openQueue").click();
  const checks = page.locator("#queueDialog .eval-move input");
  for (const i of [0, 1, 2]) await checks.nth(i).check();
  // The second job starts. The first is cancelled and re-added with the same ID.
  queue.items = [{...jobs[1], running:true}, jobs[2], {...jobs[0], ticket:"a".repeat(32)}];
  queue.revision = "next";
  await page.evaluate(() => evaluationQueue.refresh());
  assert.deepEqual(await checks.evaluateAll(boxes => boxes.map(b => b.checked)), [true, false]);
  page.once("dialog", dialog => dialog.accept());
  const posted = page.waitForResponse(response => response.url().endsWith("/queue/cancel"));
  await page.locator("#queueDialog .eval-selected").click();
  await (await posted).finished();
  await page.waitForFunction(() => document.querySelectorAll("#queueDialog .eval-item").length === 2);
  assert.deepEqual(cancelled, [jobs[2].ticket]);
  assert.deepEqual(queue.items.map(item => item.id), [jobs[1].id, jobs[0].id]);
  assert.deepEqual(errors, []);
});

test("Four main links everywhere, one saved list, and old analysis and archive bookmarks still work", async t => {
  const {page, jobs, queue, responses, errors} = await fixture(t);
  queue.items = [];
  const archived = jobs[1];
  Object.assign(archived, {status:"complete", archive:true});
  const archivePath = "/api/library/runs/" + archived.id + "/archive";
  responses.set(archivePath, route => route.fulfill({json:{
    acc:archived.acc,version:"legacy",status:"complete",created:archived.date/1000,
    items:[{name:"example", status:"accepted", energy:0}, {name:"missing", status:"excluded", energy:null}]
  }}));
  for (const path of ["/", "/library", "/projects", "/static/help.html"]) {
    await page.goto(base + path);
    assert.deepEqual(await page.locator("header nav a").allTextContents(), ["워크벤치","라이브러리","연구노트","도움말"]);
    assert.equal(await page.locator("header nav [aria-current=page]").getAttribute("href"), path);
    assert.equal(await page.locator("#history, .run-archive, #libHistory, #singleRuns, #oldRuns").count(), 0);
    if (path === "/library")
      assert.deepEqual(await page.locator("[data-pane]").allTextContents(), ["패널 설정","화합물 목록"]);
  }
  await page.goto(base+"/library#analysis");
  await page.waitForURL(base+"/projects");
  await page.locator("#items article").first().waitFor();
  assert.equal(await page.locator("#items article").count(), 3);
  await page.goto(base+"/library#archive");
  await page.waitForURL(base+"/projects?type=archive");
  await page.locator("#items article").first().waitFor();
  assert.equal(await page.locator("#items article").count(), 1);
  assert.equal(await page.locator("#sources [aria-pressed=true]").getAttribute("value"), "library");
  assert.ok(await page.locator("#archiveOnly").isChecked());
  await page.getByRole("link", {name:"이전 기록 보기"}).click();
  await page.locator("#archiveDownload").waitFor();
  assert.match(await page.locator("#archiveStatus").innerText(), /P00533.*완료.*2종 처리.*legacy/);
  assert.equal(await page.locator("#archiveDownload").getAttribute("href"),archivePath+".xlsx");
  assert.deepEqual(await page.locator("#oldRows td:nth-child(3)").allTextContents(),["0","—"]);
  assert.equal(await page.locator("#panelNav").isVisible(), false);
  assert.equal(await page.locator("header nav [aria-current=page]").getAttribute("href"),"/projects");
  await page.locator(".back-to-records").click();
  await page.locator("#items article").first().waitFor();
  assert.ok(await page.locator("#archiveOnly").isChecked());
  assert.deepEqual(errors, []);
});

test("Source counts include previous library runs once and remain visible for an empty source", async t => {
  const {page, jobs, queue, responses, errors} = await fixture(t);
  queue.items = [];
  jobs.push({...jobs[1],id:"f".repeat(32),archive:true,status:"complete"});
  await page.goto(base+"/projects");
  const cards = page.locator("#items article");
  const counts = page.locator("#sources span");
  await cards.first().waitFor();
  assert.deepEqual(await counts.allTextContents(),["4","2","2"]);
  assert.equal(await cards.count(),4);
  assert.ok(await page.locator("#archiveFilter").isHidden());
  await page.locator("#sources button[value=library]").click();
  assert.equal(await cards.count(),2);
  assert.match(page.url(),/type=library$/);
  await page.locator("#archiveOnly").check();
  assert.equal(await cards.count(),1);
  assert.match(await cards.first().innerText(),/이전 라이브러리/);
  await page.locator("#sources button[value=workbench]").click();
  assert.equal(await cards.count(),2);
  assert.ok(await page.locator("#archiveFilter").isHidden());
  await page.locator("#status").selectOption("queued");
  await page.locator("#search").fill("111111");
  assert.equal(await cards.count(),1);
  assert.deepEqual(await counts.allTextContents(),["4","2","2"]);
  assert.equal(page.url(),base+"/projects?type=workbench");
  await page.locator("#reset").click();
  assert.equal(page.url(),base+"/projects");
  assert.equal(await cards.count(),4);
  responses.set("/api/projects", route => route.fulfill({json:{items:jobs.slice(0,1)}}));
  await page.goto(base+"/projects?type=library");
  await page.locator("#empty").waitFor();
  assert.match(await page.locator("#empty").innerText(), /라이브러리/);
  assert.deepEqual(await counts.allTextContents(),["1","1","0"]);
  await page.locator('#sources button[value=""]').click();
  assert.equal(await cards.count(),1);
  assert.deepEqual(errors,[]);
});

test("Filter all records, including beyond page one, and export only matches in the chosen order", async t => {
  const {page, jobs, queue, errors} = await fixture(t);
  queue.items = [];
  for (const job of jobs) job.status = "complete";
  jobs[0].ligand_label = "SMILES example";
  jobs[1].detail = "Panel A";
  jobs[1].id = jobs[0].id; // Same ID in both stores must not collide.
  for (let i=0; i<31; i++)
    jobs.push({...jobs[0],id:(i+20).toString(16).padEnd(32,"0"),date:Date.now()-1000*(i+1)});
  const last = jobs.at(-1);
  Object.assign(last,{gene:"LATE ALIAS", acc:"P01116",project:"Study",memo:"end",favorite:true,status:"failed"});
  await page.goto(base+"/projects");
  await page.locator("#more").waitFor();
  assert.equal(await page.locator("#items article").count(),30);
  assert.deepEqual(await page.locator("#sources span").allTextContents(),["34","33","1"]);
  await page.locator("#order").selectOption("old");
  const download = page.waitForEvent("download");
  await page.locator("#export").click();
  const file = await download;
  const text = await require("node:fs/promises").readFile(await file.path(),"utf8");
  assert.equal(text.split("실행 ID ").length-1, jobs.length);
  assert.ok(text.indexOf(last.id) < text.indexOf(jobs[0].id));
  await page.locator("#more").click();
  assert.equal(await page.locator("#items article").count(),34);
  await page.locator("#status").selectOption("failed");
  await page.locator("#group").selectOption("Study");
  await page.locator("#starred").check();
  await page.locator("#search").fill("alias");
  const links = page.locator("#items .note-head a");
  assert.equal(await links.getAttribute("href"),"/?run="+last.id);
  assert.match(await page.textContent("#items strong"), /LATE · P01116 · 별칭 일치 \(ALIAS\)/);
  await page.locator("#sources button[value=library]").click();
  assert.equal(await links.count(),0);
  await page.locator("#reset").click();
  await page.locator("#search").fill("panel a");
  assert.equal(await links.getAttribute("href"),"/library?run="+jobs[1].id);
  const report = page.waitForEvent("download");
  await page.locator("#export").click();
  const filtered = await require("node:fs/promises").readFile(await (await report).path(),"utf8");
  assert.match(filtered,/Panel A/);
  assert.doesNotMatch(filtered,/SMILES/);
  await page.locator("#search").fill("#"+jobs[0].id.slice(0,6));
  assert.equal(await links.count(),2);
  assert.deepEqual(errors, []);
});

test("A live completion and a new run appear during editing without replacing the draft or its revision", async t => {
  const {page, jobs, queue, responses, errors} = await fixture(t);
  const edited = jobs[0];
  edited.revision = 4;
  await page.goto(base+"/projects");
  const note = page.locator("article").filter({hasText:"#111111"});
  await note.locator("summary").click();
  await note.locator("textarea").fill("draft");
  Object.assign(edited,{status:"complete",report:"ready",revision:5,memo:"changed elsewhere"});
  jobs.unshift({...jobs[1],id:"f".repeat(32)});
  queue.items.shift();
  queue.items.push(jobs[0]);
  queue.revision = "completed";
  await page.evaluate(()=>evaluationQueue.refresh());
  await note.locator(".repeat-tools a").waitFor();
  assert.equal(await page.locator("#items article").count(),4);
  assert.deepEqual(await page.locator("#sources span").allTextContents(),["4","2","2"]);
  assert.equal(await note.locator("textarea").inputValue(),"draft");
  assert.equal(await note.locator(".note-head a").innerText(),"결과 보기");
  assert.equal(await page.locator("#export").isDisabled(),true);
  let write;
  responses.set("/api/projects/workbench/"+edited.id, route => {
    write = route.request().postDataJSON();
    return route.fulfill({status:409,json:{detail:"다른 창에서 수정했습니다."}});
  });
  await note.getByRole("button",{name:"저장", exact:true}).click();
  await note.getByText("다른 창에서 수정했습니다.").waitFor();
  assert.equal(write.revision,4);
  assert.equal(await note.locator("textarea").inputValue(),"draft");
  assert.deepEqual(errors, []);
});

test("Long panel names wrap without splitting the score, pocket number or status", async t => {
  const {page, jobs, queue, responses, errors} = await fixture(t);
  queue.items = [];
  const id = jobs[1].id, run = "/api/library/runs/" + id;
  const entry = {warnings:[], products:[], offer:{}, tox:{}};
  const items = [
    {...entry, cid:"one", name:"bisBenzimide H 33258 Trihydrochloride", status:"accepted",
      energy:-6.67, result_structure:"1m17", result_pocket:1512381},
    {...entry, cid:"two", name:"LongName".repeat(12), status:"excluded", energy:null}
  ];
  responses.set(run + "/results", route => route.fulfill({json:{items, count:items.length}}));
  responses.set(run + "/view/one", route => route.fulfill({status:404,json:{detail:"No pose"}}));
  await page.goto(base+"/library");
  await page.evaluate(async id => {
    showPane("analysis");
    job = id;
    lastRequest = {version:"test",pocket:1512381};
    document.getElementById("activeRun").hidden = document.getElementById("batchOutput").hidden = false;
    await results();
  },id);
  for (const width of [1280, 1024, 821, 768, 390, 320]) {
    await page.setViewportSize({width,height:860});
    const layout = await page.locator("#resultScroll").evaluate(box => {
      const [first,second] = box.querySelectorAll("tbody tr");
      const lines = (node, offset=0) => {
        const range = document.createRange();
        range.setStart(node,offset);
        range.setEnd(node,node.length);
        return range.getClientRects().length;
      };
      const site = first.cells[1].querySelector("small").firstChild;
      return {
        name:lines(first.querySelector("button").firstChild),
        score:lines(first.cells[1].firstChild),
        pocket:lines(site,site.data.indexOf("#")),
        status:lines(second.cells[2].firstChild),
        overflow:[box,...box.querySelectorAll("td,th,button,small")].some(el=>el.scrollWidth>el.clientWidth+1)
      };
    });
    if (width === 1280) assert.ok(layout.name >= 2 && layout.name <= 3);
    assert.equal(layout.score,1);
    assert.equal(layout.pocket,1);
    assert.equal(layout.status,1);
    assert.equal(layout.overflow,false,"Table content overflows at " + width);
  }
  await page.locator("#resultRows button").last().click();
  assert.equal(await page.locator("#resultRows [aria-pressed=true]").textContent(),items[1].name);
  assert.deepEqual(errors,[]);
});

test("An explicit run link wins over a stored submission and an old list hash", async t => {
  const {page,jobs,responses,errors} = await fixture(t);
  await page.goto(base+"/projects");
  await page.evaluate(id=>{
    sessionStorage.setItem("pd.library.pending", JSON.stringify({request_id:id,version:"0".repeat(16),accession:"P00533"}));
  },jobs[0].id);
  let writes=0;
  responses.set("/api/library/runs", route => {
    writes++;
    return route.fulfill({status:422,json:{detail:"unexpected submission"}});
  });
  responses.set("/api/library/runs/"+jobs[1].id,route=>route.fulfill({status:404,json:{detail:"지정한 실행이 없습니다."}}));
  await page.goto(base+"/library?run="+jobs[1].id+"#analysis");
  await page.locator("#batchDialog #runState").filter({hasText:"지정한 실행이 없습니다."}).waitFor();
  assert.equal(writes,0);
  assert.equal(await page.locator("#panelNav").isVisible(),false);
  assert.deepEqual(errors,[]);
});

test("Opening a finished workbench link only shows its own saved run, even with a pending submission in the tab", async t => {
  const {page, jobs, queue, responses, errors} = await fixture(t);
  const linked = jobs[2];
  queue.items = [];
  Object.assign(linked,{status:"no_match", name:"EGFR", step:"추천할 후보 없음", ligand_label:"SDF saved ligand"});
  let submissions=0, targetLookups=0;
  responses.set("/api/jobs",route=>{submissions++; return route.fulfill({status:400,json:{}});});
  responses.set("/api/proteins",route=>{targetLookups++; return route.fulfill({json:[]});});
  await page.goto(base+"/projects");
  await page.evaluate(job => sessionStorage.setItem("pocketdock.pending", JSON.stringify({
    data:{request_id:job.id},record:{...job,name:"old input",sid:"auto"}
  })),jobs[0]);
  await page.goto(base+"/?run="+linked.id+"#history");
  await page.getByText("EGFR · P00533 · SDF saved ligand",{exact:true}).waitFor();
  assert.ok(await page.locator("#workspace").isHidden());
  assert.equal(await page.locator("header nav [aria-current=page]").getAttribute("href"),"/projects");
  assert.ok(await page.locator(".back-to-records").isVisible());
  assert.equal(submissions,0);
  assert.equal(targetLookups,0);
  assert.deepEqual(errors,[]);
});

test("A single repeat reserves auto-exit before preview and releases on cancel or success", async t => {
  const {page, jobs, responses, registrations, errors} = await fixture(t);
  const holds = [];
  responses.set("/api/repeats/preview", route => {
    holds.push(registrations.size);
    return route.fulfill({json:{kind:"workbench",accession:"P00533",mode:"auto",exhaustiveness:4}});
  });
  responses.set("/api/repeats", route => {
    holds.push(registrations.size);
    return route.fulfill({json:jobs[0]});
  });
  await page.goto(base + "/projects");
  const start = page.locator("#items").getByText("같은 조건으로 실행").first();
  await start.click();
  await page.locator("#repeat[open]").waitFor();
  await page.click("#closeRepeat");
  await page.waitForFunction(() => !document.querySelector("#repeat").open);
  await start.click();
  await page.click("#repeatSubmit");
  await page.locator("#resolved a").waitFor();
  for (let i = 0; i < 40 && registrations.size; i++) await page.waitForTimeout(25);
  assert.deepEqual(holds, [1,1,1]);
  assert.equal(registrations.size, 0);
  assert.deepEqual(errors, []);
});

test("After a partial repeat only failed targets are editable and a submitted alias is skipped", async t => {
  const {page, jobs, responses, errors} = await fixture(t);
  const calls = [];
  responses.set("/api/repeats/preview", route =>
    route.fulfill({json:{kind:"workbench",accession:"P00533",mode:"auto",exhaustiveness:4}}));
  responses.set("/api/proteins", route => {
    const key = new URL(route.request().url()).searchParams.get("q");
    return route.fulfill({json:[{genes:key,acc:key === "EGFR" ? "P00533" : key}]});
  });
  responses.set("/api/repeats", route => {
    const data = route.request().postDataJSON();
    calls.push(data);
    return data.accession === "P01116" ? route.fulfill({status:409,json:{detail:"재시도"}}) :
      route.fulfill({json:jobs[0]});
  });
  await page.goto(base + "/projects");
  await page.locator("#items").getByText("표적 변경 · 일괄 실행").first().click();
  const area = page.locator("#targetList");
  await area.fill("P00533 P01116");
  await page.click("#repeatSubmit");
  await page.click("#repeatSubmit");
  await page.locator("#resolved .warning").waitFor();
  assert.equal(await area.inputValue(),"P01116");
  assert.equal(await area.isEditable(),true);
  await area.fill("EGFR O60885");
  assert.equal(await page.locator("#resolved a").count(),1);
  await page.click("#repeatSubmit");
  await page.click("#repeatSubmit");
  await page.locator("#resolved a").nth(1).waitFor();
  assert.deepEqual(calls.map(x=>x.accession), ["P00533","P01116","O60885"]);
  assert.equal(new Set(calls.map(x=>x.request_id)).size,1);
  assert.deepEqual(errors,[]);
});

test("Startup and calculation use distinct states while the next panel waits", async t => {
  const {page, jobs, queue, errors} = await fixture(t);
  const active = jobs[2];
  Object.assign(active, {status:"running", running:true, starting:true, startup_seconds:24,
    startup_limit:90, step:"계산 도구 시작 지연", cpu:6});
  queue.items = [active, jobs[1]];
  await page.goto(base + "/?run=" + active.id);
  const panel = page.locator("#progressPanel");
  const row = panel.locator(".eval-item").first();
  await row.waitFor();
  assert.equal(await row.locator(".eval-rank").textContent(), "준비 중");
  assert.match(await row.innerText(), /준비 24초/);
  assert.doesNotMatch(await row.innerText(), /실행 대기|계산 중|CPU 6개/);
  assert.match(await panel.locator(".eval-summary").innerText(), /준비 중 1건 · 대기 1건/);
  // The queue and the selected job load independently after reopening a tab.
  await panel.locator("#progressStep").getByText(/90초/).waitFor();
  assert.match(await panel.locator("#progressStep").innerText(), /90초/);
  assert.equal(await panel.locator(".eval-item").nth(1).locator(".eval-cancel").count(), 1);
  Object.assign(active, {starting:false, step:"도킹 중", phase:"dock"});
  await page.evaluate(() => document.dispatchEvent(new Event("settingschange")));
  await row.locator(".eval-rank").getByText("계산 중").waitFor();
  await panel.locator("#progressStep").getByText("도킹 중").waitFor();
  assert.match(await row.innerText(), /CPU 6개/);
  assert.deepEqual(errors, []);
});

async function panelProgress(t) {
  const ctx = await fixture(t);
  const {queue, jobs, page, responses} = ctx;
  const active = {...jobs[1], status:"running", running:true, active_ticket:jobs[1].ticket,
    step:"Example · Vina 도킹 중", vina_percent:42, target:150, processed:41,
    accepted:36, excluded:4, failed:1, seconds:4870};
  const next = {...jobs[0], kind:"library", gene:"BRD4", acc:"O60885", target:10,
    step:"앞선 작업 대기", processed:0, accepted:0, excluded:0, failed:0};
  queue.items = [active, next, jobs[2]];
  for (const item of [active, next]) {
    const path = "/api/library/runs/" + item.id;
    responses.set(path, route => route.fulfill({json:{...item,total:item.target,created:item.date / 1000,
      request:{accession:item.acc,category:"drug",profile:"standard",strategy:"full"}}}));
    responses.set(path+"/results", route => route.fulfill({json:{items:[],count:0}}));
  }
  await page.goto(base+"/library?run="+active.id);
  const dialog = page.locator("#batchDialog");
  const toggle = dialog.locator("button.eval-link");
  await toggle.waitFor();
  return {...ctx, active, next, dialog, toggle, details:dialog.locator("#batchMonitor")};
}

test("Panel progress stays compact until selected and preserves the disclosure across polling", async t => {
  const {page,queue,active,dialog,toggle,details,errors} = await panelProgress(t);
  assert.equal(await details.isVisible(),false);
  assert.equal(await toggle.getAttribute("aria-expanded"),"false");
  assert.match(await toggle.innerText(),/27.3% · 41\/150종 · 약 1시간 22분 남음/);
  assert.doesNotMatch(await dialog.innerText(),/Vina 도킹 중/);
  await dialog.locator("#pauseBatch").click();
  assert.equal(await dialog.locator("#pauseConfirm").isVisible(),true);
  await dialog.locator("#keepDocking").click();
  assert.equal(await details.isVisible(),false);
  await toggle.press("Enter");
  assert.equal(await details.isVisible(),true);
  assert.equal(await toggle.getAttribute("aria-expanded"),"true");
  // A separate queue poll can be one compound ahead of the detailed run.
  queue.items[0] = {...active,processed:42};
  await page.evaluate(()=>evaluationQueue.refresh());
  assert.doesNotMatch(await toggle.innerText(),/42\/150종/);
  assert.equal(await dialog.locator(".is-selected .eval-progress").isVisible(),false);
  assert.match(await details.innerText(),/41종 처리/);
  active.processed = 42;
  await page.evaluate(async()=>{await poll(); await evaluationQueue.refresh();});
  assert.match(await details.innerText(),/42종 처리/);
  assert.equal(await details.locator("#vinaValue").innerText(),"42%");
  await details.locator("[data-close-details]").click();
  assert.equal(await toggle.evaluate(n=>n===document.activeElement),true);
  assert.match(await toggle.innerText(),/42\/150종/);
  assert.equal(await dialog.locator(".is-selected .eval-progress").isVisible(),true);
  await page.evaluate(()=>evaluationQueue.refresh());
  assert.equal(await details.isVisible(),false);
  await dialog.locator("#batchResults").click();
  await page.locator("#openQueue").click();
  await page.locator("#queueDialog .is-selected .eval-link").click();
  await details.waitFor();
  assert.equal(await page.locator("#queueDialog").isVisible(),false);
  await toggle.click();
  assert.equal(await details.isVisible(),false);
  assert.deepEqual(errors,[]);
});

test("Selecting another panel opens only that panel's details, even in a mixed queue", async t => {
  const {page,queue,next,dialog,details,toggle,errors} = await panelProgress(t);
  await dialog.locator(".eval-item").nth(1).locator(".eval-link").click();
  await details.locator("#runState").filter({hasText:next.step}).waitFor();
  assert.equal(new URL(page.url()).searchParams.get("run"),next.id);
  assert.match(await toggle.innerText(),/BRD4/);
  assert.doesNotMatch(await details.innerText(),/Example/);
  await toggle.press("Space");
  assert.equal(await details.isVisible(),false);
  await page.setViewportSize({width:390,height:820});
  queue.items.shift();
  Object.assign(next,{running:true, status:"running", step:"도킹 준비", active_ticket:next.ticket});
  await page.evaluate(async()=>{await poll();await evaluationQueue.refresh();});
  assert.equal(await details.isVisible(),false);
  assert.equal(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth),true);
  assert.equal(await dialog.locator(".is-selected .eval-cancel").count(),0);
  assert.deepEqual(errors,[]);
});

test("A missing queue or failed run cannot hide the panel status", async t => {
  const {page,queue,active,details,responses,errors} = await panelProgress(t);
  responses.set("/api/queue",route=>route.fulfill({status:503,body:"offline"}));
  await page.evaluate(()=>evaluationQueue.refresh());
  assert.equal(await details.isVisible(),true);
  responses.delete("/api/queue");
  await page.evaluate(()=>evaluationQueue.refresh());
  assert.equal(await details.isVisible(),false);
  Object.assign(active,{status:"failed", step:"계산 도구 시작 지연"});
  queue.items.shift();
  await page.evaluate(async()=>{await poll();await evaluationQueue.refresh();});
  assert.match(await details.innerText(),/계산 도구 시작 지연/);
  assert.equal(await page.locator("#resumeBatch").isVisible(),true);
  assert.deepEqual(errors,[]);
});

const overlappingSymbols = [
  {genes:"SPP1 BNSP OPN", symbol:"SPP1", acc:"P10451", protein:"Osteopontin",
    match:"symbol", available:false, auto_select:false},
  {genes:"SGPP1 SPP1", symbol:"SGPP1", acc:"Q9BX95", protein:"Sphingosine-1-phosphate phosphatase 1",
    match:"alias", available:true, auto_select:false},
];
test("An unavailable primary gene never selects another protein via Enter, panel or repeat", async t => {
  const {page, responses, errors} = await fixture(t);
  const calls = [];
  page.on("request", request => {
    if (/Q9BX95|P10451/.test(request.url()) || request.method() === "POST") calls.push(request.url());
  });
  responses.set("/api/proteins", route => route.fulfill({json:
    new URL(route.request().url()).searchParams.get("q") === "SPP1" ? overlappingSymbols : []}));
  await page.goto(base + "/");
  await page.fill("#search", "SPP1");
  await page.locator("#matches .targetUnavailable").waitFor();
  assert.ok(await page.locator("#matches button").first().isDisabled());
  assert.match(await page.innerText("#matches"), /SGPP1 · Q9BX95.*별칭 일치/);
  await page.press("#search","Enter");
  assert.ok(await page.locator("#launch").isDisabled());
  assert.match(await page.innerText("#targetNote"), /SPP1 · P10451/);
  assert.deepEqual(calls,[]);
  responses.set("/api/coverage/Q9BX95", route => route.fulfill({json:{structures:1,pockets:3}}));
  const coverage = page.waitForResponse(r=>r.url().includes("coverage/Q9BX95"));
  await page.locator("#matches button").last().click();
  await coverage;
  assert.equal(await page.inputValue("#search"),"SGPP1");
  assert.match(await page.innerText("#targetNote"),/SGPP1 · Q9BX95.*P10451.*다른 단백질/);
  calls.length = 0;
  await page.goto(base + "/library");
  await page.evaluate(async () => {
    document.querySelector("#preset").value = "";
    document.querySelector("#customTarget").hidden = false;
    document.querySelector("#libProtein").value = "SPP1";
    await lookupTarget(0);
  });
  assert.equal(await page.inputValue("#targetHits"),"");
  assert.ok(await page.locator('#targetHits option[value="P10451"]').isDisabled());
  assert.match(await page.innerText("#targetMessage"),/Osteopontin.*SGPP1.*다른 단백질/);
  assert.ok(await page.locator("#libLaunch").isDisabled());
  assert.deepEqual(calls,[]);
  await page.evaluate(() => {
    document.querySelector("#siteMode").value = "auto";
    const choice = document.querySelector("#targetHits");
    choice.value = "Q9BX95";
    choice.dispatchEvent(new Event("change"));
  });
  assert.match(await page.innerText("#targetMessage"),/별칭으로 선택한 표적.*SGPP1 · Q9BX95/);
  assert.match(await page.innerText("#targetMessage"),/P10451.*다른 단백질/);
  await page.goto(base + "/projects");
  assert.match(await page.evaluate(() => targets("SPP1").catch(e => e.message)), /P10451.*구조/);
  assert.deepEqual(errors,[]);
});

test("A late response for an exact accession cannot replace a subsequent ambiguous search", async t => {
  const {page, responses, errors} = await fixture(t);
  let release;
  const delayed = new Promise(resolve => { release = resolve; });
  responses.set("/api/proteins", async route => {
    const q = new URL(route.request().url()).searchParams.get("q");
    if (q === "Q9BX95") {
      await delayed;
      return route.fulfill({json:[{...overlappingSymbols[1],match:"accession",auto_select:true}]});
    }
    return route.fulfill({json:q === "SPP1" ? overlappingSymbols : []});
  });
  await page.goto(base + "/library");
  await page.evaluate(() => {
    document.querySelector("#preset").value = "";
    document.querySelector("#libProtein").value = "Q9BX95";
    window.delayedTarget = lookupTarget(0);
    document.querySelector("#libProtein").value = "SPP1";
    return lookupTarget(0);
  });
  release();
  await page.evaluate(() => window.delayedTarget);
  assert.equal(await page.inputValue("#targetHits"), "");
  assert.match(await page.textContent("#targetMessage"), /Osteopontin/);
  assert.deepEqual(errors,[]);
});

test("A failed or superseded filter cannot display an earlier compound or pose", async t => {
  const {page, jobs, queue, responses, errors} = await fixture(t);
  queue.items = [];
  const id = jobs[1].id, path = "/api/library/runs/" + id + "/results";
  const row = {cid:"old",name:"Previous compound",status:"excluded",warnings:[],products:[],offer:{},tox:{}};
  responses.set(path, route => route.fulfill({json:{items:[row], count:1}}));
  await page.goto(base + "/library");
  await page.evaluate(async id => {
    showPane("analysis");
    job = id;
    lastRequest = {version:"test",pocket:11};
    document.getElementById("activeRun").hidden = document.getElementById("batchOutput").hidden = false;
    await results();
  }, id);
  await page.locator("#resultRows button").click();
  assert.equal(await page.textContent("#libPoseNote"),row.name);
  let release;
  const slow = new Promise(resolve => { release = resolve; });
  responses.set(path, async route => {
    if (route.request().url().includes("tier=review")) await slow;
    return route.fulfill({status:409,json:{detail:"저장된 포즈와 점수가 일치하지 않습니다."}});
  });
  await page.selectOption("#resultScope", "review");
  assert.equal(await page.locator("#resultRows tr").count(),0);
  assert.equal(await page.textContent("#libPoseNote"),"");
  assert.equal(await page.isVisible("#resultFacts"),false);
  await page.selectOption("#resultScope","matched");
  await page.locator("#resultPage button").waitFor();
  responses.set(path, route => route.fulfill({json:{items:[{...row,cid:"new",name:"New compound"}],count:1}}));
  await page.locator("#resultPage button").click();
  await page.locator('#resultRows [data-cid="new"]').waitFor();
  const oldResponse = page.waitForResponse(r=>r.url().includes("tier=review"));
  release();
  await oldResponse;
  assert.equal(await page.textContent("#resultRows button"),"New compound");
  assert.deepEqual(errors,[]);
});

test("v4 route and held-grade browsing preserve the selected panel", async t => {
  const {page, responses, errors} = await fixture(t);
  const version = "b".repeat(16);
  const queries = [];
  responses.set("/api/library/build-status", route => route.fulfill({json:{stage:"ready", version}}));
  responses.set("/api/library/catalog", route => route.fulfill({json:{
    version, compounds:6814, filter_version:4,
    categories:{drug:"Drug-like",dermal:"피부 후보 탐색"}, profiles:{loose:"느슨",standard:"표준"},
    routes:{systemic:"전신·경구",dermal:"피부 국소"}, grades:{A:"우선 후보",D:"고위험 예측"},
    models:{version:"v4", model:"RF+HGB", endpoints:{}, high:.8, domain:.3},
  }}));
  responses.set("/api/library/panel", route => {
    const params = new URL(route.request().url()).searchParams;
    queries.push(params);
    return route.fulfill({json:{
      total:6814,eligible:5500,panel:Math.min(5500,+params.get("size")),panel_scaffolds:250,
      groups:[1], reasons:{}, unknown:30, route:params.get("route"), filter_description:params.get("route"),
      panel_grades:{A:10}, held_count:3, stale_count:0, matches:0, items:[],
    }});
  });
  await page.goto(base + "/library");
  await page.locator("#gradeCounts span").first().waitFor();
  assert.equal(await page.inputValue("#profile"), "standard");
  await page.selectOption("#category", "dermal");
  await page.waitForFunction(() => document.querySelector("#thresholds").textContent === "dermal");
  assert.equal(await page.inputValue("#route"), "dermal");
  await page.selectOption("#size", {label:"적격 후보 전체"});
  await page.waitForFunction(() => document.querySelector("#panelCount").textContent.replace(/,/g,"") === "5500종");
  await page.locator('[data-pane="members"]').click();
  await page.selectOption("#membership", "held");
  const response = page.waitForResponse(r => r.url().includes("grade=D"));
  await page.selectOption("#toxFilter", "D");
  await response;
  const query = queries.at(-1);
  assert.equal(query.get("route"), "dermal");
  assert.equal(query.get("held"), "true");
  assert.equal(query.get("excluded"), "true");
  assert.equal(query.get("size"), "6814");
  assert.deepEqual(errors, []);
});

test("Parallel panel shows individual progress only inside the expanded queue", async t => {
  const {page,active,dialog,toggle,details,errors} = await panelProgress(t);
  Object.assign(active,{step:"화합물 2종 동시 처리 중",elapsed_seconds:130,execution:{workers:2,budget:5,threads:2},
    active_compounds:[{name:"A <test>",cid:"a",phase:"Vina 도킹 중",vina_percent:42},
                      {name:"B",cid:"b",phase:"구조 준비",vina_percent:null}]});
  await page.evaluate(async()=>{await poll(); await evaluationQueue.refresh();});
  assert.equal(await dialog.locator("#parallelDetails").isVisible(),false);
  await toggle.click();
  assert.match(await details.locator("#elapsed").innerText(),/2분/);
  const list = details.locator("#activeCompounds");
  assert.equal(await list.locator("li").count(),2);
  assert.match(await list.innerText(),/A <test>/);
  assert.match(await list.innerText(),/Vina 42%/);
  assert.equal(await list.locator("progress:not([value])").count(),1);
  await dialog.locator("#pauseBatch").click();
  assert.match(await dialog.locator("#pauseExplanation").innerText(),/2종/);
  await dialog.locator("#keepDocking").click();
  active.active_compounds = [];
  await page.evaluate(()=>poll());
  assert.equal(await list.locator("li").count(),0);
  assert.deepEqual(errors,[]);
});

test("Preferences default to auto for existing users and persist serial mode", async t => {
  const {page,responses,errors} = await fixture(t);
  let preferences = {cpu_percent:50,mode:"normal",start:"22:00",end:"07:00",auto_exit:false,auto_report:true};
  responses.set("/api/settings",route=>{
    if (route.request().method()==="PUT") preferences = route.request().postDataJSON();
    return route.fulfill({json:{available:10,preferences}});
  });
  await page.goto(base+"/projects");
  await page.locator(".settings-trigger").click();
  const select = page.locator("#panelMode");
  await select.waitFor();
  assert.equal(await select.inputValue(),"auto");
  await select.selectOption("serial");
  await page.getByRole("button",{name:"설정 저장"}).click();
  await select.waitFor({state:"hidden"});
  assert.equal(preferences.cpu_percent,50);
  assert.equal(preferences.panel_mode,"serial");
  await page.locator(".settings-trigger").click();
  await select.waitFor();
  assert.equal(await select.inputValue(),"serial");
  assert.deepEqual(errors,[]);
});

test("A completed panel can retry just the failures and cannot advertise 100% while retrying", async t => {
  const {page,active,queue,responses,dialog,errors} = await panelProgress(t);
  Object.assign(active,{status:"complete", running:false, processed:150, accepted:145, can_retry:true,
    activity:{endpoint:"Ki (nM)",paired:30,active:9,inactive:21,reason:"mixed_sites",ef5:null}});
  queue.items.shift();
  await page.evaluate(async()=>{await poll();await evaluationQueue.refresh();});
  assert.match(await page.locator("#validation").textContent(),/구조나 포켓이 달라/);
  if (await dialog.isVisible()) await dialog.locator("#foldBatch").click();
  const retry = page.locator("#runHeading #bannerResume");
  await retry.waitFor({timeout:3000});
  assert.match(await retry.innerText(),/실패한 1종/);
  let requests = 0;
  responses.set("/api/library/runs/"+active.id+"/resume", route=>{
    requests++;
    Object.assign(active,{status:"running",can_retry:false,retrying:true,activity:{},running:true});
    return route.fulfill({json:{id:active.id}});
  });
  await retry.click();
  await page.waitForFunction(()=>document.getElementById("panelPercent").textContent==="재시도 중", null,{timeout:3000});
  assert.equal(requests,1);
  assert.equal(await page.locator("#batchProgress").getAttribute("value"),null);
  assert.equal(await page.locator("#validation").textContent(),"");
  assert.deepEqual(errors,[]);
});
