import {useState} from "react";
import {api, type Json} from "./workbenchV3Api";
import StudioDialog from "./StudioDialog";
import "./branch-verification.css";

const labels:Record<string,string> = {
  no_signal:"未達進場價", no_fill:"進場未成交", hold:"區間內等待",
  entry:"觸價買進", take:"停利先到", loss:"停損先到", reversal:"觸發後反轉",
  partial_reversal:"部分出場後反轉", clock:"到期出場", clock_unfilled:"到期出場未成",
  clock_take:"到期同時停利", clock_loss:"到期同時停損", wait_child:"子單等待",
  full_exit:"全數成交出場", partial_expiry:"母單部分成交到期", split_entry:"母單分批成交",
  partial_exit:"子單部分成交",
  trail_inactive:"未達移動出場啟動價",trail_hold:"墊高後尚未回落至門檻",trail_exit:"墊高後回落出場",trail_missed:"回落觸發後未成交",
  total_hit:"累計量達標",cumulative:"兩筆累計後達標",flat:"持平未觸發",change_hit:"漲跌幅達標",
  both_hit:"價量同時達標",price_only:"僅價格達標",volume_only:"僅累計量達標",
  alternative_loss:"回落分支達標",volume_only_wait:"量達標、價格仍須等待",
  observe_below:"觀察標的 A 未達標",second_below:"A 達標、B 未達標",cross_entry:"跨標的進場",
  cross_missed:"觸發後目標超出限價",cross_split:"跨標的分批成交",
  bubble_hold:"持有原始庫存",bubble_take:"庫存停利",bubble_loss:"庫存停損",bubble_partial:"部分賣出後只處理餘量",
  small_print:"單筆量不足",ma_flat:"收線持平",ma_opposite:"反向穿越不觸發",ma_gap:"缺一根收線",
  ma_cross:"均線穿越後成交",ma_unfilled:"均線穿越後超出限價",
  schedule_fill:"按日曆與上限執行",schedule_thin:"各時點只有一張可成交",missed_slot:"首個時點缺成交",
  outside_slots:"只有時段外有成交",calendar_closed:"只有休市或到期後有成交",
  schedule_below:"有效期內未達觸發價",retry_after_miss:"首次觸發未成交，觀察後續排程",
  odd_board_only:"整股達標、零股未達",odd_preview:"零股達標只預覽",risk_events:"持倉穩定，收到風險事件",
  risk_drawdown:"持倉回落與風險事件",alert_below:"通知門檻下緣",alert_cooldown:"連續達標與冷卻",
  alert_cumulative:"累計量跨越門檻",alert_price_only:"價量分別達標",pool_ranking:"前日量變動與同量排名",
  pool_rotation:"換股後再達標",pool_snapshot:"確認股池成員",
};
const status:Record<string,string> = {filled:"成交", canceled:"餘量撤銷"};
const checks:Record<string,string> = {
  target:"委託標的", signal:"觀察標的、觸發價與條件",orders:"委託順序", reports:"回報數量", quantity:"數量核對", branch:"分支選擇",
  armed:"啟動條件", basis:"成交基準及停利停損價", trigger:"觸發價與時間",
  activation:"子卡啟動時間", fills:"成交順序與數量", price:"成交價格與標的",order_time:"委託時間",
  alerts:"通知對象、原因與時間",pool:"股池成員",membership:"盤中股池更新",preview_shares:"預覽股數",
  board_ignored:"排除整股行情",state:"節點狀態",calendar:"有效交易日",journal_from:"紀錄來源",limits:"委託限價",
};

function formatFact(field:string, value:any):string {
  if(value===undefined||value===null) return "缺少資料";
  if(field==="pool"||field==="calendar") return value.join("、")||"無";
  if(field==="alerts") return value.map((e:Json)=>
    e.at+" "+e.symbol+" "+(({priceNotice:"觸價",breakoutNotice:"價量突破"} as Record<string,string>)[e.reason]||e.reason)
  ).join("、")||"無通知";
  if(field==="membership") return value.map((e:Json)=>e.at+" "+e.symbols.join("、")).join(" → ");
  if(field==="preview_shares") return value+" 股";
  if(field==="board_ignored") return value?"已排除":"未排除";
  if(field==="state") return value==="done"?"已完成":value==="skipped"?"未觸發":String(value);
  return String(value);
}

