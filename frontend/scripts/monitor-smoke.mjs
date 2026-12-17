import assert from "node:assert/strict";
import { chromium } from "playwright-core";

// Run against a local Mission Control instance serving the current frontend/dist.
const endpoint = new URL(process.env.STEAMER_WEB_URL || "http://127.0.0.1:8000");
assert.equal(endpoint.protocol, "http:");
assert.equal(endpoint.hostname, "127.0.0.1");
const browser = await chromium.launch({
  channel: process.platform === "win32" ? "msedge" : "chrome", headless: true,
});
try {
  const page = await browser.newPage({viewport: {width: 375, height: 812}});
  const errors = [];
  let requests = 0;
  page.on("pageerror", error => errors.push(error.message));
  page.on("request", request => {
    if (new URL(request.url()).pathname === "/api/offline/replay") requests += 1;
  });
  endpoint.hash = "workbench";
  await page.goto(endpoint.href);
  const trace = page.getByRole("region", {name: "事件明細"});
  const older = trace.getByRole("button", {name: "較早事件"});
  const newer = trace.getByRole("button", {name: "較新事件"});
  const profit = page.getByRole("spinbutton", {name: "停利價"});
  const lots = page.getByRole("spinbutton", {name: "出場張數"});
  const run = page.getByRole("button", {name: /執行離線回放|重新執行回放/});
  const originalProfit = await profit.inputValue();
  await lots.fill("1");
  await run.click();
  await page.getByRole("button", {name: "事件明細與來源"}).click();
  await trace.getByRole("button", {name: /模擬成交/}).waitFor();
  assert.equal(await trace.getByRole("listitem").count(), 4);
  await older.focus();
  await page.keyboard.press("Enter");
  const excluded = trace.getByRole("button", {name: /行情排除/});
  await excluded.press("Enter");
  await trace.getByText("試撮", {exact: true}).waitFor();
  await trace.getByText("未知／未知", {exact: true}).waitFor();
  await trace.getByText("來源未提供", {exact: true}).waitFor();
  assert.equal(await older.isDisabled(), true);
  await profit.fill("106");
  await newer.click();
  assert.equal(await profit.inputValue(), "106");
  assert.equal(await trace.getByRole("listitem").count(), 4);
  await older.click();
  await profit.fill(originalProfit);
  assert.equal(requests, 1);

  // Reload, then explicitly replay the same immutable fixture to resume its saved cursor.
  await page.reload();
  assert.equal(await lots.inputValue(), "1");
  await run.click();
  await page.getByRole("button", {name: "事件明細與來源"}).click();
  await excluded.waitFor();
  assert.equal(await trace.getByRole("listitem").count(), 1);
  await lots.fill("3");
  await run.click();
  await trace.getByRole("button", {name: /風控阻擋/}).waitFor();
  assert.equal(await trace.getByRole("listitem").count(), 4);
  assert.equal(await lots.inputValue(), "3");

  // A renderer-only stress fixture extends a real HTTP response to many distinct rows.
  // The actual engine ledger and form flow are covered above and in smoke.mjs.
  const size = 8192;
  await page.route("**/api/offline/replay", async route => {
    const response = await route.fetch();
    const data = await response.json();
    const quote = data.input_events[1];
    data.input_events = Array.from({length: size}, (_, index) =>
      ({...quote, id: `quote-${index}`}));
    data.trace = data.input_events.map(q =>
      ({kind: "ignored_quote", event_id: q.id, at: q.at, reason: "stale_quote"}));
    data.trace[size - 1] = {
      kind: "paper_report", event_id: "report-last", at: quote.at,
      order_id: "paper-example", status: "unknown",
    };
    data.counts = {ignored_quote: size - 1, paper_report: 1};
    data.scenario_hash = "a".repeat(64);
    await route.fulfill({json: data});
  });
  await run.click();
  await trace.getByRole("button", {name: /結果未知，待核對/}).waitFor();
  assert.equal(await trace.getByRole("listitem").count(), 4);
  assert.equal(await page.locator(".mc-tape li").count(), 6);
  await older.press("Enter");
  await page.getByRole("button", {name: "行情與帳本"}).click();
  await page.getByRole("button", {name: "下一批行情"}).press("Enter");
  await page.getByText("第 7–12 筆／共 8192 筆", {exact: true}).waitFor();
  await page.getByRole("button", {name: "事件明細與來源"}).click();
  assert.equal(await trace.getByRole("listitem").count(), 4);
  assert.equal(await page.locator(".mc-tape li").count(), 6);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  assert.equal(requests, 4);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({realReplays: 3, resumed: true, stressRows: size,
    eventRowsMounted: 4, quoteRowsMounted: 6, viewport: 375, errors}));
} finally {
  await browser.close();
}
