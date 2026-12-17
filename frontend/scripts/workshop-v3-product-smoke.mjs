import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { chromium } from "playwright-core";

const base = new URL(process.env.STEAMER_V3_SMOKE_URL || "http://127.0.0.1:8000/");
assert.equal(base.protocol, "http:");
assert.equal(base.hostname, "127.0.0.1");
const dataDir = process.env.STEAMER_V3_SMOKE_DATA;
assert.ok(dataDir, "Set STEAMER_V3_SMOKE_DATA to the disposable service data directory");
const author = (await readFile(join(dataDir, "author.token"), "ascii")).trim();
const prefix = "/api/offline/workshop/v3";
const cdp = process.env.STEAMER_V3_SMOKE_WEBVIEW;
if (cdp) assert.equal(new URL(cdp).origin, "http://127.0.0.1:19132");
const client = cdp ? await chromium.connectOverCDP(cdp) : await chromium.launch({ channel: "msedge" });

try {
  const page = cdp ? client.contexts()[0].pages().find(tab => tab.url().includes("tauri.localhost")) :
    await client.newPage({ viewport: { width: 390, height: 844 } });
  assert.ok(page);
  if (cdp) await page.reload();
  else await page.goto(new URL("/#v3", base).href);
  const request = (path, method = "POST") => page.waitForResponse(response =>
    new URL(response.url()).pathname === prefix + path && response.request().method() === method);
  async function read(response) {
    const body = await response.json();
    assert.ok(typeof response.ok === "function" ? response.ok() : response.ok, JSON.stringify(body));
    return body;
  }
  const click = name => page.getByRole("button", { name, exact: true }).click();
  async function invoke(path, button) {
    return read((await Promise.all([request(path), click(button)]))[0]);
  }
  async function authorRequest(path, body) {
    const response = await fetch(new URL(prefix + path, base), {
      method: body === undefined ? "GET" : "POST",
      headers: { Authorization: `Bearer ${author}`, "Content-Type": "application/json" },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    return read(response);
  }

  const catalog = await authorRequest("/catalog");
  const original = catalog.decks.find(item => item.deck.id === "conditions" && item.deck.version === 1).deck;
  const card = page.locator("article.v3-card").filter({ has: page.getByText("版本 1 · conditions", {exact:true}) });
  async function navigate(name) {
    const mobile=page.getByRole("button",{name:"開啟導覽"});
    if(await mobile.isVisible()) {await mobile.click(); await page.getByRole("dialog").getByRole("link",{name,exact:true}).click();}
    else await page.getByRole("navigation",{name:"工作台導覽"}).getByRole("link",{name,exact:true}).click();
  }
  await navigate("批次設定");
  await click("新增設定");
  await navigate("組合目錄");
  await card.getByRole("button", { name: "加入實例" }).click();
  await card.getByRole("button", { name: "加入實例" }).click();
  await page.locator(".batch-tray a").click();
  await page.getByRole("combobox", { name: /資料來源/ }).selectOption("synthetic");
  await page.getByRole("combobox", { name: /紙上帳戶/ }).selectOption("shared");
  await page.getByRole("button",{name:"調整參數"}).first().click();
  await page.getByLabel("選擇卡牌").selectOption("entry");
  await page.getByLabel("進場張數").fill("3");
  await click("完成調整");
  const save = page.waitForResponse(response => response.request().method() === "PUT" &&
    new URL(response.url()).pathname.startsWith(prefix + "/profiles/"));
  await click("保存設定");
  const profile = await read(await save);
  assert.equal(profile.profile.account_mode, "shared");
  await invoke("/preflight", "預檢已保存設定");
  let run = await invoke("/runs", "啟動紙上執行");
  const control = `/runs/${run.id}/control`;
  for (let i = 0; i < 6; i++) run = await invoke(control, "步進");
  const name = "條件單組合 · 驗收新版";
  const proposal = await authorRequest("/proposals", { ...original, version: 2, name });
  assert.ok(proposal.evidence.validated);
  await navigate("組合目錄");
  await page.getByLabel("搜尋策略組合").fill(name);
  await page.getByRole("article").getByRole("heading", {name,exact:true}).waitFor({timeout:18000});
  await navigate("執行監控");
  await page.getByRole("tab",{name:"紙上操作",exact:true}).click();
  assert.ok(run.plan.members.every(member => member.deck_version === 1));

  const paperAction = page.getByRole("combobox", { name: /操作/ });
  const submit = async () => {
    await invoke(`${control}-preview`, "預覽操作");
    await page.getByLabel("已核對此預覽，確認執行").check();
    return invoke(control, "確認紙上操作");
  };
  await paperAction.selectOption("allocate_position");
  const paper = page.locator(".run-desk");
  await paper.getByLabel("實例識別", { exact: true }).fill("instance-2");
  await paper.getByLabel("標的", { exact: true }).fill("DEMO-A");
  await paper.getByLabel("數量（張）").fill("1");
  run = await submit();
  assert.equal(run.state.ledger.accounts.shared.positions.find(p => p.instance === "instance-2").lots, 1);
  await click("停止");
  run = await invoke(control, "確認停止");
  assert.equal(run.state.status, "needs_reconcile");
  await paperAction.selectOption("cancel_order");
  for (const order of Object.values(run.state.ledger.orders).filter(item => item.remaining_lots)) {
    await paper.getByLabel("委託識別").fill(order.id);
    run = await submit();
  }
  run = await invoke(control, "核對");
  assert.equal(run.state.status, "stopped");
  assert.equal(run.state.ledger.accounts.shared.reserved_cash, "0");
  assert.equal(run.state.brokerMutations, 0);

  await navigate("匯入設定");
  const legacyFile = process.env.STEAMER_V3_SMOKE_LEGACY;
  assert.ok(legacyFile, "Set STEAMER_V3_SMOKE_LEGACY to a disposable v2 export fixture");
  const legacy = await readFile(legacyFile, "utf8");
  for (const source of ["web", "desktop-webview"]) {
    await page.getByRole("combobox", { name: /舊來源/ }).selectOption(source);
    await page.getByLabel("舊資料 JSON").fill(legacy);
    let preview = await invoke("/import/preview", "預覽匯入");
    assert.deepEqual(preview.rows.map(row => row.status), ["valid", "invalid"]);
    preview = await invoke("/import", "確認匯入");
    assert.deepEqual(preview.rows.map(row => row.status), ["imported", "invalid"]);
  }
  await navigate("組合研究");
  await page.getByLabel("固定組合版本").selectOption("conditions@2");
  await page.getByLabel("研究模型").selectOption("ohlc");
  const research = await invoke("/research", "執行研究");
  assert.equal(research.deck_version, 2);
  await page.getByRole("link", { name: "匯出研究結果" }).waitFor();
  const archive = { deck_id: "conditions", deck_version: 2 };
  assert.equal((await authorRequest("/proposals/archive", {...archive, archived:true})).status, "archived");
  await navigate("組合目錄");
  await click("重新讀取全部");
  await page.getByLabel("搜尋策略組合").fill(name);
  const archived = page.locator("article.v3-card").filter({has:page.getByRole("heading",{name, exact:true})});
  await archived.getByText("已封存，保留既有引用").waitFor();
  assert.ok(await archived.getByRole("button",{name:"加入實例"}).isDisabled());
  assert.equal((await authorRequest("/proposals/archive", {...archive, archived:false})).status, "available");
  if (!cdp) assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  console.log(JSON.stringify({ result: "PASS", client: cdp ? "tauri-webview2" : "browser",
    run: run.id, revision: run.revision, status: run.state.status, published: proposal.deck.version,
    research: research.model, archivedAndRestored: true, brokerMutations: run.state.brokerMutations }));
} finally {
  await client.close();
}
