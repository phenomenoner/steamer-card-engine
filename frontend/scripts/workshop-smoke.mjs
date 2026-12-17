import assert from "node:assert/strict";
import { chromium } from "playwright-core";

const endpoint = new URL(process.env.STEAMER_WEB_URL || "http://127.0.0.1:8000/");
assert.equal(endpoint.hostname, "127.0.0.1");
endpoint.hash = "workshop";
const browser = await chromium.launch({ channel: process.platform === "win32" ? "msedge" : "chrome", headless: true });
try {
  const page = await browser.newPage({ viewport: { width: 1366, height: 870 } });
  const errors = [];
  const simulationPosts = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("request", request => {
    if (request.method() === "POST") simulationPosts.push(request.url());
  });
  await page.goto(endpoint.href, { waitUntil: "domcontentloaded" });
  const button = name => page.getByRole("button", { name, exact: true });
  const text = value => page.getByText(value, { exact: true });
  const field = name => page.getByRole("spinbutton", { name, exact: true });
  const blueprint = name => page.getByRole("complementary", { name: "三張本機模擬藍圖" }).getByRole("button", { name });
  const phases = page.getByRole("list", { name: "組合階段" });
  const phase = name => phases.getByRole("button", { name });
  const results = page.getByRole("region", { name: "執行成果" });
  const unit = name => page.getByRole("group", { name: "已啟用單元" }).getByRole("button", { name });
  async function findReceipt(region, expected, options = {}) {
    const previous = region.getByRole("button", { name: "上一頁" });
    const next = region.getByRole("button", { name: "下一頁" });
    while (await previous.count() && await previous.isEnabled()) await previous.click();
    do {
      if (await region.getByText(expected, options).count()) return true;
      if (!await next.count() || !await next.isEnabled()) return false;
      await next.click();
    } while (true);
  }
  const save = () => button("儲存版本").click();
  async function activate() {
    await button("啟用已存版本").click();
    await page.getByText(/引擎已啟用/).waitFor();
  }
  const edit = () => button("組牌工作檯").click();

  async function openBlueprint(name) {
    await edit();
    await blueprint(name).click();
  }

  async function runToEnd() {
    const start = page.getByRole("button", { name: /啟動模擬引擎|重新執行回放/ });
    await start.click();
    await text("播放引擎回報").waitFor();
    await page.locator(".sw-clock time").filter({ hasText: "08:45" }).waitFor();
    await button("暫停時鐘").click();
    for (let index = 0; index < 12; index++) {
      const advance = button("下一個事件");
      if (await advance.count() === 0) break;
      await advance.click();
    }
    await text("本輪結束").waitFor();
  }

  await page.getByRole("heading", { name: "發明工坊", exact: true }).waitFor();
  await page.setViewportSize({ width: 1280, height: 720 });
  for (const choice of [0, 1, 2]) {
    await page.locator(".sw-shelf > button").nth(choice).click();
    for (let index = 0; index < await phases.getByRole("button").count(); index++) {
      await phases.getByRole("button").nth(index).click();
      const fits = await page.locator(".sw-config").evaluate(node => node.scrollHeight <= node.clientHeight + 1);
      assert(fits, "stage configuration should fit in the desktop workspace");
    }
  }
  await blueprint(/條件單＋簡單選股/).click();
  await page.getByText(/版本卡庫 .* 張匯入卡/).click();
  await page.keyboard.press("Escape");
  assert.equal(await page.locator(".sw-card-library").first().evaluate(node => node.open), false);
  await page.setViewportSize({ width: 1366, height: 870 });
  await page.getByLabel("階段卡牌").selectOption("watchlist");
  await phase(/觸發進場/).click();
  await page.getByLabel("階段卡牌").selectOption("volume");
  await field("觸發價").fill("0");
  await save();
  await text(/觸發進場：觸發價須介於/).waitFor();
  assert(await button("啟用已存版本").isDisabled());
  await field("觸發價").fill("102");
  await phase(/加入成果通知/).click();
  await page.getByLabel("階段卡牌").selectOption("journal");
  await save();
  await page.locator(".sw-blueprint .sw-status").filter({ hasText: "已存 v1" }).waitFor();

  await openBlueprint(/泡泡出場/);
  await save();
  await openBlueprint(/台股五檔策略/);
  await phase(/先賣進場/).click();
  await field("每日進場額度（元）").fill("250000");
  await save();
  const preview = process.env.STEAMER_WORKSHOP_PREVIEW;
  if (preview) await page.screenshot({ path: preview, fullPage: true });
  await page.reload({ waitUntil: "domcontentloaded" });

  await page.getByRole("heading", { name: "發明工坊", exact: true }).waitFor();
  await phase(/觸發進場/).click();
  assert.equal(await page.getByLabel("階段卡牌").inputValue(), "volume");
  await activate();
  await openBlueprint(/泡泡出場/);
  await activate();
  await openBlueprint(/台股五檔策略/);
  await phase(/先賣進場/).click();
  assert.equal(await field("每日進場額度（元）").inputValue(), "250000");
  await activate();

  await page.getByText(/待引擎啟動/).first().waitFor();
  await text("啟動或開啟回放後，此處會顯示引擎回報的階段狀態。").waitFor();
  await runToEnd();
  await page.setViewportSize({ width: 1280, height: 720 });
  for (const name of [/條件單＋簡單選股/, /泡泡出場/, /台股五檔策略/]) {
    await unit(name).click();
    const sizes = await page.locator(".sw-control").evaluate(node => ({ client: node.clientHeight, scroll: node.scrollHeight }));
    assert.ok(sizes.scroll <= sizes.client + 1, `completed replay should fit desktop: ${name}`);
    const stagePages = page.getByRole("region", { name: "階段進度" }).getByRole("button", { name: "下一頁" });
    if (await stagePages.count() && await stagePages.isEnabled()) await stagePages.click();
  }
  await unit(/條件單＋簡單選股/).click();
  assert.ok(await findReceipt(results, /DEMO-A 達標 · 紙上買進 1 張/));
  assert.ok(await findReceipt(results, /已記錄上游結果及執行版本/));
  const ledger = page.locator("details").filter({ has: page.getByText("條件單紙上帳本", { exact: true }) });
  await ledger.locator("summary").click();
  await ledger.getByText(/DEMO-A 1,000 股/).waitFor();
  await ledger.getByText(/紙上原單 1,000 股/).waitFor();
  await ledger.getByText(/紙上成交 1,000 股/).waitFor();
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.getByText("已從本機引擎讀回上次的紙上成果。", { exact: true }).waitFor();
  await text("本輪結束").waitFor();
  assert.ok(await findReceipt(results, /DEMO-A 達標 · 紙上買進 1 張/));
  await button("上一個事件").click();
  await button("跳至成果").click();
  await text("本輪結束").waitFor();
  await unit(/泡泡出場/).click();
  assert.ok(await findReceipt(results, /部分出場/));
  assert.ok(await findReceipt(results, /DEMO-A 第 1 輪.*停利.*2 張/));
  assert.ok(await findReceipt(results, /DEMO-B 期初部位.*限時.*1 張/));
  await unit(/台股五檔策略/).click();
  assert.ok(await findReceipt(results, /連續三次假強/));
  assert.ok(await findReceipt(results, /撮合 1 張，剩餘等待撤銷確認/));
  assert.ok(await findReceipt(results, /撤銷餘量已確認/));
  assert.ok(await findReceipt(results, /外部成交保持獨立/));
  assert.ok(await findReceipt(results, /停利 · 回補 1 張.*剩餘 0 張/));

  await openBlueprint(/條件單＋簡單選股/);
  await page.getByLabel("階段卡牌").selectOption("liquidity");
  await field("最低股價").fill("150");
  await save();
  await activate();
  await openBlueprint(/泡泡出場/);
  await page.getByLabel("階段卡牌").selectOption("intraday");
  await phase(/監看出場/).click();
  await page.getByLabel("階段卡牌").selectOption("timed");
  await field("13 點出場分鐘").fill("23");
  await save();
  await activate();
  await openBlueprint(/台股五檔策略/);
  await phase(/先賣進場/).click();
  await field("每日進場額度（元）").fill("10000");
  await save();
  await activate();

  await runToEnd();
  assert.ok(await findReceipt(results, /需預占 199,800 元，本次額度不足/));
  assert.equal(await findReceipt(results, /回補 1 張/), false);
  await unit(/泡泡出場/).click();
  assert.ok(await findReceipt(results, "13:23", { exact: true }));
  assert.equal(await findReceipt(results, /DEMO-B/), false);
  await unit(/條件單＋簡單選股/).click();
  assert.ok(await findReceipt(results, /入選 0 檔/));
  assert.ok(await findReceipt(results, /股池為空，未建立進場委託/));
  const replayPosts = () => simulationPosts.filter(url => /\/api\/offline\/workshop\/activations\/[a-f0-9]{32}\/replay$/.test(url));
  assert.equal(replayPosts().length, 2);
  assert.ok(simulationPosts.every(url => /\/api\/offline\/workshop\/activations(?:\/[a-f0-9]{32}\/replay)?$/.test(url)));
  if (process.env.STEAMER_WORKSHOP_RECORD_TEST === "1") {
    await openBlueprint(/泡泡出場/);
    await page.getByLabel("階段卡牌").selectOption("inventory");
    await save();
    await activate();
    const source = page.getByLabel("回放資料來源", { exact: true });
    for (const [id, title, expected] of [
      ["bubble-demo", "泡泡出場 Demo 錄檔", /錄檔-A/],
      ["depth-demo", "五檔策略 Demo · 盤中錄檔", /錄檔結束/],
      ["depth-trial", "五檔策略 Demo · 試撮錄檔", /錄檔結束/],
    ]) {
      await source.selectOption(id);
      await button("開啟手動回放").click();
      await text("逐步回看").waitFor();
      const evidence = page.locator(".sw-evidence");
      await evidence.locator("summary").filter({ hasText: title }).click();
      await evidence.getByText(/來源 SHA-256/).waitFor();
      await button("下一個事件").click();
      await button("上一個事件").click();
      await button("跳至成果").click();
      await text("本輪結束").waitFor();
      assert.ok(await findReceipt(results, expected));
    }
    assert.equal(replayPosts().length, 5);
  }
  await page.setViewportSize({ width: 375, height: 812 });
  for (const name of [/組牌工作檯/, /指揮台/]) {
    await page.getByRole("navigation", { name: "發明工坊導覽" }).getByRole("button", { name }).click();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth === innerWidth), "workshop is wider than the mobile viewport");
  }
  await openBlueprint(/台股五檔策略/);
  await phase(/策略回補/).click();
  assert.equal(await page.locator(":focus").getAttribute("id"), "sw-config");
  if (process.env.STEAMER_WORKSHOP_V2_TEST === "1") {
    const v2 = await browser.newPage({ viewport: { width: 375, height: 812 } });
    const getButton = name => v2.getByRole("button", { name, exact: true });
    const getPhase = name => v2.getByRole("list", { name: "組合階段" }).getByRole("button", { name });
    const broken = "{invalid-workshop-json";
    await v2.goto(endpoint.href);
    await v2.evaluate(value => localStorage.setItem("steamer.workshop.local.v1", value), broken);
    await v2.reload();
    await getButton("保留原件並開啟新目錄").click();
    assert.ok(await v2.evaluate(value => Object.keys(localStorage).some(key =>
      key.startsWith("steamer.workshop.recovery.") && localStorage.getItem(key) === value), broken));
    await v2.getByText(/版本卡庫 .* 張匯入卡/).click();
    const field = v2.getByLabel("卡牌 JSON");
    const id = "browser-test-" + Date.now();
    const card = { schema: "steamer-workshop-card/v1", id, version: 1, title: "回放測試觸價卡",
      base: "touch", values: { price: "102", lots: "1" } };
    await field.fill(JSON.stringify({ ...card, values: { ...card.values, price: "0" } }));
    await getButton("預覽並編譯").click();
    await v2.getByText(/card.values.price/).waitFor();
    await field.fill(JSON.stringify(card));
    await getButton("預覽並編譯").click();
    await getButton("匯入這個版本").click();
    await v2.getByText(/已匯入.*v1/).waitFor();
    await getPhase(/觸發進場/).click();
    await v2.getByLabel("階段卡牌").selectOption("preset:" + id + ":1");
    await getPhase(/加入成果通知/).click();
    await v2.getByLabel("階段卡牌").selectOption("journal");
    await v2.getByLabel("通知來源").selectOption("pool");
    await getButton("儲存版本").click();
    await getButton("檢查組合").click();
    await v2.getByText(/計畫識別/).waitFor();
    await field.fill(JSON.stringify({ ...card, version: 2, values: { ...card.values, price: "105" } }));
    await getButton("預覽並編譯").click();
    await getButton("匯入這個版本").click();
    await v2.getByText(/已匯入.*v2/).waitFor();
    await getPhase(/觸發進場/).click();
    await v2.getByLabel("階段卡牌").selectOption("preset:" + id + ":2");
    await getButton("儲存版本").click();
    await v2.getByLabel("讀回版本").selectOption("1");
    assert.equal(await v2.getByLabel("階段卡牌").inputValue(), "preset:" + id + ":1");
    await getButton("啟用已存版本").click();
    await v2.getByText(/引擎已啟用.*v1/).waitFor();
    await getButton("開啟手動回放").click();
    await v2.getByText("逐步回看", {exact:true}).waitFor();
    await getButton("下一個事件").click();
    const outcomes = v2.getByRole("region", { name: "執行成果" });
    assert.ok(await findReceipt(outcomes, /股池已備妥，通知已記錄/));
    await getButton("跳至成果").click();
    assert.ok(await findReceipt(outcomes, /紙上買進 1 張/));
    assert.ok(await v2.evaluate(() => document.documentElement.scrollWidth === innerWidth));

    await getButton("組牌工作檯").click();
    const research = v2.locator(".sw-research");
    await research.locator(":scope > summary").click();
    await getButton("執行指定版本").click();
    await research.getByText(/逐筆回放 · 原本的合成案例/).waitFor();
    await v2.getByLabel("研究模型").selectOption("ohlc");
    await getButton("執行指定版本").click();
    await research.getByText(/K 棒回測 · 合成 K 棒/).waitFor();
    await research.getByText(/資料或模型不同/).waitFor();
    const download = v2.waitForEvent("download");
    await getButton("匯出研究結果").click();
    assert.equal((await download).suggestedFilename(), "steamer-research-results.json");

    await v2.locator(".sw-card-library").filter({ hasText: "盤別能力與實機關卡" }).locator(":scope > summary").click();
    await v2.getByLabel("能力盤別").selectOption("TW_INTRADAY_ODD_LOT");
    await v2.getByText(/參考資料與接線預檢 · 每單位 1 股/).waitFor();
    await v2.getByText("實機驗證所需的授權與證據", { exact: true }).click();
    await v2.getByText("限範圍正式情境與回退", { exact: true }).waitFor();
    await v2.keyboard.press("Escape");

    await getPhase(/觸發進場/).click();
    await v2.getByLabel("進場張數").fill("10");
    await getButton("儲存版本").click();
    await getButton("啟用已存版本").click();
    await v2.getByText(/引擎已啟用.*v3/).waitFor();
    await getButton("開啟手動回放").click();
    await v2.getByText("逐步回看", {exact:true}).waitFor();
    await getButton("跳至成果").click();
    const account = v2.locator("details").filter({ has: v2.getByText("條件單紙上帳本", { exact: true }) });
    await account.locator("summary").click();
    await account.getByText(/部分成交/).waitFor();
    await v2.getByLabel("新紙上限價").fill("102");
    await getButton("預覽改價").click();
    await getButton("確認改價").click();
    await account.getByRole("list", { name: "紙上操作回報" }).getByText(/紙上原單將改價/).waitFor();
    await getButton("預覽撤單").click();
    await getButton("確認撤銷餘量").click();
    await account.getByText(/已撤銷/).waitFor();
    await v2.close();
    console.log("Workshop v2 smoke passed: preserved corrupt data, card validation and immutable versions, compile, pool fan-out, old version replay.");
  }
  assert.deepEqual(errors, []);
  console.log("Workshop smoke passed: engine replay for three saved blueprints, step readback, validation, empty pool, exact timed exit, budget rejection, 375px layout.");
} finally {
  await browser.close();
}
