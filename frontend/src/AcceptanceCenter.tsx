import {useEffect, useRef, useState} from "react";
import {api, type Json} from "./workbenchV3Api";
import "./acceptance.css";
import {TradeAcceptance, TradeResult} from "./TradeAcceptance";

const labels:Record<string,string>={running:"執行中",pass:"通過",missing:"缺證",fail:"失敗",stopped:"已停止",interrupted:"已中斷"};
const evidence:Record<string,string>={fixture:"本機模擬",sdk:"SDK 契約",session:"登入會話",local:"本機",test:"測試站",production:"正式站實單"};
const modes:Record<string,string>={offline:"離線",readonly:"唯讀",trade:"交易驗收",recover:"唯讀復原"};
const stations:Record<string,string>={"production-readonly":"正式站唯讀","test-readonly":"測試站唯讀",test:"測試站",production:"正式站"};
const timestamp=(s?:string)=>s?.replace("T"," ").slice(0,19)??"—";

export function tradingLabel(view:Json){
  if(view.active&&view.result?.mode==="trade"){
    if(!view.result.trade_enabled)return "交易預檢中";
    return view.result.environment==="production"?"正式站實單驗收中":"測試站驗收中";
  }
  if(view.active&&view.result?.mode==="recover")return "唯讀查核中";
  return view.trading?.pending||view.trading?.blocked?"交易待核對":"";
}

