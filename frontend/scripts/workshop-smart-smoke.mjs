// Use a new local V4 engine with synthetic inputs and a disposable data directory.
import assert from "node:assert/strict";
import {join} from "node:path";
import {chromium} from "playwright-core";

const base=new URL(process.env.STEAMER_V3_SMOKE_URL);
assert.equal(base.protocol,"http:");
assert.equal(base.hostname,"127.0.0.1");
assert.ok(process.env.STEAMER_V3_SMOKE_DATA,"Use a disposable engine");
const out=process.env.STEAMER_SMOKE_OUTPUT;
const browser=await chromium.launch({channel:"msedge"});
const context=await browser.newContext({viewport:{width:1280,height:800}});
const page=await context.newPage();
const prefix="/api/offline/workshop/v3";
page.setDefaultTimeout(8000);
const errors=[];
page.on("pageerror",e=>errors.push(String(e)));
const button=name=>page.getByRole("button",{name,exact:true});
const click=name=>button(name).click();
const response=(suffix,method="POST")=>page.waitForResponse(r=>new URL(r.url()).pathname.endsWith(suffix)&&r.request().method()===method);
async function invoke(label,path,method="POST"){
  const [r]=await Promise.all([response(path,method),click(label)]);
  const result=await r.json();
  assert.ok(r.ok(),JSON.stringify(result).slice(0,300));
  return result;
}
async function shot(name){
  await page.evaluate(()=>document.fonts.ready);
  const overflow=await page.evaluate(()=>[document.documentElement,...document.querySelectorAll(".v3,.settings-layout,.rd-content,.run-desk,.form-sheet,.batch-tray,.review-sheet,.studio-dialog[open]")].filter(e=>e.clientWidth&&e.scrollWidth>e.clientWidth+2).map(e=>[e.className,e.scrollWidth,e.clientWidth]));
  if(out)await page.screenshot({path:join(out,name+".png"),animations:"disabled"});
  assert.deepEqual(overflow,[],name+" overflow "+JSON.stringify(overflow));
}
const save=async()=>{
  const [r]=await Promise.all([page.waitForResponse(r=>r.request().method()==="PUT"&&r.url().includes(prefix+"/profiles/")), click("保存設定")]);
  assert.ok(r.ok());
  return r.json();
};
const check=()=>invoke("預檢已保存設定","/preflight");
const start=()=>invoke("啟動紙上執行","/runs");

