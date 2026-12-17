import React, { lazy, Suspense, useEffect, useState } from "react";
import ReactDOM from "react-dom/client";
import Workbench from "./Workbench";
import type { DeckPreflightResult } from "./DeckCompositionPanel";
import Icon from "./StudioIcon";
import StudioDialog from "./StudioDialog";
import AgentOffice from "./AgentOffice";
import { readLocation, stageLink, stages, toolsMenu } from "./studioNavigation";
import "./workbench.css";
import "./studio.css";

const History = lazy(() => import("./App"));
const Workshop = lazy(() => import("./Workshop"));
const WorkshopV3 = lazy(() => import("./WorkbenchV3"));
const DeckComposition = lazy(() => import("./DeckCompositionPanel"));
const PaperJournal = lazy(() => import("./PaperJournalPanel"));
const StandardCards = lazy(() => import("./StandardCardsPanel"));
const PaperOperator = lazy(() => import("./PaperOperatorPanel"));
const desktop = Boolean(window.__TAURI__) && window === window.top;
const embedded = window !== window.top && new URLSearchParams(location.search).get("tool") === "1";
async function preflightDeck(document: unknown): Promise<DeckPreflightResult> {
  const response = await fetch("/api/offline/deck-preflight", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(document)});
  if (!response.headers.get("content-type")?.includes("application/json")) throw new Error("未收到本機 Deck 預檢回覆，請確認工作台服務已啟動。");
  const result = await response.json();
  if (result?.phase !== "deck_preflight") throw new Error(result?.detail || `HTTP ${response.status}`);
  return result;
}
function Brand(){return <><svg aria-hidden="true" width="35" height="37" viewBox="0 0 36 38" fill="none"><path d="m3 12 16-9 14 8-16 9z" fill="#ffda79"/><path d="m3 18 14 8 16-9" stroke="#ffda79" strokeWidth="4"/><path d="m3 25 14 8 16-9" stroke="#ffda79" strokeWidth="4"/></svg><strong>Steamer</strong></>}
function Shell() {
  const [{view,stage},setRoute]=useState(readLocation);
  const [openedWorkshop,setOpenedWorkshop]=useState(view==="workshop");
  const [openedStudio,setOpenedStudio]=useState(view==="v3");
  const [overlay,setOverlay]=useState<"tools"|"navigation"|null>(null);
  const [full,setFull]=useState(desktop);
  const [windowError,setWindowError]=useState("");
  const [trading,setTrading]=useState("");
  const inAcceptance=view==="v3"&&stage==="acceptance";
  const environment=trading||(inAcceptance?"交易須另行確認":"離線模擬");
  const label=toolsMenu.find(([key])=>key===view)?.[1] || stages.find(([key])=>key===stage)![1];
  useEffect(()=>{
    const change=()=>{const route=readLocation();setRoute(route);if(route.view==="workshop")setOpenedWorkshop(true);if(route.view==="v3")setOpenedStudio(true);setOverlay(null);};
    window.addEventListener("hashchange",change);return ()=>window.removeEventListener("hashchange",change);
  },[]);
  useEffect(()=>{document.title=label+" · Steamer";},[label]);
  useEffect(()=>{
    if(embedded)return;
    const sync=()=>{if(desktop)void window.__TAURI__!.core.invoke("plugin:window|is_fullscreen",{}).then(v=>setFull(v===true)).catch(()=>{});else setFull(!!document.fullscreenElement)};
    sync(); document.addEventListener("fullscreenchange",sync);window.addEventListener("resize",sync);
    return ()=>{document.removeEventListener("fullscreenchange",sync);window.removeEventListener("resize",sync)};
  },[]);
  async function fullscreen(next:boolean) {
    try {if(desktop)await window.__TAURI__!.core.invoke("plugin:window|set_fullscreen",{value:next});else if(next)await document.documentElement.requestFullscreen();else await document.exitFullscreen();setFull(next);setWindowError("")}
    catch {setWindowError("無法切換全螢幕，請使用視窗的最大化按鈕。")}
  }
  useEffect(()=>{
    if(!desktop)return;
    const key=(e:KeyboardEvent)=>{if(e.key==="F11"||(e.key==="Escape"&&full&&!document.querySelector("dialog[open]")&&!e.defaultPrevented)){e.preventDefault();void fullscreen(!full)}};
    window.addEventListener("keydown",key);return ()=>window.removeEventListener("keydown",key)
  },[full]);
  const v3Links=stages.map(([key,name,icon])=><a key={key} href={stageLink(key)} aria-current={view==="v3"&&key===stage?"page":undefined} onClick={()=>setOverlay(null)}><Icon name={icon}/>{name}</a>);
  const toolLinks=toolsMenu.map(([key,name,icon])=><a key={key} href={"#"+key} onClick={()=>setOverlay(null)} aria-current={view===key?"page":undefined}><Icon name={icon}/>{name}<Icon name="arrow" size={16}/></a>);
  const nativeTool=desktop && !["v3","workshop","workbench"].includes(view);
  const body=<Suspense fallback={<p className="studio-loading" role="status">正在開啟{label}…</p>}>
    {openedStudio && !embedded && <div className="studio-host" hidden={view!=="v3"}><WorkshopV3 stage={stage} onTrading={setTrading}/></div>}
    {openedWorkshop && <div className="sw-host" hidden={view!=="workshop"}><Workshop/></div>}
    {view==="workbench" && <Workbench/>}
    {nativeTool ? <iframe key={view} className="studio-frame" title={label} sandbox="allow-scripts allow-same-origin allow-forms allow-downloads allow-modals" src={`http://127.0.0.1:${import.meta.env.VITE_STEAMER_WORKSHOP_V4 === "1" ? 8040 : 8000}/?tool=1#${view}`}/> : <>
    {view==="history"&&<History/>}{view==="deck"&&<DeckComposition preflight={preflightDeck}/>}
    {view==="paper"&&<PaperJournal/>}{view==="cards"&&<StandardCards/>}{view==="operator"&&<PaperOperator/>}</>}
  </Suspense>;
  if(embedded)return <div className="studio-view studio-embedded">{body}</div>;
  return <div className="studio-shell">
    <aside className="studio-rail"><a className="studio-brand" href="#v3" aria-label="Steamer 工作台"><Brand/></a>
      <nav aria-label="工作台導覽"><span className="rail-caption">策略工作台</span>{v3Links.slice(0,4)}
        <span className="rail-caption">資料與工具</span>{v3Links.slice(4)}
        <button aria-haspopup="dialog" data-current={view!=="v3"} onClick={()=>setOverlay("tools")}><Icon name="box"/>工作工具<Icon name="down" size={14}/></button></nav>
      <div className="rail-bottom"><Icon name="server" size={19}/><span>本機工作台<small>{environment}</small></span></div>
    </aside>
    <div className="studio-surface"><header className="studio-bar"><button className="mobile-menu icon-button" aria-label="開啟導覽" onClick={()=>setOverlay("navigation")}><Icon name="menu"/></button>
      <div className="studio-crumb"><Icon name={view==="v3"?"layers":"box"} size={16}/><span>{view==="v3"?"策略工作台":"工作工具"}</span><i>/</i><b>{label}</b></div>
      <div className="bar-actions"><AgentOffice/>{trading?<a className="env-pill trade-watch" href={stageLink("acceptance")}>{environment}{!inAcceptance&&" · 回驗收中心"}</a>:<span className="env-pill">{environment}</span>}<button className="fullscreen-button" onClick={()=>void fullscreen(!full)} aria-label={full?"離開全螢幕":"進入全螢幕"} title={full?"離開全螢幕":"進入全螢幕"}><Icon name={full?"collapse":"expand"} size={16}/><span>{full?"離開全螢幕":"全螢幕"}</span></button></div></header>
      {windowError&&<p role="alert">{windowError}</p>}<div className="studio-view" key="content">{body}</div>
    </div>
    {overlay && <StudioDialog title={overlay==="tools"?"工作工具":"工作台導覽"} close={()=>setOverlay(null)}>{overlay==="navigation"&&<div className="studio-menu-list">{v3Links}</div>}<nav className="studio-menu-list" aria-label="工作工具">{toolLinks}</nav></StudioDialog>}
  </div>
}
ReactDOM.createRoot(document.getElementById("root")!).render(<React.StrictMode><Shell/></React.StrictMode>);
