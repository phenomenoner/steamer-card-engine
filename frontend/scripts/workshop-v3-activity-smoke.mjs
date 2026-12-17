import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {join} from "node:path";
import {chromium} from "playwright-core";

// Use a fresh disposable packaged engine. With CDP supplied, verify the same work on both clients.
const bundle=process.env.STEAMER_V3_PACKAGE, data=process.env.STEAMER_V3_SMOKE_DATA;
assert.ok(bundle&&data);
const base=new URL(process.env.STEAMER_V3_SMOKE_URL||"http://127.0.0.1:8000");
assert.equal(base.protocol,"http:");assert.equal(base.hostname,"127.0.0.1");
const cdp=process.env.STEAMER_V3_SMOKE_WEBVIEW;
if(cdp)assert.equal(new URL(cdp).origin,"http://127.0.0.1:19132");
const output=process.env.STEAMER_OFFICE_SCREENSHOTS;
const python=join(bundle,"python","python.exe");
function author(action,args=[],document,expected=0){
 const result=spawnSync(python,["-B","-m","steamer_card_engine.workshop_v3_cli","--data-dir",data,"--port",base.port,"--role","author",action,...args],{cwd:bundle,input:document===undefined?"":JSON.stringify(document),encoding:"utf8",windowsHide:true});
 assert.equal(result.status,expected,result.stderr||result.stdout);
 return JSON.parse(result.stdout);
}
const response=await fetch(new URL("/api/offline/workshop/v3/session",base),{method:"POST",headers:{Origin:base.origin,"Content-Type":"application/json"},body:"{}"});
assert.ok(response.ok);
assert.equal((await response.json()).token,readFileSync(join(data,"operator.token"),"ascii").trim());
assert.deepEqual(author("activity").jobs,[],"requires a fresh test directory");
const browser=await chromium.launch({channel:"msedge",headless:true});
let native;
try{
 const web=await browser.newPage({viewport:{width:1280,height:720}});
 await web.goto(new URL("/#v3/settings",base).href);
 const pages=[web];
 if(cdp){native=await chromium.connectOverCDP(cdp);const n=native.contexts()[0].pages().find(x=>x.url().includes("tauri.localhost"));assert.ok(n);pages.push(n);}
 const errors=[];
 for(const p of pages){p.on("pageerror",e=>errors.push(e.message));await p.getByRole("button",{name:"Agent 辦公室 · 活動紀錄"}).waitFor();assert.equal(await p.locator(".office-pop").count(),0);}
 await web.getByLabel("設定名稱").fill("尚未保存的編輯");
 await web.getByLabel("設定名稱").focus();
 const title="調整流動性篩選與紙上進場門檻",id=author("work-begin",["--title",title]).id,link=["--work-id",id];
 for(const p of pages){await p.locator(".office-pop").getByText(title,{exact:true}).waitFor();await p.locator(".office-meta").getByText("正在製作草稿").waitFor();}
 assert.ok(await web.getByLabel("設定名稱").evaluate(e=>e===document.activeElement));
 const scene=web.locator(".office-scene");const first=await scene.evaluate(c=>c.toDataURL());
 await web.waitForFunction(data=>document.querySelector(".office-scene").toDataURL()!==data,first);
 if(output){await web.screenshot({path:join(output,"web-working.png")});if(pages[1])await pages[1].screenshot({path:join(output,"tauri-working.png")});}
 await web.emulateMedia({reducedMotion:"reduce"});
 const still=await scene.evaluate(c=>c.toDataURL());
 await new Promise(resolve=>setTimeout(resolve,430));assert.equal(await scene.evaluate(c=>c.toDataURL()),still);
 await web.getByRole("button",{name:"收合辦公室"}).click();
 const deck=structuredClone(author("catalog").decks.find(x=>x.deck.id==="conditions"&&x.deck.version===1).deck);
 deck.version=2;deck.name="流動性觀察 · 調整進場門檻";
 const entry=deck.cards.find(n=>n.card==="touch");entry.values.price="103";entry.values.lots="2";
 author("work-pulse",["--id",id]);
 author("compile",link,deck);author("dry-run",link,deck);
 const result=author("propose",link,deck);assert.ok(result.evidence.validated);
 assert.equal(await web.getByLabel("設定名稱").inputValue(),"尚未保存的編輯");
 await web.getByRole("button",{name:"Agent 辦公室 · 活動紀錄"}).waitFor();
 assert.equal(await web.locator(".office-pop").count(),0,"stay collapsed");
 await web.getByRole("button",{name:"Agent 辦公室 · 活動紀錄"}).click();
 for(const p of pages){
   await p.locator(".office-meta").getByText("新版已上架").waitFor();
   await p.locator(".office-pop").getByRole("link",{name:"查看這個組合版本"}).click();
   await p.locator(".v3-card").getByRole("heading",{name:deck.name,exact:true}).waitFor();
   await p.locator(".v3-card").getByText("版本 2 · conditions",{exact:true}).waitFor();
 }
 const invalid=structuredClone(deck);invalid.version=3;invalid.cards[0].card="unavailable-sample";
 const rejected=author("propose",[],invalid,1);assert.ok(rejected.diagnostic?.code);
 for(const p of pages){await p.locator(".office-meta").getByText("工作未完成").waitFor();assert.equal(await p.locator(".office-pop a").count(),0);}
 const records=author("activity").jobs;const published=records.find(j=>j.id===id);
 assert.deepEqual(published.trail,["drafting","compiling","drafting","testing","drafting","testing","publishing","published"]);
 assert.ok(!author("catalog").decks.some(r=>r.deck.id==="conditions"&&r.deck.version===3));
 assert.deepEqual(errors,[]);
 console.log(JSON.stringify({clients:pages.length===2?["web","tauri-webview2"]:["web"],id,work:published.title,trail:published.trail,version:published.version,failedCode:rejected.diagnostic.code,preservedDraft:true,noFocusSteal:true,reducedMotion:true,hotLoaded:true}));
}finally{await native?.close();await browser.close();}
