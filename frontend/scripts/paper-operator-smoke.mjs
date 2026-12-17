import assert from "node:assert/strict";
import { chromium } from "playwright-core";

const url = new URL(process.env.STEAMER_WEB_URL || "http://127.0.0.1:8000");
assert.equal(url.protocol, "http:");
assert.equal(url.hostname, "127.0.0.1");
const browser = await chromium.launch({
  channel: process.platform === "win32" ? "msedge" : "chrome", headless: true,
});
try {
  const page = await browser.newPage({viewport: {width: 375, height: 812}});
  const requests = [], errors = [];
  page.on("request", req => {
    const path=new URL(req.url()).pathname;
    if (path === "/api/offline/workshop/v3/session" && req.method() === "POST") return;
    if (path === "/api/offline/workshop/v3/activity" && req.method() === "GET") return;
    if (path.includes("/api/")) requests.push(req);
  });
  page.on("pageerror", e => errors.push(e.message));
  url.hash = "workbench";
  await page.goto(url.href);
  await page.getByRole("button", {name: "開啟導覽"}).click();
  await page.getByRole("link", {name: "紙上操作"}).click();
  const scenario = page.getByLabel("演練情境");
  const account = page.getByRole("region", {name: "帳戶與授權"});
  const btn = name => page.getByRole("button", {name, exact: true});
  const state = label => account.getByText(label, {exact: true}).locator("xpath=following-sibling::dd[1]").innerText();
  const history = page.getByRole("status").getByRole("listitem");

  await scenario.selectOption("observe");
  await btn("撤銷委託").press("Enter");
  assert.equal(await btn("確認撤銷委託").isDisabled(), true);
  await page.getByText("目前權限為唯讀，只能檢視帳戶與委託。").waitFor();
  await btn("返回").click();
  await scenario.selectOption("unresolved");
  await btn("平倉").click();
  assert.equal(await btn("確認平倉").isDisabled(), true);
  assert.equal(await state("在途保留"), "2,000 股");
  await scenario.selectOption("paper");
  await btn("撤銷委託").click();
  await btn("返回").press("Enter");
  assert.equal(await state("在途保留"), "2,000 股");
  assert.equal(requests.length, 0);

  // Inject a rejected confirmation and verify no UI success or automatic retry.
  await page.route("**/api/offline/paper-operator/apply", route => route.fulfill({
    status: 409, contentType: "application/json", body: JSON.stringify({detail: "CONFIRMATION_MISMATCH"}),
  }), {times: 1});
  await btn("停止策略").click();
  await btn("確認停止策略").click();
  await page.getByRole("alert").waitFor();
  assert.equal(await state("策略"), "執行中");
  assert.equal(await history.count(), 0);
  assert.equal(requests.length, 1);

  const steps = [
    ["停止策略", "策略", "已停止"], ["減少委託量", "在途保留", "1,000 股"],
    ["撤銷委託", "在途保留", "0 股"], ["平倉", "紙上現金", "200,000 元"],
    ["登出", "模擬會話", "已登出"],
  ];
  for (const [index, [name, label, expected]] of steps.entries()) {
    await btn(name).press("Enter");
    assert.equal(requests.length, index + 1);
    await btn("確認" + name).press("Enter");
    await history.nth(index).waitFor();
    assert.equal(await state(label), expected);
  }
  assert.equal(await state("持股"), "0 股");
  await scenario.selectOption("unresolved");
  assert.equal(await state("在途保留"), "2,000 股");
  await scenario.selectOption("paper");
  assert.equal(await state("模擬會話"), "已登出");
  assert.equal(await history.count(), 5);
  assert.equal(requests.length, 6);
  assert(requests.every(req => req.method() === "POST" &&
    new URL(req.url()).pathname === "/api/offline/paper-operator/apply" &&
    req.postDataJSON().action === req.postDataJSON().confirmed_action));
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({confirmedPaperActions: 5, injectedRejection: 1,
    unconfirmedRequests: 0, finalCashTwd: 200000, finalShares: 0, viewport: 375, errors}));
} finally {
  await browser.close();
}
