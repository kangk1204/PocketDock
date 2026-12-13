// Standalone rendering and input identity checks. No server or research data required.
const { test, before, after } = require("node:test");
const assert = require("node:assert/strict");
const { chromium } = require("playwright-core");
const path = require("node:path");
let browser;
before(async () => { browser = await chromium.launch({channel:"chrome"}); });
after(async () => { await browser?.close(); });
async function inspect(t) {
  const page = await browser.newPage({viewport:{width:340,height:680}});
  t.after(() => page.close());
  await page.setContent('<section id="context"></section>');
  await page.addScriptTag({path:path.resolve("static/receptor-context.js")});
  await page.addStyleTag({path:path.resolve("static/receptor-context.css")});
  await page.evaluate(() => {
    window.calls = [];
    const component = {name:"LIG",chain:"A",resi:4,icode:"Z",label:"기준 리간드",
      category:"reference",atoms:[0],distance_A:1.25,pocket_A:2,overlap:true};
    window.show = (rows, status="evaluated") => ReceptorContext.mount(
      document.querySelector("#context"),{status,summary:"기준 리간드 1개 겹침",components:rows},
      "HETATM    1\nATOM      2\nHETATM    3", (...args) => window.calls.push(args));
    window.show([component,{...component,chain:"B",label:"주변 리간드 후보",category:"ligand",atoms:[1]}]);
  });
  return page;
}
test("Only the selected copy is focused and a new pose removes prior layers", async t => {
  const page = await inspect(t);
  assert.deepEqual(await page.locator('[aria-pressed=true]').allTextContents(), ["도킹 화합물"]);
  await page.locator("summary").click();
  await page.locator(".rc-components button").last().click();
  const [call] = await page.evaluate(() => window.calls);
  assert.equal(call[0],"ligand");
  assert.deepEqual(call[2],["HETATM    3"]);
  assert.deepEqual(call[4],["HETATM    3"]);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.evaluate(() => window.show([], "unknown"));
  assert.equal(await page.locator("button").count(),0);
  assert.match(await page.locator("#context").textContent(), /미평가/);
});
test("Missing coordinates never turn a layer on", async t => {
  const page = await inspect(t);
  await page.evaluate(() => window.show([{category:"water",name:"HOH",label:"물",chain:"B",
    resi:12,icode:"",atoms:[5],distance_A:1.5,pocket_A:2,overlap:true}]));
  const button = page.locator('[data-layer=water]');
  await button.click();
  assert.equal(await button.getAttribute("aria-pressed"),"false");
  assert.match(await page.locator('[role=status]').textContent(), /표시하지 못했습니다/);
  assert.deepEqual(await page.evaluate(()=>window.calls),[]);
});

test("An offline report never substitutes a comparison for a missing representative", async t => {
  const page = await browser.newPage();
  t.after(() => page.close());
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.setContent(await require("node:fs/promises").readFile("static/report.html","utf8"));
  await page.evaluate(() => {
    const payload = document.createElement("script");
    payload.type = "application/json";
    payload.id = "data";
    payload.textContent = JSON.stringify({
      request:{accession:"P00533",strategy:"full"}, states:{accepted:"통과"},
      rows:[{cid:"id", name:"Example", energy:-4, status:"accepted", warnings:[], products:[],
             stereo:{}, offer:{}, metrics:{}, views:[
               {id:3, winner:false, energy:-3, sid:"abc1", sdf:"other", site:"site"},
               {id:4, winner:true, energy:-4, sid:"abc2", error:"좌표 확인 필요"}
             ]}], sites:{site:{protein:"key",selection:[]}}, proteins:{key:"protein"}
    });
    document.body.append(payload);
    window.calls = [];
    window.drawLibraryPose = async view => window.calls.push(view.pocket_id);
    window.setPoseVisible = () => {};
    for (const key of ["propertyText","toxText","stereoText","auditText","identityText","poseText"])
      window[key] = () => "";
  });
  await page.addScriptTag({path:path.resolve("static/report.js")});
  assert.deepEqual(errors,[]);
  assert.equal(await page.inputValue("#sites"), "4");
  assert.equal(await page.textContent("#notice"), "좌표 확인 필요");
  assert.deepEqual(await page.evaluate(() => window.calls),[]);
  await page.selectOption("#sites","3");
  assert.deepEqual(await page.evaluate(() => window.calls),[3]);
  assert.deepEqual(errors,[]);
});