export default function AcceptanceCenter({onTrading}:{onTrading?:(label:string)=>void}){
  const [view,setView]=useState<Json>();
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  const [closed,setClosed]=useState(false);
  const [onlyIssues,setOnlyIssues]=useState(false);
  const seq=useRef(0);
  const row=view?.result;
  useEffect(()=>{if(view)onTrading?.(tradingLabel(view))},[view,onTrading]);
  const checks:Json[]=row?.checks??[];
  const active=view?.active;
  const log=useRef<HTMLPreElement>(null);
  const lines:Json[]=row?.console??[];
  const reference=checks.find(c=>c.id==="C03.reference");
  const subscription=checks.find(c=>c.id==="C02.subscription");
  const quoteEvents:Json[]=row?.quote_events??[];
  const failure=quoteEvents.find(e=>e.code==="SW011")??quoteEvents.find(e=>e.code!=="SW000");
  const login=checks.find(c=>c.id==="C01.login");
  const account=checks.find(c=>c.id==="C01.session"||c.id==="C04.account");
  const scopeNotes=checks.filter(c=>c.id.startsWith("C09.scope."));
  const scopeChanged=checks.find(c=>c.id==="C09.account"&&c.status==="fail");
  const loginStatus=scopeChanged?"登入成功 · 帳戶核對異常":account?.status==="pass"?"登入成功 · 帳戶已核對"
    :login?.status==="pass"?(account?.status==="fail"?"登入成功 · 選帳失敗":"登入成功 · 帳戶未核對")
    :account?.status==="fail"?"登入未完成":["R1","R3"].includes(row?.phase)?"尚未確認登入結果":"等待離線檢查";
  useEffect(()=>{if(log.current)log.current.scrollTop=log.current.scrollHeight},[row?.id,lines[lines.length-1]?.at]);
  const running=!!active;
  const count=(status:string)=>checks.filter(c=>c.status===status).length;
  async function read(id?:string){
    const n=++seq.current;
    try{
      const next=await api.acceptance(id);
      if(seq.current===n){setView(next);setError("")}
    }catch(e){if(seq.current===n)setError((e as Error).message)}
  }
  useEffect(()=>{void read();return ()=>{++seq.current}},[]);
  useEffect(()=>{
    if(!running||busy)return;
    const timer=setTimeout(()=>void read(),1100);
    return ()=>clearTimeout(timer);
  },[view,running,busy,error]);
  async function action(kind:string){
    ++seq.current;
    setBusy(true);setError("");
    try{
      if(kind==="close"){
        await api.closeCenter();
        setClosed(true);
      }else if(kind==="export"){
        const {content}=await api.support(row.id);
        const href=URL.createObjectURL(new Blob([Uint8Array.from(atob(content),c=>c.charCodeAt(0))],{type:"application/zip"}));
        const link=document.createElement("a");
        link.download="Steamer-"+row.id+"-support.zip";link.href=href;link.click();
        setTimeout(()=>URL.revokeObjectURL(href),30000);
      }else{
        setOnlyIssues(false);
        setView(await (kind==="stop"?api.stopAcceptance(active):api.startAcceptance(kind)));
      }
    }catch(e){setError((e as Error).message)}
    finally{setBusy(false)}
  }
  if(closed)return <section className="ac-center sheet" role="status">已要求關閉本機服務，可以關閉此分頁。下次請以 Start-Acceptance.cmd 啟動。</section>
  return <section className="ac-center sheet">
    <div className="ac-top">
      <div><h2>SuperPy 整合驗收</h2><p>離線先跑 30 組智慧單，再檢查回報歸屬、對帳、復原、短碼及 SDK 契約。</p>
        <p>{view?.readonly?"唯讀驗收請在本機視窗登入，從 SDK 清單選擇證券帳戶。行情訂閱成功後觀察 60 秒，最後自動登出。":"要連線查詢，請從 Start-Acceptance-Window.cmd 啟動專用工作台。"}</p>
      </div>
      <div className="ac-actions">
        {running&&row?.status!=="running"?<span>正在結束驗收程序…</span>:running?<button className="ac-stop" disabled={busy} onClick={()=>void action("stop")}>停止驗收</button>:<>
          <button className="primary" disabled={busy||!view||!!error} onClick={()=>void action("offline")}>開始離線驗收</button>
          {view?.readonly&&<button disabled={busy||!!error||view.login_prompt!=="isolated"} onClick={()=>void action("readonly")}>登入並唯讀驗收</button>}
        </>}
      </div>
    </div>
    {view?.trading&&<TradeAcceptance info={view.trading} active={running} disabled={busy||!!error}
      onStart={next=>{++seq.current;setOnlyIssues(false);setError("");setView(next)}} onRefresh={()=>void read()}/>}
    <div className="ac-toolbar"><label>最近驗收
      <select value={row?.id??""} aria-label="最近驗收" disabled={running||busy||!row} onChange={e=>{setOnlyIssues(false);void read(e.target.value)}}>
        {!row&&<option value="">尚無紀錄</option>}
        {view?.history.map((h:Json)=><option key={h.id} value={h.id}>{timestamp(h.started)} · {modes[h.mode]??"驗收"} · {labels[h.status]}</option>)}
      </select></label>
      <button disabled={busy} onClick={()=>void read(running?undefined:row?.id)}>更新狀態</button>
      <button disabled={!row?.exportable||busy} onClick={()=>void action("export")}>匯出診斷包</button>
      {view?.readonly&&<button className="subtle" disabled={running||busy} onClick={()=>{if(window.confirm("關閉此工作台的本機服務？其他分頁也會中斷。"))void action("close")}}>關閉服務</button>}
    </div>
    {view?.readonly&&view.login_prompt!=="isolated"&&<p role="alert" className="ac-error">這個服務仍在使用舊版登入視窗。請開啟 Start-Acceptance-Window.cmd 使用新版。</p>}
    {error&&<p role="alert" className="ac-error">{error} 請更新狀態確認結果。</p>}
    {row?<div className="ac-result">
      <div role="status" className={"ac-state ac-"+row.status}>
        <b>{labels[row.status]} · {row.phase}</b><span>{row.message}</span>
      </div>
      <div className="ac-meta"><span>編號 {row.id}</span><span>{stations[row.environment]??"本機檢查"} · {modes[row.mode]} · SDK {row.sdk??"待核對"}</span>
        <span>更新 {timestamp(row.updated)}</span></div>
      {row.trade&&<TradeResult state={row.trade} status={row.status}/>}
      {row.mode!=="offline"&&<section aria-label="SDK 登入紀錄" className="ac-console">
        <div><strong>SDK 登入紀錄</strong><span>{loginStatus}</span></div>
        <pre ref={log} role="log" tabIndex={0} aria-label="SDK 主控台輸出">{lines.length?
          lines.map(l=>l.at.slice(11,23)+"  "+l.text).join("\n"):
          row.status==="running"?"等待 SDK 輸出…":"本次沒有可顯示的 SDK 輸出。"}</pre>
        <p>只顯示可辨識的 SDK 訊息，敏感內容已隱藏。紀錄僅留在本機服務記憶體，不匯入診斷包。</p>
      </section>}
      {row.mode==="readonly"&&(scopeChanged||scopeNotes.length>0)&&<section className="ac-market" aria-label="帳戶篩選">
        {scopeNotes.map(note=><div className="ac-market-row" key={note.id}>
          <strong>{note.title}</strong><span className={note.status==="fail"?"ac-market-error":""}>{note.detail}</span>
        </div>)}
        {scopeChanged&&<div className="ac-market-row ac-market-error" role="alert"><strong>帳戶異常</strong><span>{scopeChanged.detail}</span></div>}
      </section>}
      {row.mode!=="offline"&&(row.reference||subscription||quoteEvents.length>0)&&<section className="ac-market" aria-label="商品檔與行情">
        {reference&&<div className="ac-market-row">
          <strong>商品檔</strong>
          <div><span>{reference.detail}</span>
            {row.reference?.update_date&&<small>上游日期 {row.reference.update_date} · 依台北時間 08:00 後實際取得的資料判定</small>}
          </div>
        </div>}
        {(subscription||quoteEvents.length>0||row.subscription)&&<div className="ac-market-row">
          <strong>行情訂閱</strong>
          <div>
            <span role="status" className={subscription?.status==="fail"||(!subscription&&failure)?"ac-market-error":""}>
              {subscription?.detail??(failure?failure.code+" · "+failure.text:"正在核對行情訂閱…")}
            </span>
            {row.subscription&&<small>整張 {row.subscription.matched.includes("整張")?"已確認":"未確認"}　零股 {row.subscription.matched.includes("零股")?"已確認":"未確認"}</small>}
            {quoteEvents.length>0&&<div className="ac-events" role="log" aria-label="SDK 行情事件">
              {quoteEvents.map((e,i)=><div key={i}><time>{e.at.slice(11,23)}</time> <b>{e.code}</b> {e.text}</div>)}
            </div>}
          </div>
        </div>}
      </section>}
      <div className="ac-count"><strong>{count("pass")} 通過</strong><strong>{count("missing")} 缺證</strong><strong>{count("fail")} 失敗</strong>
        <label><input type="checkbox" checked={onlyIssues} onChange={e=>setOnlyIssues(e.target.checked)}/> 只看待處理</label>
      </div>
      <p>計數限本次子測項。合成回報不能證明券商下單成功。診斷包內可開啟 summary.html，序號對應 events.jsonl。</p>
      <div className="ac-list">{checks.filter(c=>!onlyIssues||c.status!=="pass").map(c=>
        <div className="ac-line" key={c.seq}>
          <b className={"ac-"+c.status}>{labels[c.status]}</b>
          <div><strong>{c.title}</strong><small>{c.id} · {evidence[c.source]} · #{c.seq}</small></div>
          <p>{c.detail}</p>
        </div>)}
        {onlyIssues&&!count("missing")&&!count("fail")&&<p>目前沒有待處理的檢查項目。</p>}
      </div>
    </div>:!error&&<p className="ac-empty">{view?"尚未執行驗收。從離線檢查開始，不需要登入。":"正在讀取驗收紀錄…"}</p>}
  </section>
}
