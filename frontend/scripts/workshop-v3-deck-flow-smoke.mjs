import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import {join} from "node:path";
import {chromium} from "playwright-core";

const base = new URL(process.env.STEAMER_V3_SMOKE_URL);
assert.equal(base.hostname, "127.0.0.1");
assert.equal(base.protocol, "http:");
const data = process.env.STEAMER_V3_SMOKE_DATA;
const token = (await readFile(join(data, "author.token"), "utf8")).trim();
const endpoint = new URL("/api/offline/workshop/v3/", base);
const output = process.env.STEAMER_FLOW_SCREENSHOTS;
const cdp = process.env.STEAMER_V3_SMOKE_WEBVIEW;
if (cdp) assert.equal(new URL(cdp).hostname, "127.0.0.1");
const browser = cdp ? await chromium.connectOverCDP(cdp) : await chromium.launch({channel:"msedge"});
const api = async (route, body) => {
  const res = await fetch(new URL(route, endpoint), {method: body ? "POST" : "GET",
    headers: {Authorization:"Bearer "+token, "Content-Type":"application/json"}, body: body && JSON.stringify(body)});
  assert.ok(res.ok, await res.clone().text());
  return res.json();
};
try {
  const page = cdp ? browser.contexts()[0].pages().find(tab => tab.url().includes("tauri.localhost"))
    : await browser.newPage({viewport:{width:1280,height:800}});
  assert.ok(page);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  if (cdp) {
    // Keep every test request on the explicitly chosen disposable engine.
    await page.route("http://127.0.0.1:8000/api/**", async route => {
      const target = new URL(new URL(route.request().url()).pathname, base);
      const response = await route.fetch({url:target.href});
      await route.fulfill({response});
    });
    await page.reload();
  } else await page.goto(base.href);
  const host = new URL(page.url()).origin;
  async function open(id, name) {
    await page.evaluate(fragment => {window.location.hash=fragment;}, "v3/catalog?deck="+id+"&version=1");
    await page.locator("article").getByText("版本 1 · "+id,{exact:true}).waitFor();
    await page.locator("article").getByRole("heading", {name,exact:true}).waitFor();
    const opener = page.getByRole("button",{name:"查看接線與效果"});
    await opener.click();
    const dialog = page.getByRole("dialog");
    await dialog.locator(".flow-node").first().waitFor();
    return dialog;
  }
  async function dismiss() {
    await page.keyboard.press("Escape");
    await page.getByRole("dialog").waitFor({state:"hidden"});
    assert.ok(await page.getByRole("button",{name:"查看接線與效果"}).evaluate(el=>el===document.activeElement));
  }
  let dialog = await open("bubble","泡泡出場");
  assert.equal(await dialog.locator(".flow-wire text").textContent(),"持倉清單");
  assert.equal(await dialog.locator(".flow-effects li").count(),2);
  assert.match(await dialog.locator(".flow-effects").innerText(),/淨獲利達 2%/);
  assert.ok(!(await dialog.innerText()).includes("AccountPositionView"));
  if(output) await dialog.screenshot({path:join(output,cdp?"native-bubble.png":"bubble.png")});
  await dialog.getByText("技術資料與驗證紀錄").click();
  assert.match(await dialog.locator("pre").innerText(),/"positions"/);
  await dismiss();
  const {decks} = await api("catalog");
  const original = decks.find(d=>d.deck.id==="bubble").deck;
  const id = "flow-smoke-"+Date.now();
  const branch = {...original,id,name:"持倉檢查與限時出場",
    cards:[{id:"clock",card:"timed",values:{minute:"23"}},...original.cards,
      {id:"other",card:"inventory",values:{}}],
    connections:[...original.connections,{from:{card:"inventory",port:"positions"},to:{card:"clock",port:"positions"}}],
    presentation:{summary:"依同一份持倉清單檢查兩種出場條件。",notes:{clock:"限時檢查按這個組合的設定執行。"}}};
  await api("proposals",branch);
  // The catalog refreshes in the open workbench after publication.
  dialog = await open(id,branch.name);
  assert.equal(await dialog.locator(".flow-node").count(),4);
  assert.equal(await dialog.locator(".flow-wire").count(),2);
  assert.equal(await dialog.locator(".flow-author-summary").innerText(),"組合說明"+branch.presentation.summary);
  assert.match(await dialog.locator(".flow-note").innerText(),/限時檢查/);
  assert.match(await dialog.locator("svg desc").textContent(),/帳戶庫存核對 · 1將持倉清單交給限時出場/);
  const titles = await dialog.locator(".flow-effects h4").allTextContents();
  assert.ok(titles.indexOf("帳戶庫存核對 · 1")<titles.indexOf("限時出場"));
  if(output&&!cdp) await dialog.screenshot({path:join(output,"branch.png")});
  await dismiss();
  if (!cdp) {
    await page.setViewportSize({width:390,height:800});
    dialog = await open("bubble","泡泡出場");
    const coordinates = await dialog.locator(".flow-node-box").evaluateAll(nodes=>nodes.map(n=>n.getBoundingClientRect().y));
    assert.ok(coordinates[1]>coordinates[0]);
    assert.ok(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth));
    if(output) await dialog.screenshot({path:join(output,"mobile-bubble.png")});
  }
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({surface:cdp?"Tauri WebView2":"Edge",host,legacy:true,authoredBranch:true,
    independentNode:true,notes:true,focusRestored:true,mobile:!cdp}));
} finally { await browser.close(); }
