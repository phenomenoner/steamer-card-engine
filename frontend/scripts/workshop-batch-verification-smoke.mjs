// Use a disposable local V4 workshop. Do not attach to a running user workspace.
import assert from "node:assert/strict";
import {join} from "node:path";
import {chromium} from "playwright-core";

const base=new URL(process.env.STEAMER_V3_SMOKE_URL);
const out=process.env.STEAMER_SMOKE_OUTPUT;
assert.equal(base.protocol,"http:");
assert.equal(base.hostname,"127.0.0.1");
assert.ok(process.env.STEAMER_V3_SMOKE_DATA);
const browser=await chromium.launch({channel:"msedge"});
const page=await browser.newPage({viewport:{width:1280,height:850}});
page.setDefaultTimeout(15000);
const errors=[];
const posts=[];
page.on("pageerror",e=>errors.push(String(e)));
page.on("request",r=>{if(r.method()==="POST")posts.push(new URL(r.url()).pathname);});
const button=name=>page.getByRole("button",{name,exact:true});
async function invoke(name,path) {
  const [response]=await Promise.all([
    page.waitForResponse(r=>r.url().includes("/api/offline/workshop/v3/"+path)&&r.request().method()!=="GET"),
    button(name).click()
  ]);
  const result=await response.json();
  assert.ok(response.ok(),JSON.stringify(result).slice(0,200));
  return result;
}
async function shot(name) {
  await page.evaluate(()=>document.fonts.ready);
  const overflow=await page.evaluate(()=>[document.documentElement,...document.querySelectorAll(".studio-dialog[open],.branch-check,.branch-compare,.review-sheet")].filter(e=>e.clientWidth && e.scrollWidth>e.clientWidth+2).map(e=>[e.className,e.scrollWidth,e.clientWidth]));
  assert.deepEqual(overflow,[],name+" overflow");
  if(out) await page.screenshot({path:join(out,name+".png"),animations:"disabled"});
}
async function check() {
  const saved=await invoke("保存設定","profiles/");
  const preview=await invoke("預檢已保存設定","preflight");
  const proof=await invoke("驗證批次","verify-batch");
  assert.equal(proof.preview_id,preview.preview_id);
  assert.equal(proof.batch_plan_id,preview.plan.batch_plan_id);
  assert.equal(proof.revision,saved.revision);
  assert.equal(proof.baseline.resume_equal,true);
  assert.deepEqual(proof.baseline.failed_checks,[]);
  assert.equal(proof.case_count,22);
  assert.equal(proof.live,false);
  return proof;
}
try {
  await page.goto(base.origin+"/#v3");
  const search=page.getByLabel("搜尋策略組合");
  for(const id of ["tw-c12","tw-c13","tw-c21"]){
    await search.fill(id);
    await page.getByText("版本 1 · "+id,{exact:true}).waitFor();
    await button("加入實例").click();
  }
  await page.locator(".batch-tray a").click();
  await page.getByLabel("設定名稱").fill("分批成交與時間出場");
  for(const index of [0,1]){
    await button("調整參數").nth(index).click();
    await page.getByLabel("選擇卡牌").selectOption("entry");
    await page.getByLabel("委託張數（張）").fill("4");
    await button("完成調整").click();
  }
  const solo=await check();
  assert.equal(solo.verdict,"passed");
  await page.getByText("本機批次驗證通過",{exact:true}).waitFor();
  await page.getByText(/本批覆寫.*4 張/).waitFor();
  const pick=page.locator(".proof-picker select");
  await pick.selectOption("instance-3");
  const collision=page.locator(".batch-proof details").filter({hasText:"到期同時停損"});
  await collision.locator("summary").click();
  assert.match(await collision.innerText(),/選擇「停損」/);
  await shot("verification-time");
  const fetchFile=async name=>{
    const [download]=await Promise.all([page.waitForEvent("download"),button(name).click()]);
    const stream=await download.createReadStream();
    const chunks=[];
    for await (const bytes of stream)chunks.push(bytes);
    return JSON.parse(Buffer.concat(chunks).toString("utf8"));
  };
  const portable=await fetchFile("匯出離線輸入");
  assert.deepEqual(portable,solo.input);
  const importProbes=async (doc,status=200)=>{
    const [result]=await Promise.all([
      page.waitForResponse(r=>r.url().endsWith("/verify-batch")),
      page.locator(".probe-actions input").setInputFiles({
        name:"probe.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify(doc))
      })
    ]);
    assert.equal(result.status(),status);
    return await result.json();
  };
  portable.probes=[{id:"partial",steps:[{at:"09:01",price:"102"},{at:"09:02",price:"100",volume:1},{at:"09:03",price:"110"}],
    expect:{"instance-1":{orders:1,positions:{"DEMO-A":1}},"instance-2":{orders:2,sell_lots:1}}}];
  const checked=await importProbes(portable);
  assert.equal(checked.verdict,"passed");
  assert.equal(checked.probes[0].passed,true);
  await page.getByText(/自訂測例.*1 \/ 1 符合/).waitFor();
  assert.deepEqual(await fetchFile("下載驗證結果"),checked);
  portable.probes[0].expect["instance-2"].sell_lots=2;
  const wrong=await importProbes(portable);
  assert.equal(wrong.verdict,"failed");
  await page.getByText("批次驗證失敗",{exact:true}).waitFor();
  const bad=page.locator(".probe-failure");
  assert.equal(await bad.count(),1);
  assert.match(await bad.innerText(),/賣出張數[\s\S]+2[\s\S]+不符[\s\S]+1/);
  await bad.scrollIntoViewIfNeeded();
  await shot("verification-probe");
  const edited=structuredClone(portable);
  edited.profile.instances[0].overrides.entry.lots="8";
  const rejected=await importProbes(edited,409);
  assert.equal(rejected.diagnostic.code,"STALE_PREVIEW");
  await page.locator(".batch-proof [role=alert]").filter({hasText:"檔案與目前批次不同"}).waitFor();
  assert.equal(await page.locator(".batch-proof-stats").count(),0);
  const reset=await invoke("只跑自動測例","verify-batch");
  assert.deepEqual(reset,solo);
  await page.keyboard.press("Escape");
  await page.getByText("返回調整",{exact:true}).click();
  await page.getByRole("combobox",{name:"紙上帳戶"}).selectOption("shared");
  const shared=await check();
  assert.equal(shared.verdict,"incomplete");
  assert.ok(shared.members[1].differences>0);
  assert.notEqual(shared.batch_plan_id,solo.batch_plan_id);
  await page.getByText("仍有待核對項目",{exact:true}).waitFor();
  await pick.selectOption("instance-2");
  const different=page.locator(".batch-proof details").filter({hasText:"有差異"}).first();
  await different.locator("summary").click();
  await different.locator("table").scrollIntoViewIfNeeded();
  assert.match(await different.innerText(),/單獨[\s\S]+合跑/);
  const rows=(await different.locator("tbody tr").allInnerTexts()).map(row=>row.replace(/\s+/g," "));
  assert.match(rows[0],/逐筆成交.*09:02 買 4 張[\s\S]+09:03 買 2 張[\s\S]+09:04 買 2 張/);
  assert.match(rows[1],/子卡啟動.*09:02.*09:03/);
  assert.match(await different.innerText(),/可成交 4 張[\s\S]+本實例成交 0 張/);
  await shot("verification-shared");
  await page.setViewportSize({width:390,height:844});
  await different.locator("table").scrollIntoViewIfNeeded();
  await shot("verification-mobile");
  await page.keyboard.press("Escape");
  assert.equal(posts.some(p=>p.endsWith("/runs") || p.includes("/acceptance")),false);
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({solo:solo.verdict,shared:shared.verdict,case_count:solo.case_count,
    paths:solo.paths.length,differences:shared.members.map(m=>m.differences),errors}));
} catch (error) {
  console.error((await page.locator("body").innerText()).slice(-720).replace(/\n/g," "));
  throw error;
} finally {
  await browser.close();
}
