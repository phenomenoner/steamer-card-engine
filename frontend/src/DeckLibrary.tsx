import {lazy,Suspense,useEffect,useRef,useState} from "react";
import signalArt from "./assets/decks/signal.webp";
import exitArt from "./assets/decks/exit.webp";
import depthArt from "./assets/decks/depth.webp";
import {unit} from "./batchParameters";
import Icon from "./StudioIcon";
import StudioDialog from "./StudioDialog";
import {stageLink} from "./studioNavigation";
import BranchVerification from "./BranchVerification";
import type {Catalog,Json,Profile} from "./workbenchV3Api";

const DeckFlowDetail = lazy(() => import("./DeckFlowDetail"));
const effectName:Record<string,string>={selection:"篩選標的",paper_order:"紙上委託",account_view:"帳戶檢視",signal:"產生訊號",local_notification:"本機通知"};
const themes:Record<string,string>={conditions:"signal",bubble:"amber",depth:"blue"};
const keyOf=(deck:Json)=>deck.id+"@"+deck.version;
const titleOf=(card:Json|undefined,id:string)=>card?.title||card?.name||id;
const summaryOf=(deck:Json,cards:Json[]) => (deck.cards||[]).map((n:Json)=>titleOf(cards.find(c=>c.id===n.card),n.card)).join(" → ");
const aliases:Record<string,string>={
 "entry-oco":"OCO 實際成交 自動進場 停損 停利", "tw-c04":"OCO 停利 停損", "tw-c05":"OCO", "tw-c06":"移動停利 移動鎖利", "tw-c07":"移動停利 移動鎖利",
 "tw-c08":"AND", "tw-c09":"OR", "tw-c11":"蜘蛛 Spider", "tw-c12":"MS_Spider", "tw-c13":"MS_Spider", "tw-c24":"MA"
};
const family=({deck,evidence}:Catalog["decks"][number])=>evidence?.provenance==="bundled" && (/^tw-c\d\d$/.test(deck.id)||deck.id==="entry-oco")
 ? String(deck.presentation?.summary||"").split("｜")[0].replace(/^智慧單範例・/,"") : "";
