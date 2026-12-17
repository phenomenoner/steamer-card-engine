import {useState} from "react";
import Icon from "./StudioIcon";
import StudioDialog from "./StudioDialog";
import BatchVerification from "./BatchVerification";
import type {Json,Preview,Profile} from "./workbenchV3Api";
import {cardTitle,parameters} from "./batchParameters";
import {cardExplanation} from "./flowLanguage";
export default function PlanReview(p:{profile:Profile;revision:number|null;preview:Preview|null;dirty:boolean;busy:boolean;carry:boolean;setCarry:(v:boolean)=>void;start:()=>Promise<void>;preflight:()=>Promise<void>;cards:Json[];reconnect:(id:string)=>void}) {
 const [details,setDetails]=useState<"plan"|"carry"|"members"|"share"|null>(null);
 const v=p.preview,prior=v?.carryover;
 const occupiedId=v?.occupied?.id||((prior?.status&&!["completed","stopped"].includes(prior.status))?prior.prior_run_id:undefined);
 const blocked=!!occupiedId || !!v?.carryover_block || !!prior?.outstanding?.length;
 const members:Json[]=v?.plan.members||[],shares:Json[]=v?.plan.share_candidates||[];
 return <section className="sheet review-sheet"><div className="sheet-head"><h2>{p.profile.name||"目前批次"}</h2>{v&&<span className="state-chip">已預檢 · 修訂 {p.revision}</span>}</div>
 {!v?<div className="empty-state"><Icon name="check" size={34}/><h3>{p.dirty||p.revision===null?"請先保存批次設定":"批次已可預檢"}</h3><p>預檢會核對組合的版本、接線、共用計算與帳戶狀態。</p>{p.dirty||p.revision===null?<a className="primary" href="#v3/settings">前往批次設定</a>:<button className="primary" disabled={p.busy} onClick={()=>void p.preflight()}>預檢已保存設定</button>}</div>:<>
 <dl className="fact-list"><div><dt>資料來源</dt><dd>{v.plan.source?.title||v.plan.source?.id}</dd></div><div><dt>紙上帳戶</dt><dd>{v.plan.profile?.account_mode==="shared"?"共用紙上帳戶":"獨立紙上帳戶"}</dd></div>
 <div><dt>固定組合</dt><dd><button className="subtle" onClick={()=>setDetails("members")}>{members.length} 個實例 · 查看版本 <Icon name="arrow" size={14}/></button></dd></div>
 <div><dt>唯讀計算共用候選</dt><dd>{shares.length?<button className="subtle" onClick={()=>setDetails("share")}>{shares.length} 組 · 查看共用範圍 <Icon name="arrow" size={14}/></button>:"本次沒有共用候選"}</dd></div>
 {v.plan.resources&&<div><dt>訂閱估計上限／來源容量</dt><dd>{v.plan.resources.pool_symbols_upper_bound} / {v.plan.resources.subscriptions_limit} · 紙上成交費用 0</dd></div>}
 </dl>
  {v.plan.broker&&<div className="broker-route"><strong>SuperPy 本機模擬</strong><span>已核對卡牌與參數 · 未連線券商</span></div>}
 <div className="review-conditions">
   <div className="sheet-head"><h3>本次執行條件</h3><a className="subtle" href="#v3/settings">返回調整</a></div>
   {members.map(m=><div className="review-member" key={m.id}>
     <strong>{m.id} · {m.plan.name} v{m.deck_version}</strong>
      {m.broker&&<p>{m.broker.mode==="cash_order"?"模擬現股委託 · "+m.broker.order_nodes.join("、"):m.broker.mode==="odd_preview"?"零股預覽 · 不送單":"本機計算與通知 · 不送單"}</p>}
     {m.plan.cards.map((n:Json)=><p key={n.id}>{cardTitle(p.cards,n)} · {parameters(p.cards,n)||cardExplanation(n)}</p>)}
   </div>)}
   {v.plan.profile.account_mode==="shared"&&<p>共用帳戶會按實例順序使用同一筆成交量與資金。若要各自比較，可改用獨立帳戶。</p>}
   {v.plan.profile.allocations?.map((a:Json)=><p key={JSON.stringify([a.instance,a.symbol])}>{a.instance} 分配 {a.symbol} {a.lots} 張</p>)}
   {v.plan.source.id==="calendar-closed"&&<p>此案例為休市日，只有收盤事件，沒有可撮合的行情。</p>}
 </div>
 {occupiedId&&<div role="alert" className="review-block">
   <span>「{v.occupied?.name||p.profile.name}」仍占用執行席位。請先核對該批次與在途委託。</span>
   <button disabled={p.busy} onClick={()=>p.reconnect(occupiedId)}>接回該批次</button>
 </div>}
 {v.carryover_block&&<p className="review-block" role="alert">{v.carryover_block.message} 如需從頭比較，請返回批次設定另存副本。</p>}
 {!prior?<p role="alert">預檢缺少承接狀態，請重新預檢。</p>:prior.required?<div className="v3-row"><button onClick={()=>setDetails("carry")}>查看前批部位承接</button><label className="v3-check"><input type="checkbox" checked={p.carry} disabled={blocked} onChange={e=>p.setCarry(e.target.checked)}/>已核對以上快照，同意承接</label></div>:<p>此預檢無需承接確認。</p>}
 <div className="dialog-actions">
   <button onClick={()=>setDetails("plan")}>完整預檢計畫</button>
    {v.plan.broker&&p.revision!==null&&!prior?.required&&!prior?.outstanding?.length&&
      <BatchVerification key={v.preview_id} profile={p.profile} revision={p.revision} preview={v} disabled={p.busy||p.dirty} cards={p.cards}/>}
   {blocked&&<button disabled={p.busy} onClick={()=>void p.preflight()}>重新預檢</button>}
   <button className="primary" disabled={p.busy||p.dirty||blocked||!prior||(prior.required&&!p.carry)} onClick={()=>void p.start()}><Icon name="play" size={15}/>啟動紙上執行</button>
 </div></>}
 {details&&v&&<StudioDialog title={{plan:"完整預檢計畫",carry:"前批部位承接",members:"固定組合版本",share:"唯讀計算共用候選"}[details]} close={()=>setDetails(null)}>{details==="members"?<ul>{members.map(m=><li key={m.id}>{m.id} · {m.deck_id} · v{m.deck_version}</li>)}</ul>:details==="share"?<ul>{shares.map((s,i)=><li key={i}>{(s.consumers||[]).map((c:Json)=>c.instance+" / "+c.node).join("、")}</li>)}</ul>:details==="carry"&&prior?<><p>前批 {prior.prior_run_id} · 修訂 {prior.prior_revision}</p>{prior.positions.map((n,i)=><p key={i}>{n.instance} · {n.symbol} · {n.side} · {n.lots} 張 · 成本 {n.basis}</p>)}{prior.outstanding?.map(x=><p key={x}>在途 {x}</p>)}</>:<pre>{JSON.stringify(v.plan,null,2)}</pre>}</StudioDialog>}</section>
}
