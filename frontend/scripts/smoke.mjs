import assert from "node:assert/strict";
import { chromium } from "playwright-core";

// Point at a running local API serving frontend/dist or an isolated desktop test WebView.
const desktop = Boolean(process.env.STEAMER_CDP_URL);
const endpoint = new URL(process.env.STEAMER_CDP_URL || process.env.STEAMER_WEB_URL || "http://127.0.0.1:8000");
assert.equal(endpoint.hostname, "127.0.0.1");
const browser = desktop
  ? await chromium.connectOverCDP(endpoint.href)
  : await chromium.launch({ channel: process.platform === "win32" ? "msedge" : "chrome", headless: true });
try {
  const start = performance.now();
  const page = desktop ? browser.contexts()[0].pages()[0] : await browser.newPage({viewport:{width:1280,height:800}});
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  if (!desktop) {
    endpoint.hash = "workbench";
    await page.goto(endpoint.href);
  }
  await page.getByRole("button", {name:"執行離線回放"}).waitFor();
  const formReadyMs = Math.round(performance.now() - start);
  const mountEpochMs = await page.evaluate(() =>
    performance.timeOrigin + performance.getEntriesByName("steamer.workbench.ready")[0].startTime
  );
  const launchToMountMs = process.env.STEAMER_LAUNCH_EPOCH_MS
    ? Math.round(mountEpochMs - Number(process.env.STEAMER_LAUNCH_EPOCH_MS)) : undefined;
  const submit = page.getByRole("button", {name:"重新執行回放"});
  const lots = page.getByRole("spinbutton", {name:"出場張數"});
  const stop = page.getByRole("spinbutton", {name:"停損價"});

  await page.getByRole("spinbutton", {name:"停利價"}).focus();
  await page.keyboard.press("Tab");
  assert.equal(await page.locator(":focus").getAttribute("name"), "stop_loss");
  await page.keyboard.press("Tab");
  assert.equal(await page.locator(":focus").getAttribute("name"), "lots");
  await page.keyboard.press("Tab");
  const runStart = performance.now();
  await page.keyboard.press("Enter");
  await page.getByText("回放完成", {exact:true}).waitFor();
  const runMs = Math.round(performance.now() - runStart);
  // Read the visible ledger in both renderers so a successful status alone cannot pass.
  const ledger = page.getByRole("region", {name: "模擬帳本"});
  const metric = label => ledger.locator(".mc-metrics > div")
    .filter({has: page.getByText(label, {exact: true})}).locator("dd").textContent();
  const cashValue = ledger.locator(".mc-summary > span").filter({hasText: "模擬現金"}).locator("b");
  const riskValue = ledger.locator(".mc-summary > span").filter({hasText: "風控阻擋"}).locator("b");
  const readLedger = async () => ({
    orders: await metric("模擬委託"),
    filled: await metric("模擬成交"),
    position: await metric("剩餘持股"),
    cash: await cashValue.textContent(),
    denied: await riskValue.textContent(),
  });
  const defaultLedger = await readLedger();
  assert.deepEqual(defaultLedger, {
    orders: "1筆", filled: "1,000股", position: "1,000股", cash: "103,000.00 元", denied: "0 筆",
  });
  await page.getByRole("button", {name:"事件明細與來源"}).click();
  const row = page.getByRole("button", {name:/模擬成交/});
  await row.focus();
  await page.keyboard.press("Enter");
  assert.equal(await row.getAttribute("aria-expanded"), "true");
  await page.getByText("剩餘委託", {exact:true}).waitFor();
  const plan = await page.locator(".mc-identity dd").nth(1).textContent();
  assert.match(plan, /^[a-f0-9]{64}$/);
  if (process.env.STEAMER_SMOKE_SCREENSHOTS) {
    await page.screenshot({path: `${process.env.STEAMER_SMOKE_SCREENSHOTS}/${desktop ? "desktop" : "web"}.png`, fullPage:true});
  }

  await lots.fill("3");
  await submit.click();
  await page.getByRole("button", {name:/風控阻擋/}).waitFor();
  assert.equal(await page.getByRole("button", {name:/模擬成交/}).count(), 0);
  await page.getByRole("button", {name:"行情與帳本"}).click();
  const deniedLedger = await readLedger();
  assert.deepEqual(deniedLedger, {
    orders: "0筆", filled: "0股", position: "2,000股", cash: "0.00 元", denied: "1 筆",
  });
  await stop.fill("110");
  assert.equal(await submit.isDisabled(), true);
  await stop.fill("97");
  if (!desktop) {
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    await page.route("**/api/offline/replay", async route => {
      await gate;
      await route.fulfill({status:422, contentType:"application/json", body:JSON.stringify({detail:"test-422"})});
    });
    await submit.click();
    assert.equal(await page.getByRole("button", {name:"正在回放…"}).isDisabled(), true);
    assert.equal(await lots.isDisabled(), true);
    release();
    await page.getByRole("alert").waitFor();
    assert.equal(await page.getByRole("alert").textContent(), "test-422");
    await page.unroute("**/api/offline/replay");
    await lots.fill("2");
    await page.getByRole("button", {name:"執行離線回放"}).click();
    await page.getByText("回放完成", {exact:true}).waitFor();
    await page.setViewportSize({width:375,height:812});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    await page.getByRole("button", {name:"開啟導覽"}).click();
    await page.getByRole("link", {name:"歷史比較"}).click();
    await page.locator(".page-shell").waitFor();
    await page.getByRole("button", {name:"開啟導覽"}).click();
    await page.getByRole("link", {name:"單卡回放"}).click();
    await page.getByRole("button", {name:"執行離線回放"}).waitFor();
  }
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({mode: desktop ? "webview2" : "browser", plan, defaultLedger, deniedLedger, formReadyMs, launchToMountMs, runMs, errors}));
} finally {
  await browser.close();
}
