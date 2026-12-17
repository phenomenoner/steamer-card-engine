// Only synthetic / offline mode, never request a brokerage session.
import assert from "node:assert/strict";
import {join} from "node:path";
import {chromium} from "playwright-core";
const base=new URL(process.env.STEAMER_V3_SMOKE_URL);
assert.equal(base.protocol,"http:");
assert.equal(base.hostname,"127.0.0.1");
assert.ok(process.env.STEAMER_V3_SMOKE_DATA);
const out=process.env.STEAMER_SMOKE_OUTPUT;
const browser=await chromium.launch({channel:"msedge"});
try {
 const page=await browser.newPage({viewport:{width:1280,height:800},acceptDownloads:true});
 const errors=[];
 page.on("pageerror",e=>errors.push(String(e)));
 page.setDefaultTimeout(15000);
 const button=name=>page.getByRole("button",{name,exact:true});
 const shot=async name=>{await page.screenshot({path:join(out,name+".png"),fullPage:true})};
 await page.goto(new URL("/#v3/acceptance",base).href);
 await page.route("**/api/offline/workshop/v3/acceptance",async route=>{
   const request=route.request();
   if(request.method()==="POST"&&request.postDataJSON()?.mode!=="offline"){
     errors.push("unexpected non-offline acceptance request");
     return route.abort();
   }
   return route.continue();
 });
 await button("開始離線驗收").waitFor();
 if(process.env.STEAMER_ACCEPTANCE_LOGIN==="0")assert.equal(await button("登入並唯讀驗收").count(),0);
 else await button("登入並唯讀驗收").waitFor();
 await button("開始離線驗收").click();
 await button("停止驗收").waitFor();
 await button("停止驗收").click();
 await button("開始離線驗收").waitFor({timeout:30000});
 await button("開始離線驗收").click();
 await page.locator(".ac-state.ac-running").waitFor();
 await page.reload();
 await page.locator(".ac-state.ac-pass,.ac-state.ac-missing,.ac-state.ac-fail,.ac-state.ac-interrupted").waitFor({timeout:180000});
 await shot("center");
 const state=await page.locator(".ac-state").innerText();
 console.log(state);
 assert.match(state,/通過 · /);
 await page.locator(".ac-line").filter({hasText:"C08.sdk"}).waitFor();
 for(const key of ["C07.synthetic","D02.synthetic"])await page.locator(".ac-line").filter({hasText:key}).waitFor();
 const download=page.waitForEvent("download");
 await button("匯出診斷包").click();
 await (await download).saveAs(join(out,"support.zip"));
 await page.getByLabel("只看待處理").check();
 assert.equal(await page.locator(".ac-line").count(),0);
 await page.getByLabel("只看待處理").uncheck();
 await page.setViewportSize({width:390,height:844});
 await shot("center-narrow");
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
 assert.deepEqual(errors,[]);
 console.log(JSON.stringify({browser:browser.version(),checks:await page.locator(".ac-line").count(),errors}));
}finally{await browser.close()}
