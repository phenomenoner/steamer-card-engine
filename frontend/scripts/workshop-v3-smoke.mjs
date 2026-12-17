import assert from "node:assert/strict";
import { chromium } from "playwright-core";

// Run only against a disposable, clean local V3 data directory served with the UI.
const base = new URL(process.env.STEAMER_V3_SMOKE_URL || "http://127.0.0.1:8000/");
assert.equal(base.protocol, "http:");
assert.ok(["127.0.0.1", "localhost"].includes(base.hostname), "V3 smoke requires a loopback server");
base.hash = "v3";
const api = "/api/offline/workshop/v3";
const cdp = process.env.STEAMER_V3_SMOKE_WEBVIEW;
if (cdp) {
  const endpoint = new URL(cdp);
  assert.equal(endpoint.protocol, "http:");
  assert.equal(endpoint.hostname, "127.0.0.1", "CDP verification must stay on loopback");
}
const browser = cdp ? await chromium.connectOverCDP(cdp) :
  await chromium.launch({ channel: process.platform === "win32" ? "msedge" : "chrome", headless: true });
try {
  const page = cdp ? browser.contexts()[0].pages().find(candidate => candidate.url().includes("tauri.localhost")) :
    await browser.newPage({ viewport: { width: 1366, height: 870 } });
  assert.ok(page, "could not find the native app's webview");
  if (cdp) {
    await page.waitForURL("**/#v3");
    await page.getByRole("heading", { name: "組合目錄" }).waitFor();
  }
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const responseFor = (path, method = "GET") => page.waitForResponse(response =>
    new URL(response.url()).pathname === api + path && response.request().method() === method);
  async function successful(response) {
    const body = await response.json();
    const ok = typeof response.ok === "function" ? response.ok() : response.ok;
    assert.ok(ok, JSON.stringify(body));
    return body;
  }
  const button = name => page.getByRole("button", { name, exact: true });
  const section = name => page.locator("section").filter({ has: page.getByRole("heading", { name, exact: true }) });
  const profilesResponse = responseFor("/profiles");
  const runsResponse = responseFor("/runs");
  if (cdp) await page.reload({ waitUntil: "domcontentloaded" });
  else await page.goto(base.href, { waitUntil: "domcontentloaded" });
  assert.deepEqual(await successful(await profilesResponse), [], "use an empty disposable V3 data directory");
  assert.deepEqual(await successful(await runsResponse), [], "use an empty disposable V3 data directory");
  await page.getByRole("heading", { name: "組合目錄" }).waitFor();
  const conditions = page.locator(".v3-card").filter({ hasText: "conditions" });
  await conditions.getByRole("button", { name: "加入實例", exact: true }).click();
  await conditions.getByRole("button", { name: "加入實例", exact: true }).click();
  await page.getByText("已加入 2 個實例").waitFor();
  await page.locator(".batch-tray a").click();
  assert.equal(await page.locator(".instance-row").count(), 2);
  await page.getByRole("combobox", { name: /資料來源/ }).selectOption("synthetic");
  assert.equal(await page.getByRole("combobox", { name: /紙上帳戶/ }).inputValue(), "independent");
  assert.ok(await page.getByLabel("共用符合條件的唯讀計算").isChecked());

  const saveResponse = page.waitForResponse(response => response.request().method() === "PUT" &&
    new URL(response.url()).pathname.startsWith(api + "/profiles/"));
  await button("保存設定").click();
  const saved = await successful(await saveResponse);
  assert.equal(saved.revision, 1);
  assert.deepEqual(saved.profile.instances.map(item => item.deck_id), ["conditions", "conditions"]);
  await page.getByText(/修訂 1 · 已保存/).waitFor();

  const preflightResponse = responseFor("/preflight", "POST");
  await button("預檢已保存設定").click();
  const preview = await successful(await preflightResponse);
  assert.equal(preview.plan.share_candidates.length, 1);
  assert.deepEqual(preview.plan.share_candidates[0].consumers.map(item => item.instance).sort(), ["instance-1", "instance-2"]);
  await button("完整預檢計畫").click();
  const previewText = await page.getByRole("dialog").locator("pre").innerText();
  assert.deepEqual(JSON.parse(previewText).share_candidates, preview.plan.share_candidates);
  await page.keyboard.press("Escape");

  const startResponse = responseFor("/runs", "POST");
  await button("啟動紙上執行").click();
  let run = await successful(await startResponse);
  assert.equal(run.plan.profile.source, "synthetic");
  const runId = run.id;
  await page.locator(".rd-run-identity").filter({hasText:runId}).getByText(new RegExp(`修訂 ${run.revision} .*進度 ${run.state.cursor} / ${run.state.frame_count}`)).waitFor();
  if (cdp) {
    const debug = await page.context().newCDPSession(page);
    await debug.send("Page.setWebLifecycleState", { state: "frozen" });
    const session = await fetch(new URL(api + "/session", base), {
      method: "POST", body: "{}", headers: { Origin: base.origin, "Content-Type": "application/json" },
    });
    const {token} = await successful(session);
    const read = await fetch(new URL(api + `/runs/${runId}`, base), { headers: { Authorization: `Bearer ${token}` } });
    assert.deepEqual(await successful(read), run);
    await debug.send("Page.setWebLifecycleState", { state: "active" });
    await debug.detach();
  }
  for (let i = 0; i < run.state.frame_count && run.state.status === "running"; i++) {
    const before = run;
    const controlResponse = responseFor(`/runs/${runId}/control`, "POST");
    await button("步進").click();
    run = await successful(await controlResponse);
    assert.ok(run.revision > before.revision);
    assert.ok(run.state.cursor > before.state.cursor);
    await page.locator(".rd-run-identity").filter({hasText:runId}).getByText(new RegExp(`修訂 ${run.revision} .*進度 ${run.state.cursor} / ${run.state.frame_count}`)).waitFor();
  }
  const instances = run.state.instances;
  assert.deepEqual(Object.keys(instances).sort(), ["instance-1", "instance-2"]);
  assert.deepEqual(Object.keys(run.state.ledger.accounts).sort(), ["instance-1", "instance-2"]);
  const pools = run.state.share_receipts.filter(row => row.kind === "pool");
  assert.equal(pools.length, 1);
  assert.deepEqual(pools[0].consumers.map(item => item.instance).sort(), ["instance-1", "instance-2"]);
  for (const id of ["instance-1", "instance-2"]) {
    assert.deepEqual(instances[id].nodes.pool.outputs.pool.symbols, pools[0].result.symbols);
    await page.locator("article strong").filter({ hasText: new RegExp(`^${id} ·`) }).waitFor();
  }
  assert.ok(run.state.share_receipts.some(row => row.kind === "tick_predicate" && row.consumers.length === 2 && row.result));
  assert.equal(run.state.brokerMutations, 0);
  await page.getByRole("tab",{name:"診斷"}).click();
  const diagnostic = page.locator("details").filter({ has: page.getByText("完整帳本、共用計算與診斷", { exact: true }) });
  await diagnostic.locator("summary").click();
  assert.deepEqual(JSON.parse(await diagnostic.locator("pre").innerText()).share_receipts, run.state.share_receipts);

  const readResponse = responseFor(`/runs/${runId}`);
  await page.reload({ waitUntil: "domcontentloaded" });
  const reattached = await successful(await readResponse);
  assert.equal(reattached.id, runId);
  assert.equal(reattached.revision, run.revision);
  assert.deepEqual(reattached.state, run.state);
  await page.locator(".rd-run-identity").filter({hasText:runId}).getByText(new RegExp(`修訂 ${run.revision} .*進度 ${run.state.cursor} / ${run.state.frame_count}`)).waitFor();
  for (const id of ["instance-1", "instance-2"])
    await page.locator("article strong").filter({ hasText: new RegExp(`^${id} ·`) }).waitFor();
  assert.deepEqual(errors, []);
  if (cdp) {
    const session = await fetch(new URL(api + "/session", base), {
      method: "POST", body: "{}", headers: { Origin: base.origin, "Content-Type": "application/json" },
    });
    assert.ok(session.ok);
    const {token} = await session.json();
    const webRead = await fetch(new URL(api + `/runs/${runId}`, base), {
      headers: { Authorization: `Bearer ${token}` },
    });
    assert.ok(webRead.ok);
    assert.deepEqual(await webRead.json(), run);
  }
  console.log(JSON.stringify({ result: "PASS", profile: saved.profile.id, run: runId, revision: run.revision,
    cursor: run.state.cursor, status: run.state.status, poolReceipts: pools.length, brokerMutations: run.state.brokerMutations,
    client: cdp ? "tauri-webview2" : "browser", simulatedWebViewFreeze: !!cdp }));
} finally {
  await browser.close();
}
