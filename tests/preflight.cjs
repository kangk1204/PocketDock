const {test,before,after} = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require("playwright-core");
const base = "http://127.0.0.1:18335";
let browser;
before(async () => { browser = await chromium.launch({channel:"chrome"}); });
after(async () => { await browser.close(); });
const identity = {symbol:"DSG1", protein:"Desmoglein-1", accession:"Q02413"};
const summary = {...identity, structures:1, kinds:["AF2"], pockets:14, passed:0, excluded:14,
  reasons:[{reason:"score",count:9},{reason:"pLDDT",count:5}]};
async function fixture(t) {
  const page = await browser.newPage({viewport:{width:1280,height:720}});
  t.after(()=>page.close());
  page.setDefaultTimeout(5000);
  const errors = [], calls = [], routes = new Map();
  page.on("pageerror",e=>errors.push(e.message));
  await page.routeWebSocket(/\/api\/tabs/,()=>{});
  await page.route("**/*",r=>{
    const u = new URL(r.request().url()), p = u.pathname;
    const file = {"/":"index.html","/library":"library.html"}[p];
    if (file || p.startsWith("/static/")) return r.fulfill({path:path.join(__dirname,"../static",file||p.slice(8))});
    calls.push(p);
    if (routes.has(p)) return routes.get(p)(r,u);
    const json = {
      "/api/queue":{items:[],capacity:100,preferences:{}},
      "/api/proteins":u.searchParams.get("q")==="DSG1"?[{...identity,acc:"Q02413",available:true,auto_select:true}]:[],
      "/api/coverage/Q02413":summary,
      "/api/smiles-preview":{svg:'<svg xmlns="http://www.w3.org/2000/svg"/>',atoms:14,smiles:"caffeine"},
      "/api/library/build-status":{stage:"unavailable"}
    }[p] || [];
    return r.fulfill({json});
  });
  return {page,errors,calls,routes};
}
test("Zero eligible sites stop automatic jobs and coordinate requests until a specific row is opened",async t=>{
  const {page,calls,errors,routes}=await fixture(t);
  const row={accession:"Q02413",kind:"AF2",sid:"Q02413",id:17,residue_count:9,reason:"score",method:"test",confidence:77};
  routes.set("/api/preflight/Q02413",(r,u)=>r.fulfill({json:{accession:"Q02413",items:[row],matches:1}}));
  await page.goto(base);
  await page.fill("#search","DSG1");
  await page.click("#matches button");
  await page.click("#example");
  await page.waitForSelector("#inputPreview");
  await page.waitForSelector("#scopeSummary details[open]");
  assert.ok(await page.isDisabled("#launch"));
  const box=await page.locator("#launch").boundingBox();
  assert.ok(box.y+box.height<=720);
  await page.locator("#scopeSummary details button").first().click();
  await page.waitForSelector(".pf-scroll tbody tr");
  assert.match(await page.getAttribute('[data-pf=csv]',"href"),/exclusion=score.*download=true/);
  assert.ok(!calls.some(p=>/api\/(review|structure|jobs)/.test(p)));
  await page.locator(".pf-scroll tbody tr").click();
  await page.getByText(/좌표를 확인하지 못했습니다/).waitFor();
  assert.equal(await page.locator("[data-pf=actions] button").count(),0);
  await page.keyboard.press("Escape");
  await page.setViewportSize({width:390,height:844});
  await page.waitForSelector("#compactScope .pf-counts");
  assert.ok(await page.evaluate(()=>document.body.scrollWidth<=390));
  await page.locator("#advanced summary").click();
  await page.selectOption("#runMode","all");
  await page.waitForSelector("#scopeSummary details[open]");
  assert.ok(await page.isDisabled("#launch"));
  assert.deepEqual(errors,[]);
});
test("Every Library mode stops on a zero-pass target before a recommendation or estimate",async t=>{
  const {page,calls,errors}=await fixture(t);
  await page.goto(base+"/library");
  for(const mode of ["smart","auto","single"]){
    await page.evaluate(async mode=>{
      document.getElementById("preset").value="";
      document.getElementById("libProtein").value="DSG1";
      document.getElementById("siteMode").value=mode;
      await lookupTarget(0);
    },mode);
    assert.match(await page.textContent("#scopeSummary"),/사전 통과0개/);
    assert.ok(await page.isDisabled("#libLaunch"));
  }
  assert.ok(!calls.some(p=>/recommended\/Q02413|structures\/Q02413|library\/estimate/.test(p)));
  assert.deepEqual(errors,[]);
});
test("A late preflight cannot enable a different protein",async t=>{
  const {page,routes,errors}=await fixture(t);
  let release;
  const slow = new Promise(resolve=>{release=resolve;});
  routes.set("/api/coverage/Q02413",async r=>{
    await slow;
    await r.fulfill({json:{...summary,passed:14,excluded:0,reasons:[]}});
  });
  await page.goto(base);
  const request=page.waitForRequest(r=>r.url().includes("coverage/Q02413"));
  await page.fill("#search","DSG1");
  await page.click("#matches button");
  await request;
  await page.fill("#search","SPP1");
  const done=page.waitForResponse(r=>r.url().includes("coverage/Q02413"));
  release();
  await (await done).finished();
  assert.ok(await page.isDisabled("#launch"));
  assert.equal(await page.locator(".pf-counts").count(),0);
  assert.deepEqual(errors,[]);
});

