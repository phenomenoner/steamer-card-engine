import { useMemo,useRef, useState, type Dispatch, type SetStateAction } from "react";
import type { Json, Run } from "./workbenchV3Api";
import "./run-desk.css";

type Setter<T> = Dispatch<SetStateAction<T>>;
export type RunDeskProps = {
  run: Run | null; runs: Run[] | null; runId: string; setRunId: Setter<string>;
  cards:Json[]; hasDraft:boolean; copyRun:()=>void;
  fresh: boolean; busy: boolean; refreshRun: (id?: string) => Promise<void>;
  control: (action: string, extra?: Json) => Promise<void>;
  playing: boolean; setPlaying: Setter<boolean>; interval: number; setPlaybackInterval: Setter<number>;
  paperAction: string; setPaperAction: Setter<string>; orderId: string; setOrderId: Setter<string>;
  price: string; setPrice: Setter<string>; instance: string; setInstance: Setter<string>;
  fromInstance: string; setFromInstance: Setter<string>; symbol: string; setSymbol: Setter<string>;
  lots: string; setLots: Setter<string>;
  paperPreview: {action:string; extra:Json; revision:number; confirmation:string; summary:Json} | null;
  paperConfirmed: boolean; setPaperConfirmed: Setter<boolean>; invalidatePaper: () => void;
  previewPaper: () => Promise<void>; confirmPaper: () => Promise<void>;
};
import {batchEvidence,InstanceEvidence,outcome,status} from "./RunEvidence";
import StudioDialog from "./StudioDialog";
const describe = (value:unknown) => JSON.stringify(value, null, 2);
const text = (value:unknown) => value == null ? "—" : typeof value === "object" ? describe(value) : String(value);
const rows = (value:unknown):Json[] => Array.isArray(value) ? value : [];
const entries = (value:unknown):[string,Json][] => value && typeof value === "object" && !Array.isArray(value) ? Object.entries(value as Record<string,Json>) : [];

function Pages<T>({items, render, empty}: {items:T[]; render:(item:T, index:number)=>React.ReactNode; empty:string}) {
  const [page,setPage] = useState(0);
  const size = 3, last = Math.max(0, Math.ceil(items.length / size) - 1), current = Math.min(page,last);
  return items.length ? <><div className={"rd-list"+(items.length===2?" rd-pair":"")}>{items.slice(current*size,current*size+size).map((item,i)=>render(item,current*size+i))}</div>{last>0 && <div className="rd-pagination"><button type="button" disabled={current===0} onClick={()=>setPage(current-1)}>上一頁</button><span>{current+1} / {last+1}</span><button type="button" disabled={current===last} onClick={()=>setPage(current+1)}>下一頁</button></div>}</> : <p className="rd-empty">{empty}</p>;
}

function PaperSummary({summary,current}:{summary:Json;current?:Json}){
  const action=summary.operation.action, result=summary.result;
  if(action==="allocate_position") return <p>將 {result.symbol} 的 {result.lots} 張從「{result.from_instance??"未分配"}」移至「{result.instance}」，成本 {result.basis} 元。</p>;
  return <><p>{result.instance} · {result.symbol} · {status(result.side)} · 原委託 {result.lots} 張</p>
    {action==="cancel_order"?<p>撤銷剩餘 {current?.remaining_lots} 張。已成交的 {result.filled_lots} 張保留。</p>:
      <p>剩餘 {result.remaining_lots} 張的限價從 {current?.price} 元改為 {result.price} 元。</p>}
  </>;
}

