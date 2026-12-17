import {useEffect, useId, useRef, useState} from "react";
import {api, type AuthorJob} from "./workbenchV3Api";
import AgentOfficeScene, {type OfficePose} from "./AgentOfficeScene";
import Icon from "./StudioIcon";
import "./agent-office.css";

const names:Record<string,string>={
  drafting:"正在製作草稿",compiling:"正在檢查接線",testing:"正在隔離演練",publishing:"正在登錄版本",archiving:"正在更新目錄",
  published:"新版已上架",compiled:"接線檢查通過",tested:"隔離演練通過",archived:"版本已封存",restored:"版本已恢復",
  finished:"草稿工作已結束",cancelled:"工作已取消",failed:"工作未完成",interrupted:"工作回報中斷",
};
const active=(job:AuthorJob)=>["drafting","compiling","testing","publishing","archiving"].includes(job.stage);
const affectsCatalog=(job:AuthorJob)=>["published","archived","restored"].includes(job.stage);
const clock=new Intl.DateTimeFormat("zh-TW",{hour:"2-digit",minute:"2-digit",hour12:false});
const pose=(job?:AuthorJob):OfficePose=>job?.stage==="drafting"?"type":["testing","compiling"].includes(job?.stage||"")?"check":["publishing","archiving"].includes(job?.stage||"")?"file":"rest";
const detail=(job:AuthorJob)=>{
  if(job.detail==="HEARTBEAT_EXPIRED")return "作者超過五分鐘沒有回報。";
  if(job.detail==="SERVICE_RESTART")return "引擎已重啟，這項工作需要重新開始。";
  if(job.stage==="drafting"&&job.detail)return (names[job.detail]||job.detail)+"，等候作者下一步。";
  if(job.stage==="failed")return job.detail?"引擎回報 "+job.detail:"作者已結束這次工作。";
  if(job.stage==="published")return "已通過引擎演練，可在組合目錄選用。";
  return "";
};
export default function AgentOffice(){
 const [jobs,setJobs]=useState<AuthorJob[]>([]),[open,setOpen]=useState(false),[selected,setSelected]=useState("");
 const [connection,setConnection]=useState<"loading"|"online"|"offline">("loading");
 const area=useRef<HTMLDivElement>(null), trigger=useRef<HTMLButtonElement>(null);
 const panelId=useId(),labelId=useId();
 useEffect(()=>{
   let stopped=false, timer:number|undefined, pending=false;
   let known:Map<string,string>|undefined;
   async function refresh(){
     window.clearTimeout(timer);
     if(stopped||pending||document.hidden)return;
     pending=true;
     try{
       const result=await api.activity();
       if(stopped)return;
       const changed=result.jobs.filter(j=>known?(!known.has(j.id)||known.get(j.id)!==j.stage):active(j));
       const arrival=changed.find(j=>!known?.has(j.id));
       if(arrival){setSelected(arrival.id);setOpen(true);}
       if(known&&changed.some(affectsCatalog))window.dispatchEvent(new Event("steamer-catalog-published"));
       known=new Map(result.jobs.map(j=>[j.id,j.stage]));
       setJobs(result.jobs);setConnection("online");
     }catch{if(!stopped)setConnection("offline");}
     finally{pending=false;if(!stopped&&!document.hidden)timer=window.setTimeout(refresh,2000);}
   }
   void refresh();document.addEventListener("visibilitychange",refresh);window.addEventListener("online",refresh);
   return ()=>{stopped=true;window.clearTimeout(timer);document.removeEventListener("visibilitychange",refresh);window.removeEventListener("online",refresh);};
 },[]);
 useEffect(()=>{
   if(!open)return;
   const close=(e:PointerEvent)=>{if(!area.current?.contains(e.target as Node))setOpen(false);};
   const esc=(e:KeyboardEvent)=>{if(e.key==="Escape"&&!document.querySelector("dialog[open]")){e.preventDefault();e.stopImmediatePropagation();setOpen(false);if(area.current?.contains(document.activeElement))trigger.current?.focus();}};
   document.addEventListener("pointerdown",close);window.addEventListener("keydown",esc,true);
   return ()=>{document.removeEventListener("pointerdown",close);window.removeEventListener("keydown",esc,true);};
 },[open]);
 const running=jobs.filter(active);
 const job=jobs.find(j=>j.id===selected)||running[0]||jobs[0];
 const online=connection==="online",busy=online&&running.length>0;
 const title=connection==="offline"?"活動連線中斷":connection==="loading"?"正在連線":busy?`工作中 · ${running.length}`:"Agent 辦公室";
 function close(){setOpen(false);trigger.current?.focus();}
 return <div ref={area} className="agent-office">
   <button ref={trigger} type="button" className="office-trigger" data-busy={busy} aria-label={"Agent 辦公室 · "+(busy?title:online?"活動紀錄":title)} aria-expanded={open} aria-controls={panelId} onClick={()=>setOpen(v=>!v)}>
     <Icon name="workshop" size={16}/><span>{title}</span>{busy&&<i aria-hidden="true"/>}
   </button>
   <span className="office-sr" role="status">{online&&job?job.title+"，"+names[job.stage]:""}</span>
   {open&&<section id={panelId} role="region" aria-labelledby={labelId} className="office-pop">
     <header><div><span className="office-led" data-busy={busy}/><h2 id={labelId}>Agent 辦公室</h2></div><button type="button" aria-label="收合辦公室" onClick={close}><Icon name="x" size={16}/></button></header>
     <AgentOfficeScene pose={online?pose(job):"rest"}/>
     <div className="office-content">
     {!online?<><h3>{connection==="offline"?"暫時讀不到工作狀態":"正在連接引擎"}</h3><p>{connection==="offline"?"連線恢復後會自動更新。請確認正在執行新版工作台引擎。":"等待本機活動回報。"}</p></>:job?<><div className="office-meta"><b>{names[job.stage]||job.stage}</b><time>{clock.format(job.updated*1000)}</time></div><h3>{job.title}</h3>
       {job.deck_id&&<p>{job.deck_id} · v{job.version}</p>}{detail(job)&&<p>{detail(job)}</p>}
       {job.trail.length>1&&<details><summary>工作歷程</summary><ol>{job.trail.map((s,i)=><li key={i}>{names[s]||s}</li>)}{job.trail[job.trail.length-1]!==job.stage&&<li>{names[job.stage]}</li>}</ol></details>}
       {job.deck_id&&["published","restored"].includes(job.stage)&&<a href={"#v3/catalog?deck="+encodeURIComponent(job.deck_id)+"&version="+job.version} onClick={()=>{window.dispatchEvent(new Event("steamer-catalog-published"));window.dispatchEvent(new CustomEvent("steamer-show-deck",{detail:{id:job.deck_id,version:job.version}}));setOpen(false);}}>查看這個組合版本 <Icon name="arrow" size={14}/></a>}
     </>:<><h3>目前沒有作者工作</h3><p>Agent 開工、檢查接線或提交版本時，進度會顯示在這裡。</p></>}
     {online&&jobs.length>1&&<label>切換工作<select value={job?.id} onChange={e=>setSelected(e.target.value)}>{jobs.map(j=><option key={j.id} value={j.id}>{names[j.stage]} · {j.title}</option>)}</select></label>}
     </div></section>}
 </div>;
}