test("Offline report keeps the last selected candidate, clears missing values and resizes",async t=>{
  const fs = require("node:fs");
  const local = name=>path.join(__dirname,"../static",name);
  const {page,errors}=await fixture(t);
  await page.setContent(fs.readFileSync(local("workbench-report.html"),"utf8"));
  await page.addStyleTag({path:local("result-split.css")});
  await page.addScriptTag({path:local("result-split.js")});
  await page.evaluate(()=>{
    const data = document.createElement("script");
    data.id="data";
    data.type="application/json";
    const best = {sid:"AAA",pocket_id:11,accession:"O60885",energy:-6,winner:true};
    data.textContent=JSON.stringify({facts:[],view:best,compound:"Ligand X",energies:[-6],
      interactions:{residues:[1,2,3],clash_pairs:0}, candidates:[best,
        {sid:"BBB",pocket_id:22,energy:-5,interactions:{residues:[1],clash_pairs:2}},
        {sid:"CCC",pocket_id:33,energy:-4,error:"좌표 미기록"}]});
    document.body.append(data);
    window.setPoseVisible=on=>{document.getElementById("libraryViewer").hidden=!on;};
    window.drawLibraryPose=async(item,acc,current)=>{
      if(item.winner) await new Promise(resolve=>{window.resolveFirst=resolve;});
      if(current()) document.getElementById("libraryViewer").textContent=String(item.pocket_id);
    };
  });
  await page.addScriptTag({path:local("workbench-report.js")});
  await page.locator("#choices button").nth(1).click();
  await page.evaluate(()=>window.resolveFirst());
  assert.equal(await page.textContent("#libraryViewer"),"22");
  assert.equal(await page.textContent("#compound"),"Ligand X");
  assert.match(await page.textContent("#picked"),/BBB.*#22.*-5.00/);
  assert.match(await page.textContent("#contacts"),/1개.*2쌍/);
  await page.locator("#choices button").last().click();
  assert.equal(await page.textContent("#notice"),"좌표 미기록");
  assert.match(await page.textContent("#contacts"),/미기록/);
  assert.ok(await page.isHidden("#libraryViewer"));
  const divider = page.getByRole("separator");
  for (const [key,expected] of [["Home","35"],["ArrowRight","37"],["End","60"],["Enter","45"]]){
    await divider.press(key);
    assert.equal(await divider.getAttribute("aria-valuenow"),expected);
  }
  await page.setViewportSize({width:390,height:844});
  assert.ok(await divider.isHidden());
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  assert.deepEqual(errors,[]);
});

test("Full-panel runs ignore unused sample size and estimates never survive a failed change", async t => {
  const {page, routes, errors} = await fixture(t);
  const bodies = [];
  routes.set("/api/library/estimate", r => {
    const body = r.request().postDataJSON();
    bodies.push(body);
    if (body.exhaustiveness === 9) return r.fulfill({status: 422, json: {detail: "다시 확인하세요."}});
    return r.fulfill({json:{total: 500, attempts: body.budget}});
  });
  await page.goto(base + "/library");
  await page.evaluate(async () => {
    panelCount = 500;
    panelScope = {accession: accession(), passed: 1};
    $("siteMode").value = "auto";
    $("strategy").value = "diverse";
    $("budget").value = "1.5";
    await estimate();
  });
  assert.equal(bodies.length, 0);
  assert.match(await page.textContent("#estimate"), /정수/);
  await page.evaluate(async () => {
    $("budget").value = "";
    $("strategy").value = "full";
    await estimate();
  });
  assert.equal(bodies.at(-1).budget, 500);
  assert.ok(await page.isEnabled("#libLaunch"));
  await page.evaluate(async () => { $("intensity").value = "9"; await estimate(); });
  assert.ok(await page.isDisabled("#libLaunch"));
  assert.doesNotMatch(await page.textContent("#estimate"), /500종/);
  assert.match(await page.textContent("#estimate"), /다시 확인/);
  assert.deepEqual(errors, []);
});
