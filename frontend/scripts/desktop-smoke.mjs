// Called only by tools/verify_steamer_desktop.py against its isolated WebView2.
import assert from "node:assert/strict";
import {join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {chromium} from "playwright-core";

const [mode, port, debugPort, out] = process.argv.slice(2);
assert.ok(["catalog", "acceptance", "busy"].includes(mode));
assert.ok(/^\d+$/.test(port) && /^\d+$/.test(debugPort));
const base = "http://127.0.0.1:" + port;
const endpoint = "http://127.0.0.1:" + debugPort;
let browser;
for (let n = 0; n < 80; n++) {
  if (await fetch(endpoint + "/json/version", {signal: AbortSignal.timeout(500)}).then(r => r.ok, () => false)) {
    browser = await chromium.connectOverCDP(endpoint, {timeout: 4000});
    break;
  }
  await delay(250);
}
assert.ok(browser, "Tauri WebView2 did not start");
const result = {mode};
try {
  const context = browser.contexts()[0];
  const page = context.pages()[0] ?? await context.waitForEvent("page", {timeout: 6000});
  page.setDefaultTimeout(25000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const button = name => page.getByRole("button", {name, exact: true});
  const capture = () => page.screenshot({path: join(out, mode + ".png"), animations: "disabled"});
  if (mode === "busy") {
    await page.waitForURL(url => url.hostname === "tauri.localhost" && url.hash === "#busy", {timeout:125000});
    await capture();
    await page.getByText("本機連接埠已在使用中", {exact: true}).waitFor();
    result.refused = true;
  } else {
    await page.waitForURL(base + (mode === "catalog" ? "/#v3" : "/#v3/acceptance"),{timeout:125000});
    result.bridge = await page.evaluate(() => Boolean(window.__TAURI__));
    assert.equal(result.bridge, false);
    if (mode === "catalog") {
      await page.getByLabel("搜尋策略組合").fill("tw-c15");
      await page.getByText("版本 1 · tw-c15", {exact: true}).waitFor();
      const [reply] = await Promise.all([
        page.waitForResponse(r => r.url() === base + "/api/offline/workshop/v3/verify" && r.request().method() === "POST"),
        button("驗證分支").click(),
      ]);
      const proof = await reply.json();
      assert.ok(reply.ok());
      assert.equal(proof.verdict, "passed");
      assert.equal(proof.generator.schema, "steamer-card-scenarios/v2");
      result.strategy = "tw-c15";
      result.verdict = proof.verdict;
      const item = page.locator(".branch-check details").filter({hasText: "首次觸發未成交"});
      await item.locator("summary").click();
      await item.locator(".branch-body").scrollIntoViewIfNeeded();
      assert.match(await item.innerText(), /2026-12-10 09:04/);
      await capture();
      await page.keyboard.press("Escape");
      await page.getByRole("link", {name: "驗收中心", exact: true}).click();
    }
    await button("登入並唯讀驗收").waitFor();
    result.acceptance = true;
    if (mode === "acceptance") {
      await capture();
      assert.equal(await page.locator(".studio-bar .env-pill").innerText(),"交易須另行確認");
      const requests = [];
      page.on("request", r => {
        if (r.url().includes("/acceptance/trade/")) requests.push(r.url().split("/").pop());
      });
      const quick=page.getByRole("region",{name:"單輪成交驗收"});
      const slotURL=base+"/api/offline/workshop/v3/acceptance";
      const startURL="**/acceptance/trade/start";
      const previewURL="**/acceptance/trade/preview";
      const preset={preset:"20261211-TWSE-6116",station:"production",case:"B",symbol:"6116",
        limit:"11.30",trigger:null,profit:2,loss:2,hold:30,cash:11500,budget:500,turnover:25000,
        attempts:1,expiry:"book"};
      const day="2026-12-11";
      const startPayloads=[];
      // No real start is ever sent, even when the actual server day is eligible.
      await page.route(startURL,async r=>{
        startPayloads.push(r.request().postDataJSON());
        await r.fulfill({status:409,json:{detail:"離線測試已攔截啟動"}});
      });
      const realReply=page.waitForResponse(r=>r.url()===slotURL&&r.request().method()==="GET");
      await button("更新狀態").click();
      const actual=await (await realReply).json();
      if(actual.trading?.window?.day===day){
        const slot=actual.trading.window;
        assert.deepEqual(actual.trading.preset??actual.trading.upcoming,preset);
        await quick.waitFor();
        assert.equal(await quick.getByRole("button").isEnabled(),slot.phase==="open"&&slot.admitted&&!slot.used);
        assert.match(await quick.innerText(),/6116 彩晶/);
        assert.match(await quick.innerText(),/500 元/);
        assert.match(await quick.innerText(),/按住本機確認鍵 1 秒/);
        await quick.scrollIntoViewIfNeeded();
        await page.screenshot({path:join(out,"quick.png"),animations:"disabled"});
        result.localWindow=slot.phase;
      }
      // Drive the day change with fixture GETs. A status refresh must never
      // initiate authentication. Both POST responses below stay in WebView2.
      let reads=0,stage="before",fixture="mismatch";
      await page.route(slotURL,async r=>{
        ++reads;
        const before=stage==="before";
        await r.fulfill({json:{...actual,trading:{
          desktop:true,today:before?"2026-12-10":day,pending:null,
          [before?"upcoming":"preset"]:preset,presetEstimate:{reserve:224},
          window:{day,phase:before?"before":stage==="ended"?"ended":"open",
            supervised:true,admitted:stage!=="unavailable",reviewed:stage==="unavailable",used:stage==="used"?1:0,refreshIn:before?1:null}
        }}});
      });
      const previews=[];
      await page.route(previewURL,async r=>{
        previews.push(r.request().postDataJSON());
        await r.fulfill({json:{day,plan:fixture==="mismatch"?{...preset,limit:"11.35"}:preset,
          rehearsal:["cancel","profit","stop","timeout","book"],blocked:fixture==="blocked"?["離線測試已擋下預檢"]:[],
          token:"fake-preview-only"}});
      });
      const state=async (key,label)=>{
        stage=key;
        await button("更新狀態").click();
        await button(label).waitFor();
        assert.ok(await button(label).isDisabled());
      };
      await state("before","尚未到進場時段");
      await quick.getByText("本人在場 · 限本日一輪").waitFor();
      stage="unavailable";
      await button("正式站暫未開放").waitFor();
      assert.ok(reads>=2);
      await state("ended","進場時段已結束");
      await state("used","今日已進場");
      assert.deepEqual(requests,[]);
      stage="open";
      await button("更新狀態").click();
      await button("一鍵預檢 6116").waitFor();
      assert.match(await quick.innerText(),/尚無獨立覆驗通過紀錄/);
      await button("一鍵預檢 6116").click();
      await page.getByText("今日設定已變動，請更新狀態後再試。",{exact:true}).waitFor();
      fixture="blocked";
      await button("一鍵預檢 6116").click();
      await page.getByText("離線測試已擋下預檢",{exact:true}).waitFor();
      assert.deepEqual(startPayloads,[]);
      fixture="match";
      await button("一鍵預檢 6116").evaluate(el=>{el.click();el.click()});
      await page.getByText("離線測試已攔截啟動",{exact:true}).waitFor();
      assert.deepEqual(previews,[preset,preset,preset]);
      assert.deepEqual(startPayloads,[{token:"fake-preview-only"}]);
      assert.deepEqual(requests,["preview","preview","preview","start"]);
      await page.unroute(previewURL);
      await page.unroute(slotURL);
      requests.length=0;
      result.quickPreview={calendar:"fixture",autoStart:0,interceptedStarts:startPayloads.length,
        priceMismatch:true,blocked:true,duplicateClick:true};
      await button("更新狀態").click();
      await button("設定交易驗收").click();
      const form = page.getByRole("form", {name:"交易驗收設定"});
      const input = name => form.locator('input[name="'+name+'"]');
      const fill = async () => {
        for (const [name, value] of Object.entries({
          symbol:"1234", limit:"10.20", cash:"12000", budget:"500", turnover:"25000"
        })) await input(name).fill(value);
      };
      await fill();
      await button("離線演練與試算").click();
      const review = page.getByRole("region", {name:"本輪驗收預覽"});
      await review.getByText("本機演練通過").waitFor();
      assert.match(await review.innerText(), /221 元/);
      await review.scrollIntoViewIfNeeded();
      await page.screenshot({path:join(out,"test-preview.png"), animations:"disabled"});
      await form.getByLabel("驗收站別").selectOption("production");
      assert.equal(await input("symbol").inputValue(), "");
      assert.equal(await input("budget").inputValue(), "");
      assert.equal(await review.count(), 0);
      assert.equal(await form.getByLabel("驗收案例").locator("option").count(), 2);
      await form.getByLabel("驗收案例").selectOption("C");
      await fill();
      await input("trigger").fill("10.10");
      await button("離線演練與試算").click();
      await review.getByText("條件未成立", {exact:true}).waitFor();
      await review.scrollIntoViewIfNeeded();
      await page.screenshot({path:join(out,"production-preview.png"), animations:"disabled"});
      assert.deepEqual(requests, ["preview", "preview"]);
      assert.equal(await page.locator(".ac-center").evaluate(el=>el.scrollWidth > el.clientWidth+2), false);
      result.offlineTradePreviews = requests.length;
      await button("收合設定").click();
      page.once("dialog", dialog => {
        assert.match(dialog.message(), /關閉此工作台/);
        return dialog.accept();
      });
      const [reply] = await Promise.all([
        page.waitForResponse(r => r.url() === base + "/api/offline/workshop/v3/service/shutdown"),
        button("關閉服務").click(),
      ]);
      assert.ok(reply.ok());
      result.shutdown = true;
    }
  }
  assert.deepEqual(errors, []);
  console.log(JSON.stringify(result));
} finally {
  await browser.close();
}
