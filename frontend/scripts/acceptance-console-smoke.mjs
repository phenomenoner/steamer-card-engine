import assert from "node:assert/strict";
import {chromium} from "playwright-core";

const base=new URL(process.env.STEAMER_V3_SMOKE_URL);
assert.equal(base.hostname,"127.0.0.1");
const browser=await chromium.launch({channel:"msedge"});
try {
  const page=await browser.newPage({viewport:{width:1280,height:800}});
  page.setDefaultTimeout(15000);
  const errors=[];
  page.on("pageerror",e=>errors.push(String(e)));
  // Intercept GET only. Never request a broker login.
  let calls=0, rejected=false;
  await page.route("**/api/offline/workshop/v3/acceptance*",async route=>{
    assert.equal(route.request().method(),"GET");
    const done=++calls>1;
    const id="f".repeat(32);
    const at="2026-12-15T09:00:00.012+08:00";
    const result={id,started:at,updated:at,mode:"readonly",phase:"R1",environment:"test-readonly",sdk:"2.1.4",
      status:done?"interrupted":"running",message:done?"程序中斷 · 退出碼 0x80000003。最後進度「正在登入」。":"正在登入",
      console:[{at,text:"-------------- OnLogonResponse() --------------"},...(done?[{at,text:"--- IsSucceed:False ReplyString:[已遮蔽]"}]:[])],checks:[]};
    if(rejected){
      result.status="fail";
      result.message="行情訂閱失敗";
      result.reference={update_date:"2026-12-14",fetched_at:at};
      result.checks=[
        {seq:3,id:"C09.scope.opening",title:"期初帳戶篩選",detail:"委託共 2 筆，本戶 0 筆，排除其他帳戶 2 筆。只核對本戶資料。",status:"pass",source:"session"},
        {seq:1,id:"C03.reference",title:"商品與當日參考價",detail:"台北 09:00:00 取得商品檔。",status:"pass",source:"session"},
        {seq:2,id:"C02.subscription",title:"行情訂閱",detail:"SW011 · 行情連線數已達上限，請確認其他 SuperPy 行情連線，釋出名額後再試。",status:"fail",source:"session"},
      ];
      result.subscription={requested:1,reported:0,matched:[]};
      result.quote_events=[{at,code:"SW011",text:"行情連線數已達上限"},{at,code:"SW003",text:"行情訂閱失敗"}];
    }
    await route.fulfill({json:{readonly:true,login_prompt:"isolated",active:done?null:id,history:[result],result}});
  });
  await page.goto(new URL("/#v3/acceptance",base).href);
  const log=page.getByRole("log",{name:"SDK 主控台輸出"});
  await log.getByText(/OnLogonResponse/).waitFor();
  await page.getByText(/0x80000003/).waitFor();
  assert.match(await log.innerText(),/09:00:00.012  --- IsSucceed:False/);
  assert.equal(await page.getByText("尚未確認登入結果").count(),1);
  assert.equal(await page.getByRole("button",{name:"匯出診斷包"}).isDisabled(),true);
  rejected=true;
  await page.getByRole("button",{name:"更新狀態"}).click();
  const market=page.getByRole("region",{name:"商品檔與行情"});
  await market.getByText(/上游日期 2026-12-14/).waitFor();
  assert.match(await market.innerText(),/SW011.*釋出名額/);
  assert.match(await market.innerText(),/整張 未確認/);
  assert.match(await page.getByRole("log",{name:"SDK 行情事件"}).innerText(),/SW003/);
  const scope=page.getByRole("region",{name:"帳戶篩選"});
  assert.match(await scope.innerText(),/本戶 0 筆，排除其他帳戶 2 筆/);
  await page.getByLabel("只看待處理").check();
  assert.equal(await scope.isVisible(),true);
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({calls,errors}));
}finally{await browser.close()}