export default function DeckLibrary({catalog,profile,busy,add,example}:{catalog:Catalog|null;profile:Profile;busy:boolean;add:(deck:Json)=>void;example?:()=>void}){
 const [category,setCategory]=useState("");
 const [query,setQuery]=useState(""),[chosen,select]=useState("conditions@1"),[page,setPage]=useState(0);
 const [dialog,setDialog]=useState<"cards"|"detail"|"queue"|null>(null),[cardId,setCardId]=useState("");
 const visited=useRef("");
 useEffect(()=>{
   const chooseTarget=()=>{
     const hash=window.location.hash;
     const params=new URLSearchParams(hash.split("?")[1]||"");
     const key=params.get("deck")+"@"+params.get("version");
     if(!params.has("deck")){visited.current="";return;}
     if(visited.current===hash)return;
     const i=catalog?.decks.findIndex(row=>keyOf(row.deck)===key)??-1;
     if(i>=0){setCategory("");setQuery("");setPage(Math.floor(i/3));select(key);visited.current=hash;}
   };
   const repeatTarget=(e:Event)=>{
     const target=(e as CustomEvent<{id:string;version:number}>).detail;
     if(target && new URLSearchParams(window.location.hash.split("?")[1]||"").get("deck")===target.id){
       visited.current="";chooseTarget();
     }
   };
   chooseTarget();window.addEventListener("hashchange",chooseTarget);
   window.addEventListener("steamer-show-deck",repeatTarget);
   return ()=>{window.removeEventListener("hashchange",chooseTarget);window.removeEventListener("steamer-show-deck",repeatTarget);};
 },[catalog]);
 const cards=catalog?.cards||[];
 const decks=catalog?.decks||[];
 const families=decks.map(family).filter(Boolean);
 const filtered=decks.filter(row=>{
   const {deck}=row, group=family(row);
   if(category && (category==="smart"?!group:category!==group)) return false;
   return [deck.name,deck.id,summaryOf(deck,cards),deck.presentation?.summary,group&&aliases[deck.id]]
     .join(" ").toLowerCase().includes(query.trim().toLowerCase());
 });
 const pageCount=Math.max(1,Math.ceil(filtered.length/3)),current=Math.min(page,pageCount-1);
 const shown=filtered.slice(current*3,current*3+3),picked=shown.find(r=>keyOf(r.deck)===chosen)||shown[0];
 const deck=picked?.deck,theme=themes[deck?.id]||"signal",pickedCard=cards.find(c=>c.id===cardId)||cards[0];
 useEffect(()=>{if(dialog==="detail"&&!deck)setDialog(null)},[dialog,deck]);
 const count=profile.instances.length;
 const defaults: {label:string; value:string}[]=(deck?.cards||[]).flatMap((n:Json)=>{
   const card=cards.find(c=>c.id===n.card);
   return Object.entries(n.values||{}).map(([key,value])=>{
     const field=card?.fields?.find((f:Json)=>f.key===key);
     return {label:field?.label||key,value:field?.options?.[String(value)]??(String(value)+unit(key,field))};
   });
 });
 return <><div className="library-layout">
  <section className="library-list sheet"><div className="sheet-head"><h2>策略組合</h2><span className="small-count">{catalog?filtered.length:"—"}</span><button className="library-cards" onClick={()=>setDialog("cards")} disabled={!cards.length}><Icon name="library" size={16}/>卡牌庫</button></div>
    {families.length>0&&<select className="library-family" aria-label="篩選策略類別" value={category}
      onChange={e=>{setCategory(e.target.value);setPage(0)}}>
      <option value="">全部組合</option>
      <option value="smart">智慧單範例（{families.length}）</option>
      <optgroup label="依用途挑選">{[...new Set(families)].map(group=>
        <option key={group} value={group}>{group}（{families.filter(f=>f===group).length}）</option>)}</optgroup>
    </select>}
    <label className="deck-search"><Icon name="search" size={17}/><input aria-label="搜尋策略組合" placeholder="搜尋名稱、卡牌或 TW-C 編號" value={query} onChange={e=>{setQuery(e.target.value);setPage(0)}}/></label>
    <div className="deck-rows">{shown.map(({deck,status})=><button type="button" aria-pressed={deck===picked?.deck} onClick={()=>select(keyOf(deck))} className={"deck-choice theme-"+(themes[deck.id]||"signal")} key={keyOf(deck)}>
      <span className="deck-emblem"><Icon name={deck.id==="bubble"?"pulse":deck.id==="depth"?"sliders":"nodes"} size={22}/></span><span className="deck-copy"><strong>{deck.name||deck.id}</strong><small>{deck.id.startsWith("tw-c")&&deck.id.toUpperCase()+" · "}v{deck.version} <i>·</i> {deck.cards?.length||0} 張卡牌{status==="archived"?" · 已封存":status==="invalid"?" · 待驗證":""}</small></span><span className="selection-dot" aria-hidden="true"/></button>)}
      {!shown.length&&<p className="empty-line">{!catalog?busy?"正在讀取目錄…":"未取得目錄，請重新讀取。":"沒有符合的組合。"}</p>}</div>
    {pageCount>1&&<div className="pager"><button disabled={!current} onClick={()=>setPage(current-1)}>上一頁</button><span>{current+1} / {pageCount}</span><button disabled={current===pageCount-1} onClick={()=>setPage(current+1)}>下一頁</button></div>}
  </section>
  {deck&&picked?<article className={"deck-preview sheet v3-card theme-"+theme}><div className="preview-banner" key={keyOf(deck)}><div><span className="preview-tag"><Icon name="layers" size={14}/>組合預覽</span><h2>{deck.name||deck.id}</h2><small>版本 {deck.version} · {deck.id}</small></div><img className="edition-photo" alt="" src={theme==="amber"?exitArt:theme==="blue"?depthArt:signalArt} onError={e=>{e.currentTarget.hidden=true}}/></div>
    <div className="preview-content"><div className="sheet-head"><h3>執行流程</h3><button className="subtle" onClick={()=>setDialog("detail")}>查看接線與效果 <Icon name="arrow" size={15}/></button></div>
    {deck.presentation?.summary&&<p className="deck-intro">{deck.presentation.summary}</p>}
    {picked.broker&&<div className="broker-route">
      <strong>{picked.broker.supported?"SuperPy 本機模擬":"僅供紙上回放"}</strong>
      {picked.broker.supported&&picked.status==="available"&&<BranchVerification key={keyOf(deck)} deck={deck}/>}
      <span>{picked.broker.reason||(picked.broker.mode==="cash_order"?"現股整張 · 模擬委託與成交回報":picked.broker.mode==="odd_preview"?"盤中零股 · 只預覽，不送單":"本機計算與通知 · 不送單")}</span>
    </div>}
    <div className="flow-line">{(deck.cards||[]).slice(0,4).map((n:Json,i:number)=>{const c=cards.find(c=>c.id===n.card);return <div key={n.id}><span className="node-number">{String(i+1).padStart(2,"0")}</span><span><strong>{titleOf(c,n.card)}</strong><small>{effectName[c?.effect]||c?.kind||n.id}</small></span></div>})}{deck.cards?.length>4&&<button className="subtle" onClick={()=>setDialog("detail")}>其餘 {deck.cards.length-4} 張卡牌</button>}</div>
    {defaults.length>0&&<div className="preview-defaults"><h3>預設參數</h3><dl>{defaults.slice(0,4).map((f,i)=><div key={i}><dt>{f.label}</dt><dd>{f.value}</dd></div>)}</dl></div>}
    </div><div className="preview-action"><span>{picked.status==="archived"?"已封存，保留既有引用":picked.status==="invalid"?"缺引擎驗證":count>=12?"批次已滿（12 組）":"可重複加入，分別設定參數"}</span><button className="primary" disabled={busy||count>=12||["archived","invalid"].includes(picked.status||"")} onClick={()=>add(deck)}><Icon name="plus" size={17}/>加入實例</button></div>
  </article>:<section className="sheet empty-line">選取組合後可檢視卡牌流程。</section>}</div>
  <footer className="batch-tray"><span className="tray-icon"><Icon name="layers" size={24}/></span><div><strong>{profile.name||"目前批次"}</strong><span aria-live="polite">{example?"用相同行情比較 102 與 110 元，先載入草稿":`已加入 ${count} 個實例`}</span></div>
  {example&&<button disabled={busy} onClick={example}>載入雙組範例</button>}
  {count>0&&<button className="tray-list" onClick={()=>setDialog("queue")}>查看清單</button>}<a className="primary" href={stageLink("settings")}>批次設定 <Icon name="arrow" size={16}/></a></footer>
  {dialog==="detail"&&deck&&<StudioDialog title={deck.name+" · 接線與效果"} close={()=>setDialog(null)}><Suspense fallback={<p role="status">正在繪製流程圖…</p>}><DeckFlowDetail deck={deck} cards={cards} evidence={picked?.evidence}/></Suspense></StudioDialog>}
  {dialog==="cards"&&<StudioDialog title="卡牌庫" close={()=>setDialog(null)}><label>查看單一卡牌<select value={pickedCard?.id||""} onChange={e=>setCardId(e.target.value)}>{cards.map(c=><option key={c.id} value={c.id}>{titleOf(c,c.id)}</option>)}</select></label>{pickedCard&&<><h3>{titleOf(pickedCard,pickedCard.id)}</h3>{pickedCard.description&&<p>{pickedCard.description}</p>}
      {pickedCard.superpy&&<div className="broker-route"><strong>{pickedCard.superpy.supported?"SuperPy 本機模擬":"僅供紙上回放"}</strong>
        <span>{pickedCard.superpy.reason||(pickedCard.superpy.tif?"現股整張限價 "+pickedCard.superpy.tif:"不送單")}</span>
        {pickedCard.superpy.hint&&<span>{pickedCard.superpy.hint}</span>}
        {pickedCard.superpy.supported&&pickedCard.superpy.requires.map((k:string)=><span key={k}>{catalog?.broker?.services[k]||k}</span>)}</div>}<p>{effectName[pickedCard.effect]||pickedCard.effect} · {pickedCard.shareable?"可共用唯讀計算":"各實例獨立執行"}</p><dl className="fact-list">{["inputs","outputs"].map((key,i)=><div key={key}><dt>{i?"輸出":"輸入"}</dt><dd>{Object.entries(pickedCard[key]||{}).map(([n,p])=>n+" · "+(p as Json).type).join("、")||"無"}</dd></div>)}</dl><details><summary>完整卡牌資料</summary><pre>{JSON.stringify(pickedCard,null,2)}</pre></details></>}</StudioDialog>}
  {dialog==="queue"&&<StudioDialog title="本次批次的組合" close={()=>setDialog(null)}><ol>{profile.instances.map(n=><li key={n.id}>{catalog?.decks.find(d=>d.deck.id===n.deck_id&&d.deck.version===n.deck_version)?.deck.name||n.deck_id} · v{n.deck_version} · {n.id}</li>)}</ol><a className="primary" href={stageLink("settings")} onClick={()=>setDialog(null)}>調整批次設定</a></StudioDialog>}
 </>;
}