try {
  const [res]=await Promise.all([response(prefix+"/catalog","GET"),page.goto(base.origin+"/#v3")]);
  const catalog=await res.json();
  const examples=catalog.decks.filter(r=>/^tw-c\d\d$/.test(r.deck.id));
  assert.equal(examples.length,30);
  assert.equal(catalog.broker.live,false);
  assert.equal(catalog.decks.find(r=>r.deck.id==="depth").broker.supported,false);
  assert.equal(catalog.cards.filter(c=>c.source==="smart-tw").length,32);
  assert.ok(catalog.decks.find(r=>r.deck.id==="entry-oco")?.broker.branch_verification);
  for(const row of examples){
    assert.equal(row.status,"available");
    assert.equal(row.broker.branch_verification,true,row.deck.id);
    assert.equal(row.evidence.validated,true);
    assert.ok(row.evidence.result);
  }
  const family=page.getByLabel("篩選策略類別");
  const query=page.getByLabel("搜尋策略組合");
  await family.selectOption("smart");
  assert.equal(await page.locator(".library-list .small-count").innerText(),"31");
  await query.fill("entry-oco");
  const verification=await invoke("驗證分支",prefix+"/verify");
  assert.equal(verification.verdict,"passed");
  assert.equal(verification.cases.length,6);
  await page.getByText("6 / 6 項符合預期",{exact:true}).waitFor();
  const reversal=page.locator(".branch-check details").filter({hasText:"觸發後反轉"});
  await reversal.locator("summary").click();
  assert.match(await reversal.innerText(),/尚有 1 張/);
  await shot("branch-check");
  await page.setViewportSize({width:390,height:844});
  await shot("branch-mobile");
  await page.setViewportSize({width:1280,height:800});
  await page.keyboard.press("Escape");
  await query.fill("tw-c11");
  await page.getByText("版本 1 · tw-c11",{exact:true}).waitFor();
  const cross=await invoke("驗證分支",prefix+"/verify");
  assert.equal(cross.verdict,"passed");
  const trade=page.locator(".branch-check details").filter({hasText:"跨標的進場"});
  await trade.locator("summary").click();
  await trade.locator(".branch-body").scrollIntoViewIfNeeded();
  assert.match(await trade.innerText(),/A 與 B 八條件全數成立，委託目標 DEMO-C/);
  await shot("verification-cross");
  await page.keyboard.press("Escape");
  for(const [id,label,detail,file] of [
    ["tw-c15","首次觸發未成交","2026-12-10 09:04","schedule"],
    ["tw-c22","零股達標只預覽","預覽股數　100 股","odd"],
    ["tw-c28","換股後再達標","09:06 DEMO-B","rolling"],
    ["tw-c30","持倉回落與風險事件","DEMO-A 失聯","risk"],
  ]){
    await query.fill(id);
    await page.getByText("版本 1 · "+id,{exact:true}).waitFor();
    const proof=await invoke("驗證分支",prefix+"/verify");
    assert.equal(proof.verdict,"passed",id);
    assert.equal(proof.generator.schema,"steamer-card-scenarios/v2");
    const item=page.locator(".branch-check details").filter({hasText:label});
    await item.locator("summary").click();
    await item.locator(".branch-body").scrollIntoViewIfNeeded();
    assert.ok((await item.innerText()).includes(detail),id);
    assert.equal(await item.locator(".mismatch").count(),0);
    await shot("auto-"+file);
    if(id==="tw-c28"){
      await page.setViewportSize({width:390,height:844});
      await item.locator("summary").scrollIntoViewIfNeeded();
      assert.ok(await page.locator(".branch-check").evaluate(el=>el.scrollWidth<=el.clientWidth+1));
      await shot("auto-rolling-mobile");
      await page.setViewportSize({width:1280,height:800});
    }
    await page.keyboard.press("Escape");
  }
  await query.fill("");
  await family.selectOption("母子單");
  assert.equal(await page.locator(".deck-choice").count(),2);
  await shot("smart-family");
  await family.selectOption("smart");
  await query.fill("MS_Spider");
  assert.equal(await page.locator(".deck-choice").count(),2);
  await click("查看接線與效果");
  await page.getByText("母單成交進度",{exact:true}).first().waitFor();
  await page.keyboard.press("Escape");
  for(const [key,id] of [["Spider",11],["TW-C15",15],["tw-c30",30]]){
    await query.fill(key);
    await page.getByText("版本 1 · tw-c"+id,{exact:true}).waitFor();
    await click("加入實例");
  }
  await page.locator(".batch-tray a").click();
  const source=page.getByRole("combobox",{name:"資料來源"});
  assert.equal(await source.inputValue(),"superpy-sim");
  await source.selectOption("synthetic");
  assert.ok(await button("保存設定").isDisabled());
  await source.selectOption("superpy-sim");
  await button("調整參數").nth(1).click();
  await page.getByLabel("選擇卡牌").selectOption("schedule");
  await page.getByLabel("每日上限（張）").fill("2");
  await click("完成調整");
  const saved=await save();
  assert.equal(saved.profile.instances[1].overrides.schedule.daily,"2");
  const preview=await check();
  assert.equal(preview.plan.broker.live,false);
  await page.getByText(/已核對卡牌與參數/).waitFor();
  await shot("superpy-preview");
  const checked=await invoke("驗證批次",prefix+"/verify-batch");
  assert.equal(checked.verdict,"passed");
  assert.equal(checked.batch_plan_id,preview.plan.batch_plan_id);
  assert.equal(checked.members[1].effective.schedule.daily,"2");
  assert.ok(checked.members[1].cases.length>1);
  assert.ok(checked.members[1].cases.every(c=>c.expected.orders.every(o=>o[1]<=2)));
  assert.equal(checked.baseline.resume_equal,true);
  await page.getByText("本機批次驗證通過",{exact:true}).waitFor();
  await page.getByRole("combobox",{name:"查看實例"}).selectOption(checked.members[1].id);
  await page.locator(".proof-member details").filter({hasText:"首次觸發未成交"}).locator("summary").click();
  await shot("auto-batch");
  await page.keyboard.press("Escape");
  const initial=await start();
  const run=await invoke("跑完剩餘回放","/control");
  assert.equal(run.state.status,"completed");
  assert.equal(run.state.brokerMutations,0);
  const orders=Object.values(run.state.ledger.orders);
  assert.equal(orders.length,3);
  const reports=run.state.ledger.superpy.reports;
  assert.equal(reports.filter(r=>r.kind==="ExecReport").length,2);
  await page.locator(".broker-reports summary").click();
  await page.locator(".broker-reports").getByText(/IOC 委託確認/).first().waitFor();
  await shot("superpy-reports");
  await page.locator(".broker-reports summary").click();
  assert.ok(orders.some(o=>o.symbol==="DEMO-C"&&o.filled_lots===1));
  await page.getByText("條件明細（8 / 8）").click();
  await page.getByText(/DEMO-B · 行情新鮮度/).waitFor();
  await page.getByText(/2026-12-10 09:04 · 排程 2 張，成交 2 張/).waitFor();
  await shot("smart-run");
  const [read]=await Promise.all([response("/runs/"+initial.id,"GET"),page.reload()]);
  const restored=await read.json();
  assert.equal(restored.state.status,"completed");
  assert.deepEqual(restored.state.ledger.superpy.reports,reports);
  await page.getByText("通知紀錄（6）").click();
  await page.getByText(/09:15 DEMO-A · 待核對/).waitFor();
  await page.setViewportSize({width:390,height:844});
  await page.getByText(/09:15 DEMO-A · 待核對/).scrollIntoViewIfNeeded();
  await shot("smart-narrow");
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({examples:examples.length,cards:catalog.cards.length,orders:orders.length,reports:reports.length,status:run.state.status,
    brokerMutations:run.state.brokerMutations,errors}));
} catch(error) {
  console.error((await page.locator("body").innerText()).slice(-650).replace(/\n/g," "));
  throw error;
} finally {
  await browser.close();
}