function Observations({item}:{item:Json}) {
  const expected=item.expected.observations||{};
  return <>{Object.entries(expected).map(([id,values])=>
    <div className="branch-facts" key={id}>
      <strong>節點 {id}</strong>
      {Object.entries(values as Json).map(([field,wanted])=>{
        const actual=item.result.observations?.[id]?.[field];
        const differs=JSON.stringify(wanted)!==JSON.stringify(actual);
        return <div key={field} className={differs?"mismatch":""}>
          {checks[field]||field}　{formatFact(field,actual)}
          {differs&&<div>預期　{formatFact(field,wanted)}</div>}
        </div>;
      })}
    </div>
  )}</>;
}

function FillSequence({fills}:{fills:Json[]}) {
  return fills.length?<>{fills.map((f,i)=><div key={i}>{f.at} {f.side==="buy"?"買":"賣"} {f.lots} 張</div>)}</> : <>未成交</>;
}

function Comparison({item,activation}:{item:Json;activation?:string}) {
  const solo=item.isolated;
  const observed=item.competition;
  return <>
    {observed?.kind==="liquidity"&&<p className="open-lots">{observed.at}　{observed.symbol} 可成交 {observed.capacity} 張。
      {Object.entries(observed.peers).map(([id,n])=>id+" 成交 "+n+" 張").join("、")}，本實例成交 {observed.actual_lots} 張。</p>}
    {observed?.kind==="allocation"&&<p className="open-lots">{observed.symbol} 期初可用庫存從單獨執行的 {solo.opening_lots} 張變成合跑的 {item.opening_lots} 張，請核對批次分配。</p>}
    {!observed&&<p className="mismatch">單獨執行符合預期。未查到同時點成交量競爭或期初分配差異，需檢查合跑結果。</p>}
    <table className="branch-compare">
      <thead><tr><th scope="col">同一行情</th><th scope="col">單獨</th><th scope="col">合跑</th></tr></thead>
      <tbody>
        <tr><th scope="row">逐筆成交</th><td><FillSequence fills={solo.fills}/></td><td><FillSequence fills={item.result.fills}/></td></tr>
        {(solo.activated_at||activation)&&<tr><th scope="row">子卡啟動</th><td>{solo.activated_at||"未啟動"}</td><td>{activation||"未啟動"}</td></tr>}
        <tr><th scope="row">委託筆數</th><td>{solo.orders}</td><td>{item.result.orders}</td></tr>
        <tr><th scope="row">成交張數</th><td>{solo.filled_lots}</td><td>{item.result.filled_lots}</td></tr>
        <tr><th scope="row">期末張數</th><td>{solo.closing_lots}</td><td>{item.closing_lots}</td></tr>
      </tbody>
    </table>
  </>;
}

