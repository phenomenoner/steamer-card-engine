import { useEffect, useState } from "react";
import { api, v4, V3Error, type WorkshopDescription, type Catalog, type Json, type Profile, type ProfileRecord, type Run, type Preview } from "./workbenchV3Api";
import {comparisonExample,instanceId,needsSmartSource} from "./batchParameters";
import "./workbench-v3.css";
import DeckLibrary from "./DeckLibrary";
import BatchSettings from "./BatchSettings";
import PlanReview from "./PlanReview";
import RunDesk from "./RunDesk";
import Icon from "./StudioIcon";
import {stages,stageLink,type Stage} from "./studioNavigation";
import {AuthorWorkspace, SuggestionImport} from "./AuthorWorkspace";
import AcceptanceCenter, {tradingLabel} from "./AcceptanceCenter";
import StudioDialog from "./StudioDialog";

const emptyProfile = (): Profile => ({schema:"steamer-workshop-profile/v3", id:`profile-${Date.now()}`, name:"我的紙上批次", source:"", account_mode:"independent", sharing:true, instances:[], allocations:[]});
const clone = <T,>(x:T):T => JSON.parse(JSON.stringify(x));
const describe = (value:unknown) => JSON.stringify(value, null, 2);
const message = (e:unknown) => e instanceof Error ? e.message : String(e);
const text = (x:unknown) => x === null || x === undefined ? "—" : typeof x === "object" ? describe(x) : String(x);
export default function WorkbenchV3({stage,onTrading}:{stage:Stage;onTrading?:(label:string)=>void}) {
  useEffect(()=>{
    if(!onTrading||stage==="acceptance")return;
    let cancelled=false;
    let timer:number|undefined;
    const check=async()=>{
      try{
        const view=await api.acceptance();
        if(cancelled)return;
        onTrading(tradingLabel(view));
        if(view.active&&tradingLabel(view))timer=window.setTimeout(check,1500);
      }catch{/* Keep the last confirmed risk warning if service contact is lost. */}
    };
    void check();
    return ()=>{cancelled=true;window.clearTimeout(timer)};
  },[stage,onTrading]);
  const [authorDialog,setAuthorDialog]=useState<"catalog"|"settings"|null>(null);
  useEffect(()=>{setAuthorDialog(null)},[stage]);
  const [catalog,setCatalog] = useState<Catalog | null>(null);
  const [profiles,setProfiles] = useState<ProfileRecord[] | null>(null);
  const [runs,setRuns] = useState<Run[] | null>(null);
  const [profile,setProfile] = useState<Profile>(emptyProfile);
  const [revision,setRevision] = useState<number | null>(null);
  const [dirty,setDirty] = useState(true);
  const [preview,setPreview] = useState<Preview | null>(null);
  const [run,setRun] = useState<Run | null>(null);
  const [fresh,setFresh] = useState(false);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [notice,setNotice] = useState("");

  const [carry,setCarry] = useState(false);
  const [orderId,setOrderId] = useState("");
  const [paperAction,setPaperAction] = useState("cancel_order");
  const [price,setPrice] = useState("");
  const [instance,setInstance] = useState("");
  const [fromInstance,setFromInstance] = useState("");
  const [symbol,setSymbol] = useState("");
  const [lots,setLots] = useState("");
  const [paperPreview,setPaperPreview] = useState<{action:string; extra:Json; revision:number; confirmation:string; summary:Json} | null>(null);
  const [paperConfirmed,setPaperConfirmed] = useState(false);
  const [importSource,setImportSource] = useState("web");
  const [importText,setImportText] = useState("");
  const [importPreview,setImportPreview] = useState<{preview_id:string; rows:Json[]; document:unknown; source:string} | null>(null);
  const [playing, setPlaying] = useState(false);
  const [interval, setPlaybackInterval] = useState(500);
  const [importResult,setImportResult] = useState<Json[] | null>(null);
  const [runId,setRunId] = useState("");
  const [conflict,setConflict] = useState(false);
  const [workshopV4,setWorkshopV4] = useState<WorkshopDescription|null>(null);
  async function load(restoreProfile=false) {
    setPlaying(false);invalidatePaper();setPreview(null);setCarry(false);setBusy(true); setError("");
    const results = await Promise.allSettled([api.catalog(),api.profiles(),api.runs()]);
    if (results[0].status === "fulfilled") setCatalog(results[0].value); else {setCatalog(null); setError(`目錄讀取失敗：${message(results[0].reason)}`)}
    if (results[1].status === "fulfilled") {
      setProfiles(results[1].value);
      if (restoreProfile) {try {const id=localStorage.getItem("steamer.v3.profile"); const saved=results[1].value.find(p=>p.profile.id===id); if(saved)choose(saved)} catch { /* storage is optional */ }}
    } else {const reason = results[1].reason; setProfiles(null); setError(e => `${e} 設定讀取失敗：${message(reason)}`)}
    if (results[2].status === "fulfilled") {
      setRuns(results[2].value);
      const stored = (() => {try {return localStorage.getItem("steamer.v3.run") || ""} catch {return ""}})();
      const list=results[2].value;
      const active=list.find(r=>["running","paused","needs_reconcile"].includes(r.state.status));
      const id = (restoreProfile?active?.id:run?.id) || list.find(r=>r.id===stored)?.id || list[0]?.id;
      if (id) { try {attach(await api.run(id))} catch (e) {setFresh(false); setError(x => `${x} 執行讀取失敗：${message(e)}`)} }
      else {setRun(null);setFresh(false);setRunId("")}
    } else {const reason = results[2].reason; setRuns(null); setFresh(false); setError(e => `${e} 執行清單讀取失敗：${message(reason)}`)}
    setBusy(false);
  }
  useEffect(() => { void load(true); }, []);
  useEffect(() => { let active=true; void v4.describe().then(value=>{if(active && value.protocol===4 && value.workspace_id)setWorkshopV4(value)}).catch(()=>{});return ()=>{active=false}; }, []);
  useEffect(() => {
    let latest = 0;
    const refresh = () => {
      if (document.hidden) return;
      const request = ++latest;
      void api.catalog().then(value => {if (request === latest) setCatalog(value)}).catch(() => {});
    };
    const timer = window.setInterval(refresh, 10000);
    window.addEventListener("steamer-catalog-published", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {latest++; window.clearInterval(timer); window.removeEventListener("steamer-catalog-published", refresh);document.removeEventListener("visibilitychange", refresh);};
  }, []);
  useEffect(() => {
    if (stage!=="run" || !playing || busy || !fresh || run?.state.status !== "running" || runId.trim()!==run.id) return;
    const timer = window.setTimeout(() => void control("advance"), interval);
    return () => window.clearTimeout(timer);
  }, [playing, interval, run, fresh, busy,stage,runId]);
  useEffect(()=>{if(stage!=="run" || runId.trim()!==run?.id) setPlaying(false)},[stage,runId,run?.id]);
  function edit(p:Profile) {setProfile(p); setDirty(true); setPreview(null); setCarry(false); setConflict(false); setNotice("設定已變更，請保存後重新預檢。")}
  function choose(record:ProfileRecord) {setNotice(`已載入修訂 ${record.revision}。`);setError("");try{localStorage.setItem("steamer.v3.profile",record.profile.id)} catch { /* optional */ } setProfile(clone(record.profile)); setRevision(record.revision); setDirty(false); setPreview(null); setCarry(false); setConflict(false)}
  function newProfile() {setNotice("已開啟空白草稿。");setError("");setProfile(emptyProfile()); setRevision(null); setDirty(true); setPreview(null); setCarry(false); setConflict(false)}
  function copyProfile(source:Profile) {
    setError("");
    const copy=clone(source);
    setRevision(null);
    edit({...copy, id:emptyProfile().id, name:`${copy.name.slice(0, 35)} 副本`});
    setNotice("已建立副本草稿。保存並預檢後，可用新帳本啟動。");
    window.location.hash=stageLink("settings");
  }
  function addDeck(deck:Json) {
    const item={id:instanceId(profile),deck_id:String(deck.id),deck_version:Number(deck.version),overrides:{}};
    const target=catalog?.decks.find(r=>r.deck===deck)?.broker;
    const source=profile.source || (target?.supported ? target.source : needsSmartSource(catalog,deck)?"smart-tw":"");
    edit({...profile,source,instances:[...profile.instances,item]});
    setNotice(`已加入 ${deck.name} v${deck.version}，可到批次設定調整參數。`);
  }
  async function save() {
    setBusy(true); setError("");
    try {
      const result=await api.save(profile,revision);
      choose(result);
      setProfiles(list=>[result,...(list??[]).filter(p=>p.profile.id!==result.profile.id)]);
      setNotice(`已保存修訂 ${result.revision}，可開始預檢。`);
    } catch(e) {
      const conflict=e instanceof V3Error && e.status===409;
      setNotice(conflict?"請核對兩份設定，再決定保留哪一份。":"");
      setConflict(conflict);
      setError(e instanceof V3Error&&e.status?`保存失敗，草稿仍保留：${message(e)}`:"保存結果尚未確認，請重新讀取清單核對，勿直接重送。");
      try {
        const list=await api.profiles();
        setProfiles(list);
        if(conflict && list.some(r=>r.profile.id===profile.id && r.revision!==revision)) setError("");
      } catch { /* retain the local draft */ }
    } finally {setBusy(false)}
  }
  async function preflight() {if (revision === null) return; setBusy(true); setError(""); setPreview(null); setCarry(false); try {const check=await api.preflight(profile.id,revision); setPreview(check); setNotice(check.occupied||check.carryover_block?"還有待處理的項目，請核對後重新預檢。":"預檢完成，請核對後啟動。"); window.location.hash=stageLink("check") } catch(e) {setError(`預檢失敗：${message(e)}`)} finally {setBusy(false)}}
  function attach(value:Run) {
    invalidatePaper();
    if(value.id!==run?.id){setPaperAction("cancel_order");setOrderId("");setInstance("");setFromInstance("");setSymbol("");setPrice("");setLots("")}
    setRun(value); setRunId(value.id); setFresh(true);
    setRuns(list=>list?[value,...list.filter(r=>r.id!==value.id)].slice(0,30):[value]);
    try {localStorage.setItem("steamer.v3.run",value.id)} catch { /* optional */ }
  }
  async function refreshRun(id=runId) {
    if (!id.trim()) return;
    setPlaying(false); invalidatePaper(); setBusy(true); setFresh(false); setError("");
    try {attach(await api.run(id.trim())); setNotice("已讀取最新執行狀態。")}
    catch(e) {setError(`讀取失敗：${message(e)}`)} finally {setBusy(false)}
  }
  async function start() {if (!preview || dirty || busy || preview.occupied || preview.carryover_block || revision === null || !preview.carryover || (preview.carryover.required && !carry)) return; setBusy(true); setError(""); try {attach(await api.start(profile.id,revision,preview.preview_id,!!preview.carryover?.required && carry)); setPreview(null); setNotice("已啟動紙上批次。按「播放回放」自動前進，或逐格步進。");window.location.hash=stageLink("run") } catch(e) {setPreview(null); setFresh(false); setError(`啟動未確認：${message(e)}。請重新讀取執行清單並預檢，勿直接重送。`)} finally {setBusy(false)}}
  async function control(action:string, extra:Json={}) {
    if (!run || !fresh || busy || runId.trim()!==run.id) return;
    if (action!=="advance") setPlaying(false);
    setBusy(true); setFresh(false); setError("");
    try {
      const current=await api.control(run,action,extra);
      attach(current);
      if (current.state.status!=="running") setPlaying(false);
      setNotice(current.state.status==="completed"?"回放完成，可查看各組結果或另存副本。":
        current.state.status==="needs_reconcile"?"請核對在途委託與部位。":"已讀回操作結果。");
    } catch(e) {
      setPlaying(false);setError(`操作結果未確認或狀態已變更：${message(e)}。請讀取最新狀態後再決定。`);
    } finally {setBusy(false)}
  }
  async function previewPaper() {
    if (!run || !fresh || busy || run.id!==runId.trim()) return;
    setPlaying(false);
    const extra:Json = paperAction === "allocate_position" ? {instance:instance.trim(), symbol:symbol.trim(), lots:Number(lots), ...(fromInstance.trim() ? {from_instance:fromInstance.trim()} : {})} : {order_id:orderId.trim(), ...(paperAction === "amend_order" ? {price:price.trim()} : {})};
    setBusy(true); setPaperPreview(null); setPaperConfirmed(false); setError("");
    try {const result=await api.controlPreview(run,paperAction,extra); setPaperPreview({action:paperAction,extra,revision:run.revision,...result});}
    catch(e) {
      const rejected=e instanceof V3Error && e.status===422;
      if (!rejected)setFresh(false);
      setError(`紙上操作預覽失敗：${message(e)}${rejected?" 請修正輸入再預覽。":" 請重新讀取狀態。"}`);
    } finally {setBusy(false)}
  }
  async function confirmPaper() {
    if (!run || !fresh || busy || run.id!==runId.trim() || !paperPreview || !paperConfirmed || run.revision!==paperPreview.revision) return;
    const {action,extra,confirmation}=paperPreview; setPaperPreview(null); setPaperConfirmed(false);
    await control(action,{...extra,confirmation});
  }
  async function previewImport() {
    setBusy(true); setError(""); setImportPreview(null); setImportResult(null);
    try {const document:unknown=JSON.parse(importText); const result=await api.importPreview(importSource,document); setImportPreview({...result,document,source:importSource});}
    catch(e) {setError(`匯入預覽失敗：${message(e)}`)} finally {setBusy(false)}
  }
  async function applyImport() {
    if (!importPreview) return; const item=importPreview; setImportPreview(null); setBusy(true); setError("");
    try {const result=await api.importData(item.source,item.document,item.preview_id); setImportResult(result.rows); setProfiles(await api.profiles()); setCatalog(await api.catalog()); setNotice("已讀回匯入結果。")}
    catch(e) {setError(`匯入結果未確認：${message(e)}。請重新讀取並預覽，不要直接重送。`)} finally {setBusy(false)}
  }
  function invalidatePaper() {setPaperPreview(null); setPaperConfirmed(false)}
  const blank=revision===null && !profile.instances.length && !profile.source && profile.name==="我的紙上批次" &&
    profile.account_mode==="independent" && profile.sharing && !profile.allocations?.length;
  const example=blank?comparisonExample(catalog):undefined;
  const disabled=busy;
  const heading=stages.find(([id])=>id===stage)![1];
  const subtitles:Record<Stage,string>={
  acceptance:"離線及唯讀驗收不送單。交易驗收須另外預檢，並由本人在本機視窗確認。",
    catalog:"挑選策略組合，加入同一批紙上模擬。",settings:"選擇資料來源，分別調整每個實例的參數。",
    check:"啟動前核對版本、運算共用與紙上帳戶。",run:"控制模擬時鐘，查看每個組合的執行與帳本。",
    research:"比較固定組合版本在合成資料上的表現。",import:"從先前的 Web 或桌面工作台載入並預覽設定。"};
  return <main className={"v3 stage-"+stage}>
    <header className="v3-heading"><div><h1>{heading}</h1><p>{subtitles[stage]}</p></div><div className="v3-heading-actions">
      {workshopV4 && stage==="catalog" && <button onClick={()=>setAuthorDialog("catalog")}>作者工坊</button>}
      {workshopV4 && stage==="settings" && <button disabled={busy} onClick={()=>setAuthorDialog("settings")}>匯入作者建議</button>}
      <button className="refresh-action" disabled={busy} onClick={()=>void load()} aria-label="重新讀取全部"><Icon name="refresh" size={16}/>重新讀取</button>
    </div></header>
    {error&&<div className="v3-error" role="alert">{error}<button onClick={()=>setError("")} aria-label="關閉錯誤訊息"><Icon name="x" size={14}/></button></div>}
    <div className="v3-workarea">
    {stage==="acceptance" && <AcceptanceCenter onTrading={onTrading}/>}
    {stage==="catalog" && <DeckLibrary {...{catalog,profile,busy}} add={addDeck} example={example?()=>{
      edit({...profile,name:"觸價比較",source:"synthetic",instances:example});
      setNotice("已載入兩個獨立帳戶。可以調整參數，或直接保存並預檢。");
      window.location.hash=stageLink("settings");
    }:undefined}/>}
    {stage==="settings" && <BatchSettings {...{catalog,profile,profiles,revision,busy,dirty,conflict,edit,choose,newProfile,save,preflight}} copyProfile={()=>copyProfile(profile)}/>}
    {workshopV4 && stage==="catalog" && authorDialog==="catalog" && <StudioDialog title="作者工坊" close={()=>setAuthorDialog(null)}><AuthorWorkspace description={workshopV4}/></StudioDialog>}
    {workshopV4 && stage==="settings" && authorDialog==="settings" && <StudioDialog title="匯入設定建議" close={()=>setAuthorDialog(null)}><SuggestionImport {...{profile,revision}} edit={value=>{edit(value);setAuthorDialog(null)}}/></StudioDialog>}
    {stage==="check" && <PlanReview {...{profile,preview,revision,busy,dirty,carry,setCarry,start,preflight}} cards={catalog?.cards||[]} reconnect={id=>{window.location.hash=stageLink("run");void refreshRun(id)}}/>}
    {stage==="run" && <RunDesk {...{run,runs,runId,setRunId,fresh,busy,refreshRun,control,playing,setPlaying,interval,setPlaybackInterval,paperAction,setPaperAction,orderId,setOrderId,price,setPrice,instance,setInstance,fromInstance,setFromInstance,symbol,setSymbol,lots,setLots,paperPreview,paperConfirmed,setPaperConfirmed,invalidatePaper,previewPaper,confirmPaper}}
      cards={catalog?.cards||[]} hasDraft={dirty&&!blank} copyRun={()=>{if(run) copyProfile(run.plan.profile)}}/>}
    {stage==="import"&&    <section className="sheet form-sheet import-sheet"><h2>匯入舊設定</h2><div className="v3-form"><label>舊來源<select value={importSource} onChange={e=>{setImportSource(e.target.value); setImportPreview(null)}}><option value="web">舊 Web</option><option value="desktop-webview">舊桌面 WebView</option></select></label><label>選擇 JSON 檔<input type="file" accept=".json,application/json" onChange={e=>{const file=e.target.files?.[0]; setImportPreview(null); if(file) void file.text().then(setImportText).catch(err=>setError(`無法讀取檔案：${message(err)}`))}}/></label></div><button type="button" onClick={()=>{try {const saved=localStorage.getItem("steamer.workshop.local.v1"); if(saved===null) setError("此視窗沒有舊版資料，請選擇匯出檔。" ); else {setImportText(saved); setImportPreview(null); setNotice("已讀取此視窗的舊版資料，請預覽。")}} catch(e) {setError(`無法讀取舊版資料：${message(e)}`)}}}>讀取此視窗的舊資料</button><label>舊資料 JSON<textarea rows={5} value={importText} onChange={e=>{setImportText(e.target.value); setImportPreview(null)}}/></label><button type="button" disabled={disabled || !importText.trim()} onClick={()=>void previewImport()}>預覽匯入</button>{importPreview && <div className="v3-instance"><h3>匯入預覽</h3>{importPreview.rows.map((row,i)=><p key={i}>{text(row.name || row.id || `項目 ${i+1}`)} · {text(row.status || row.result)} {row.error ? `· ${text(row.error)}` : ""}</p>)}<details><summary>完整預覽</summary><pre>{describe(importPreview.rows)}</pre></details><button type="button" disabled={disabled} onClick={()=>void applyImport()}>確認匯入</button></div>}{importResult && <><h3>匯入結果</h3><pre>{describe(importResult)}</pre></>}</section>}
    {catalog && <div hidden={stage!=="research"}><Research catalog={catalog} /></div>}
    {stage==="research"&&!catalog&&<p className="sheet empty-line">尚未取得目錄，請重新讀取。</p>}
    </div><div className="v3-statusbar" role="status"><span className="service-state" data-online={!!catalog}>{catalog?"已讀取組合目錄":busy?"正在連線":"目錄未連線"}</span><span>{stage==="acceptance"?"本機驗收":busy?"正在處理…":notice||"紙上模擬"}</span></div>
  </main>;
}

function Research({catalog}: {catalog: Catalog}) {
  const [selected, setSelected] = useState("");
  const [model, setModel] = useState("ticks");
  const [report, setReport] = useState<Json | null>(null);
  const [failure, setFailure] = useState("");
  const [pending, setPending] = useState(false);
  const deck = catalog.decks.find(item => `${item.deck.id}@${item.deck.version}` === selected)?.deck;
  const smart=needsSmartSource(catalog,deck);
  async function evaluate() {
    if (!deck) return;
    setPending(true);
    setFailure("");
    setReport(null);
    try {
      setReport(await api.research(deck.id, deck.version, smart?"ticks":model));
    } catch (error) {
      setFailure(message(error));
    } finally {
      setPending(false);
    }
  }
  return <section className="sheet form-sheet research-sheet">
    <h2>研究條件</h2>
    <div className="research-fields">
      <label htmlFor="v3-research-deck">固定組合版本</label>
      <select id="v3-research-deck" disabled={pending} value={selected} onChange={event => {setSelected(event.target.value); setReport(null)}}>
        <option value="">請選擇版本</option>
        {catalog.decks.map(({deck}) => <option key={`${deck.id}@${deck.version}`} value={`${deck.id}@${deck.version}`}>
          {deck.name} · v{deck.version}
        </option>)}
      </select>
      <label htmlFor="v3-research-model">研究模型</label>
      <select id="v3-research-model" disabled={pending||smart} value={smart?"ticks":model} onChange={event => {setModel(event.target.value); setReport(null)}}>
        <option value="ticks">合成逐筆演練</option>
        <option value="ohlc">合成 K 棒有界回測</option>
      </select>
    </div>
    {smart&&<p>智慧單採跨日合成行情，依逐筆事件順序判斷觸發和成交。</p>}
    <button type="button" className="primary" disabled={!deck || pending} onClick={() => void evaluate()}>執行研究</button>
    {failure && <p role="alert">{failure}</p>}
    {report && <><p>組合 {text(report.deck_id)} v{text(report.deck_version)} · {text(report.model)}</p>
      <a download="steamer-workshop-research.json" href={`data:application/json;charset=utf-8,${encodeURIComponent(describe(report))}`}>匯出研究結果</a>
      {report.model==="ticks"&&<dl className="fact-list"><div><dt>已演練事件</dt><dd>{report.result.frames} 筆</dd></div><div><dt>演練日期</dt><dd>{report.result.date}</dd></div></dl>}
      {report.result?.result&&<p>紙上委託 {report.result.result.orders} 筆 · 成交 {report.result.result.filled_lots} 張 · 產生通知的卡牌 {report.result.result.notification_nodes.length} 張</p>}
      {Array.isArray(report.result?.results)&&<ul>{report.result.results.map((r:Json)=><li key={r.symbol}>{r.symbol} · {r.filled_lots??0} 張成交{r.fill_price?" · 價格 "+r.fill_price:""}</li>)}</ul>}
      <details><summary>研究證據</summary><pre>{describe(report.result)}</pre></details>
    </>}
  </section>;
}