export default function RunDesk(p:RunDeskProps) {
  const [tab,setTab] = useState<"instances"|"ledger"|"orders"|"paper"|"diagnostics">("instances");
  const stopDialog = useRef<HTMLDialogElement>(null);
  const run = p.run;
  const mismatch=!!run && run.id!==p.runId.trim();
  const locked = p.busy || !p.fresh || mismatch;
  const phase = run?.state.status;
  const canUse:Record<string,boolean>={advance:phase==="running",pause:phase==="running",resume:phase==="paused",reconcile:phase==="needs_reconcile"};
  const openOrders=entries(run?.state.ledger?.orders).filter(([,o])=>Number(o.remaining_lots)>0);
  const mustClear=!!run && openOrders.length>0 && (run.state.stop_requested||run.state.cursor>=run.state.frame_count);
  const left=run?run.state.frame_count-run.state.cursor:0;
  const adjustable=phase==="running"||phase==="paused";
  const evidence=useMemo(()=>run?batchEvidence(run):null,[run]);
  const [copying,setCopying]=useState(false);
  function prepareCancel(id:string) {
    p.setPlaying(false);p.invalidatePaper();p.setPaperAction("cancel_order");p.setOrderId(id);setTab("paper");
  }
  const tabs = [["instances","實例與節點"],["ledger","帳戶與部位"],["orders","紙上委託"],["paper","紙上操作"],["diagnostics","診斷"]] as const;
  const selectedOrder=openOrders.find(([key])=>key===p.orderId.trim())?.[1];
  const invalidPaper = p.paperAction === "allocate_position" ? !p.instance.trim() || !p.symbol.trim() || !Number.isInteger(Number(p.lots)) || Number(p.lots)<1 : !selectedOrder || (p.paperAction === "amend_order" && !(Number(p.price)>0));
  return <div className="run-desk">
    <div className={"rd-connect"+(run&&!adjustable?" rd-static":"")}><div><strong>執行接回</strong>
      <span className={!locked?"rd-fresh":"rd-stale"}>{p.busy?"正在處理…":mismatch?"識別已變更，請讀取執行":p.fresh?"已讀取最新狀態":p.runs===null?"尚未取得清單":!run&&!p.runs.length?"尚無執行紀錄":"請讀取最新狀態"}</span></div>
      <div className="rd-connect-controls">
        <label>執行識別<input disabled={p.busy} value={p.runId} onChange={e=>{p.invalidatePaper();p.setRunId(e.target.value)}} placeholder="輸入執行識別"/></label>
        <button type="button" disabled={p.busy||!p.runId.trim()} onClick={()=>void p.refreshRun()}>讀取執行</button>
        <label>既有執行<select value="" disabled={p.busy||!p.runs} onChange={e=>{if(e.target.value)void p.refreshRun(e.target.value)}}><option value="">選擇…</option>
          {p.runs?.map(r=><option key={r.id} value={r.id}>{r.plan.profile.name} · {status(r.state.status)} · {r.id}</option>)}
        </select></label>
      </div>
    </div>
    {!run ? <div className="rd-welcome"><h3>接回一個紙上執行</h3><p>{!p.runs?"請重新讀取清單，或輸入已知的執行識別。":p.runs.length ? "選擇既有執行或輸入識別，即可查看模擬進度。" : "選擇組合並完成預檢，即可在這裡控制回放。"}</p>{p.runs?.length===0&&<a className="primary" href="#v3">前往組合目錄</a>}</div> : <>
      <div className="rd-runbar"><div className="rd-run-identity"><span>回放時間 · {run.state.day&&run.state.day+" "}{run.state.at||"尚未步進"}</span><strong title={run.id}>{run.id}</strong><small>修訂 {run.revision} · {status(phase)} · 進度 {String(run.state.cursor ?? "—")} / {String(run.state.frame_count ?? "—")}</small></div>
        {(adjustable||phase==="needs_reconcile")&&<div className="rd-actions">
          {phase==="running"&&left>1&&<button disabled={locked||p.playing} onClick={()=>void p.control("advance",{limit:Math.min(64,left)})}>
            {left<=64?"跑完剩餘回放":"快轉 64 格"}</button>}{[["advance","步進"],["pause","暫停時鐘"],["resume","繼續"],["reconcile","核對"]].filter(([action])=>canUse[action]).map(([action,title])=>
          <button type="button" key={action} disabled={locked || !canUse[action] || (action==="reconcile"&&mustClear)} onClick={()=>void p.control(action)}>{title}</button>)}
          <button type="button" disabled={locked||["completed","stopped"].includes(phase)||run.state.stop_requested} onClick={()=>{p.setPlaying(false);stopDialog.current?.showModal()}}>停止</button>
        </div>}
        {adjustable&&<div className="rd-play"><button type="button" className="primary" disabled={(locked || phase!=="running") && !p.playing} onClick={()=>p.setPlaying(value=>!value)}>{p.playing ? "停止播放" : "播放回放"}</button>
          <label>每格間隔<select value={p.interval} onChange={e=>p.setPlaybackInterval(Number(e.target.value))}><option value={250}>0.25 秒</option><option value={500}>0.5 秒</option><option value={1000}>1 秒</option><option value={2000}>2 秒</option></select></label>
        </div>}
      </div>
      <dialog ref={stopDialog} className="rd-dialog" aria-labelledby="rd-stop-title"><h3 id="rd-stop-title">停止此紙上執行？</h3><p>在途狀態仍需核對。</p><div><button type="button" onClick={()=>stopDialog.current?.close()}>取消</button><button type="button" disabled={locked} onClick={()=>{stopDialog.current?.close(); void p.control("stop")}}>確認停止</button></div></dialog>
      {copying&&<StudioDialog title="從這批設定重新試跑？" close={()=>setCopying(false)}>
        <p>沿用「{run.plan.profile.name}」的版本、參數與來源設定，另開草稿。保存並預檢後才會建立新帳本，不帶入前批委託或持倉。</p>
        {p.hasDraft&&<p role="alert">目前批次設定有未保存的變更。建立副本會取代草稿。</p>}
        <div className="dialog-actions"><button onClick={()=>setCopying(false)}>取消</button>
        <button disabled={locked} className="primary" onClick={()=>{setCopying(false);p.copyRun()}}>{p.hasDraft?"取代草稿並建立副本":"建立副本"}</button></div>
      </StudioDialog>}
      {phase==="needs_reconcile"&&<div className="rd-pending" role="status">
        {openOrders.length>0?<><span>仍有 {openOrders.length} 筆在途委託。{mustClear?"請先核對並處理剩餘委託，再按「核對」。":"核對後可繼續回放。"}</span>
          <button disabled={locked} onClick={()=>setTab("orders")}>查看在途委託</button></>:<span>請核對帳戶與部位，再按「核對」{run.state.stop_requested?"完成停止":run.state.cursor<run.state.frame_count?"恢復執行":"結束回放"}。</span>}
      </div>}
      <div className="rd-tabs" role="tablist" aria-label="執行詳細資訊">{tabs.map(([id,title])=><button key={id} type="button" role="tab" aria-selected={tab===id} aria-controls={`rd-panel-${id}`} id={`rd-tab-${id}`} onClick={()=>{if(id==="paper") p.setPlaying(false); setTab(id)}}>{title}</button>)}</div>
      <div className={"rd-content rd-panel-"+tab} key={run.id+tab} role="tabpanel" id={`rd-panel-${tab}`} aria-labelledby={`rd-tab-${tab}`}>
        {tab==="instances" && evidence && <>
          <div className="rd-summary"><div><h3>{run.plan.profile.name}</h3>
            <span>{run.plan.source.title||run.plan.source.id} · {run.plan.source.date} · {run.plan.profile.account_mode==="shared"?"共用帳戶":"獨立帳戶"}
              {evidence.pools>0&&` · 跨組共用選股 ${evidence.pools} 次`}
              {evidence.signals>0&&` · 共用價量判斷 ${evidence.signals} 次`}
              {evidence.carried?" · 已承接部位，下方只列本批委託":""}</span></div>
            <button disabled={locked} onClick={()=>{p.setPlaying(false);setCopying(true)}}>用這批設定另存副本</button>
          </div>
          {run.plan.broker&&run.state.ledger.superpy&&<details className="broker-reports">
            <summary>模擬回報 {run.state.ledger.superpy.reports.length} 筆 · 未連線券商</summary>
            <p>整股成交行情 {run.state.ledger.superpy.quotes} 筆 · 零股行情 {run.state.ledger.superpy.odd_quotes} 筆 · 期初庫存 {run.state.ledger.superpy.inventory_rows} 筆</p>
            {run.state.ledger.superpy.reports.map(({kind,id,row}:Json,i:number)=><div key={i}>
              {row.TradeDate} · {row.OrderNo} · {run.state.ledger.orders[id].instance} · {row.StockID} · {row.Side==="buy"?"買":"賣"} · {kind==="ExecReport"?
                `成交 ${row.DealQtyN} 張，每股 ${row.PriceN} 元，累計 ${row.SumQtyN} 張`:
                row.OrderFunc==="New"?`${row.TimeInForceN==="T"?"IOC":"ROD"} 委託確認 ${row.Qty} 張`:row.OrderFunc==="Cancel"?"餘量撤銷":`改價至 ${row.Price} 元`}
            </div>)}
          </details>}
          <Pages key={run.id} items={rows(run.plan.members)} empty="目前沒有實例。" render={member=>{
            const id=member.id,item=run.state.instances[id];
            if(!item)return <p key={id}>{id} · 未取得實例狀態</p>;
            return <article className="rd-item" key={id}>
              <div className="rd-item-head"><strong>{id} · {member.plan.name} v{member.deck_version}</strong>
                {adjustable?<div><button disabled={locked} onClick={()=>void p.control(item.status==="held"?"resume_instance":"hold_instance",{instance:id})}>
                  {item.status==="held"?"恢復實例":"暫停新意圖"}</button></div>:<span className="rd-result-label">{outcome(evidence,id,item,phase)}</span>}
              </div>
              {item.status==="held"&&adjustable&&<p>已暫停新意圖，原單仍按行情撮合。</p>}
              <InstanceEvidence member={member} instance={item} cards={p.cards} evidence={evidence} closedDay={run.plan.source.id==="calendar-closed"}/>
              {item.status==="held"&&!adjustable&&<p>此實例已暫停新意圖。</p>}
              <details><summary>節點詳細資料</summary><pre>{describe(item.nodes)}</pre></details>
            </article>
          }}/>
        </>}
        {tab==="ledger" && <Pages items={entries(run.state.ledger?.accounts)} empty="目前沒有帳戶資料。" render={([id,account])=><article className="rd-item" key={id}><strong>帳戶 {id}</strong><p>現金 {text(account.cash)} · 保留 {text(account.reserved_cash)}</p>{rows(account.positions).length ? <ul>{rows(account.positions).map((position,i)=><li key={i}>{text(position.symbol)} · {position.side==="short"?"空單":position.side==="long"?"多單":text(position.side)} · {text(position.lots)} 張 · 成本 {text(position.basis)} · 歸屬 {text(position.instance??"尚未分配")}</li>)}</ul> : <p>目前無部位。</p>}</article>}/>}
        {tab==="orders" && <Pages items={entries(run.state.ledger?.orders).sort(([,a],[,b])=>Number(!!b.remaining_lots)-Number(!!a.remaining_lots))} empty="目前無委託。" render={([id,order])=><article className="rd-item" key={id}>
          <strong>{id} · {status(order.status)}{evidence?.carried&&!evidence.orders.some(o=>o.id===id)?" · 前批紀錄":""}</strong>
          <p>{text(order.instance)} · {text(order.symbol)} · {status(order.side)} · {text(order.lots)} 張 · 成交 {text(order.filled_lots)} 張 · 剩餘 {text(order.remaining_lots)} 張 · 限價 {text(order.price)} 元</p>
          {order.remaining_lots>0&&<button disabled={locked} onClick={()=>prepareCancel(id)}>準備撤單</button>}
        </article>}/>}
        {tab==="paper" && <div className="rd-paper"><div><h3>紙上操作預覽</h3><datalist id="rd-open-orders">{openOrders.map(([id,o])=><option key={id} value={id}>{o.symbol} · {o.remaining_lots} 張</option>)}</datalist><fieldset className="rd-form" disabled={locked}><label>操作<select value={p.paperAction} onChange={e=>{p.setPaperAction(e.target.value); p.invalidatePaper()}}><option value="cancel_order">撤銷委託</option><option value="amend_order">修改委託價格</option><option value="allocate_position" disabled={run.plan.profile.account_mode!=="shared"}>分配部位（共用帳戶）</option></select></label>{p.paperAction!=="allocate_position" ? <label>委託識別<input list="rd-open-orders" autoComplete="off" value={p.orderId} onChange={e=>{p.setOrderId(e.target.value); p.invalidatePaper()}}/></label> : <><label>實例識別<input value={p.instance} onChange={e=>{p.setInstance(e.target.value); p.invalidatePaper()}}/></label><label>原歸屬實例（未分配可留空）<input value={p.fromInstance} onChange={e=>{p.setFromInstance(e.target.value); p.invalidatePaper()}}/></label><label>標的<input value={p.symbol} onChange={e=>{p.setSymbol(e.target.value); p.invalidatePaper()}}/></label><label>數量（張）<input type="number" min="1" step="1" value={p.lots} onChange={e=>{p.setLots(e.target.value); p.invalidatePaper()}}/></label></>}{p.paperAction==="amend_order" && <label>新價格<input value={p.price} onChange={e=>{p.setPrice(e.target.value); p.invalidatePaper()}}/></label>}</fieldset>
        {p.paperAction!=="allocate_position"&&<div className="rd-order-hints">
          {openOrders.length===0?<p>目前沒有在途委託。</p>:<>
            <p>選一筆在途委託，或輸入上方識別。</p>
            {openOrders.map(([id,o])=><button key={id} disabled={locked} aria-pressed={p.orderId===id}
              onClick={()=>{p.setOrderId(id);p.invalidatePaper()}}>
              {o.instance} · {o.symbol} · {status(o.side)} · {o.price} 元 · 待成交 {o.remaining_lots} 張 · {id.slice(-6)}
            </button>)}
          </>}
        </div>}
        <button type="button" className="rd-primary" disabled={locked || invalidPaper} onClick={()=>void p.previewPaper()}>預覽操作</button></div>{p.paperPreview && <div className="rd-confirm"><h3>確認紙上操作</h3><PaperSummary summary={p.paperPreview.summary} current={selectedOrder}/>
          <details><summary>完整操作資料</summary><pre>{describe(p.paperPreview.summary)}</pre></details><label className="rd-check"><input type="checkbox" checked={p.paperConfirmed} onChange={e=>p.setPaperConfirmed(e.target.checked)}/>已核對此預覽，確認執行</label><div><button type="button" className="rd-primary" disabled={locked || !p.paperConfirmed} onClick={()=>void p.confirmPaper()}>確認紙上操作</button><button type="button" onClick={p.invalidatePaper}>取消</button></div></div>}</div>}
        {tab==="diagnostics" && <><h3>診斷</h3>{rows(run.state.diagnostics).length ? <ul>{rows(run.state.diagnostics).map((d,i)=><li key={i}>{[d.at,d.instance,d.node,text(d.message||d.detail||d.reason||d.code||d)].filter(Boolean).join(" · ")}</li>)}</ul> : <p className="rd-empty">目前沒有診斷訊息。</p>}<details><summary>完整帳本、共用計算與診斷</summary><pre>{describe({ledger:run.state.ledger,share_receipts:run.state.share_receipts,diagnostics:run.state.diagnostics,subscriptions:run.state.subscriptions})}</pre></details></>}
      </div>
    </>}
  </div>;
}