export function CaseRow({item}:{item:Json}) {
  const failed = item.failed_checks.length>0;
  const changed = !!item.shared_difference;
  const decisions = Object.values(item.result.decisions) as Json[];
  const decision = decisions.find(d=>d.armed)?.armed;
  const signal = decisions.find(d=>d.trigger&&!d.branch)?.trigger;
  const multi = item.steps.some((s:Json)=>s.symbol!=="DEMO-A");
  const exit = decisions.find(d=>d.trigger && d.branch);
  const activation = decisions.find(d=>d.activated_at)?.activated_at;
  const observed=Object.values(item.result.observations||{}) as Json[];
  const alerts=observed.filter(n=>n.alerts);
  const preview=observed.find(n=>n.preview_shares!==undefined);
  const previous=Object.entries(item.previous_volume||{});
  return <details>
    <summary>
      <strong>{labels[item.id.split("-")[0]]||item.id}{item.id.includes("-")?" "+item.id.split("-")[1]:""}</strong>
      <span>{alerts.length>0&&alerts.reduce((n,row)=>n+row.alerts.length,0)+" 次通知 · "}
        {preview&&"預覽 "+preview.preview_shares+" 股 · "}
        {item.closing_lots>0&&<strong className="open-lots">留倉 {item.closing_lots} 張 · </strong>}{item.broker.submitted} 筆委託 · {item.broker.exec_reports} 筆成交回報</span>
      <b className={failed?"mismatch":changed?"open-lots":""}>{failed?"不符":changed?"有差異":"符合"}</b>
    </summary>
    <div className="branch-body">
      {failed&&<>
        <p className="mismatch">未通過 {item.failed_checks.map((k:string)=>checks[k]||k).join("、")}</p>
        <p>預期　{item.expected.orders.length?item.expected.orders.map((o:[string,number,string],i:number)=>
          item.expected.order_times[i]+" "+item.expected.target+" "+(o[0]==="buy"?"買":"賣")+" "+o[1]+" 張，成交 "+item.expected.filled[i]+" 張"
        ).join(" → "):"沒有委託"}{item.expected.branch&&" · "+item.expected.branch}</p>
      </>}
      {changed&&<p>合跑差異　{item.shared_difference.map((k:string)=>checks[k]||k).join("、")}</p>}
      {item.isolated&&<Comparison item={item} activation={activation}/>}
      {previous.length>0&&<p>前日成交量　{previous.map(([s,v])=>s+" "+v+" 張").join("、")}</p>}
      {item.steps.length>0&&<p>合成行情　{item.steps.map((s:Json)=>s.at+" "+(multi?s.symbol+" ":"")+
        (s.odd?"零股 ":"")+(s.volume===0?"無成交":s.price+" 元"+(s.volume?" × "+s.volume+" 張":""))).join(" → ")}。同一交易日與盤別內，後續同標的沿用前價。</p>}
      <Observations item={item}/>
      {signal&&<p>{signal.at}　{signal.symbol} {signal.price} 元 · {signal.branch||"條件達標"}，委託目標 {item.expected.target}</p>}
      {exit&&<p>{exit.trigger.at}　選擇「{exit.branch}」出場 · 觸發價 {exit.trigger.price} 元</p>}
      {activation&&<p>{activation}　開始依母單已成交量監看出場</p>}
      {decision&&<p>成交基準 {decision.basis} 元 · 停利 {decision.take} 元 · 停損 {decision.loss} 元</p>}
      {item.result.order_trace.map((o:Json,i:number)=><p key={i}>{o.at}　{o.side==="buy"?"買進":"賣出"} {o.symbol} {o.lots} 張 · 限價 {o.price} 元 · 已成 {o.filled_lots} 張 · {status[o.status]||o.status}</p>)}
      {item.result.fills.map((f:Json,i:number)=><p key={"fill"+i}>{f.at}　{multi&&f.symbol+" "}{f.side==="buy"?"買進":"賣出"}成交 {f.lots} 張 · {f.price} 元</p>)}
      {item.net_lots_change>0?<strong className="open-lots">本輪買進尚有 {item.net_lots_change} 張未賣出</strong>:
        <p>期初 {item.opening_lots} 張 → 期末 {item.closing_lots} 張</p>}
    </div>
  </details>;
}

export default function BranchVerification({deck}:{deck:Json}) {
  const [open,setOpen] = useState(false);
  const [pending,setPending] = useState(false);
  const [error,setError] = useState("");
  const [proof,setProof] = useState<Json|null>(null);
  async function run() {
    setOpen(true);
    if(pending) return;
    setPending(true);
    setProof(null);
    setError("");
    try {
      setProof(await api.verify(deck.id,deck.version));
    } catch(e) {
      setError(e instanceof Error?e.message:"無法取得本機驗證結果。");
    } finally {
      setPending(false);
    }
  }
  return <>
    <button className="subtle verify-trigger" onClick={run}>驗證分支</button>
    {open&&<StudioDialog title="策略分支驗證" close={()=>setOpen(false)}>
      <section className="branch-check">
        <h3>{deck.name} · v{deck.version}</h3>
        <p>依卡牌接線與這個版本的參數自動產生情境，逐案重播 SuperPy 合成行情。各案獨立計算，未連線券商。</p>
        {pending&&<p role="status">正在核對訊號、通知與模擬成交…</p>}
        {error&&<p role="alert" className="mismatch">{error}</p>}
        {proof&&<>
          <div className={"branch-count "+proof.verdict} role="status">
            <strong>{proof.cases.length?`${proof.cases.length-proof.failed.length} / ${proof.cases.length} 項符合預期`:"目前接線無法產生自動情境"}</strong>
            <span>{proof.verdict==="passed"?"本機測例通過":proof.verdict==="failed"?"有行為不符":"仍缺測例"}</span>
          </div>
          {proof.gaps.map((gap:string)=><p key={gap}>{gap}</p>)}
          {proof.cases.map((item:Json)=><CaseRow key={item.id} item={item}/>)}
          <p>展開各案查看行情、節點結果和交易紀錄。張數只計本案目標標的，符合預期也可能留倉。</p>
        </>}
      </section>
    </StudioDialog>}
  </>;
}
