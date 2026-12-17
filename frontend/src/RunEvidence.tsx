import type {Json,Run} from "./workbenchV3Api";
import {cardTitle,parameters} from "./batchParameters";

const captions:Record<string,string>={
  running:"運行中",paused:"時鐘已暫停",stopped:"已停止",completed:"已完成",held:"已暫停新意圖",
  recovering:"恢復中",unknown:"未知，待核對",needs_reconcile:"待核對",waiting:"等待條件",
  done:"已完成",ready:"就緒",open:"在途",working:"在途",partially_filled:"部分成交",
  filled:"已成交",cancelled:"已撤銷",canceled:"已撤銷",skipped:"已略過",error:"錯誤",expired:"已過期",
  unsupported:"不支援",buy:"買進",sell:"賣出",short:"先賣",cover:"回補",long:"多單"
};
export const status=(value:unknown)=>typeof value==="string" ? captions[value]||value : "未知";

// Only orders submitted after the most recent carryover belong to this replay.
export function batchEvidence(run:Run) {
  const ledger=run.state.ledger, audit:Json[]=ledger?.audit||[];
  let start=audit.length;
  while(start>0 && audit[start-1].kind!=="carryover") start--;
  const orders=new Map<string,Json>(), fills=new Map<string,Json[]>();
  for (const event of audit.slice(start)) {
    if(event.kind==="submit" && ledger.orders[event.order.id]) orders.set(event.order.id,ledger.orders[event.order.id]);
    if(event.kind==="fill"){
      const list=fills.get(event.order_id)||[];
      list.push(event);
      fills.set(event.order_id,list);
    }
  }
  const shared=(run.state.share_receipts||[]).filter((receipt:Json)=>
    !receipt.diagnostic && new Set(receipt.consumers?.map((c:Json)=>c.instance)).size>1);
  const pools=shared.filter((receipt:Json)=>receipt.kind==="pool").length;
  const signals=shared.filter((receipt:Json)=>receipt.kind==="tick_predicate").length;
  return {orders:[...orders.values()],fills,carried:start>0,pools,signals};
}

export function outcome(evidence:ReturnType<typeof batchEvidence>,id:string,item:Json,phase:string) {
  const orders=evidence.orders.filter(o=>o.instance===id);
  if (orders.some(o=>o.remaining_lots>0)) return "仍有在途委託";
  if (orders.some(o=>o.filled_lots>0)) return "有紙上成交";
  if (orders.length) return "有委託，未成交";
  if (phase!=="completed") return status(phase);
  const nodes=Object.values(item.nodes) as Json[];
  if (nodes.some(n=>n.alerts?.length)) return "已發出本機通知";
  if (nodes.some(n=>n.outputs?.notification?.paper_intents?.some((i:Json)=>i.paper_intent==="preview"))) return "零股預覽，無委託";
  if (nodes.some(n=>n.entry_block || n.outputs?.signal)) return "達標，未建立委託";
  if (nodes.some(n=>n.observation && !n.order_id)) return "未達門檻";
  return "本批無委託";
}

function observationText(node:Json,spec:Json) {
  const tick=node.trigger||node.observation, values=spec.values;
  if (!tick) return node.entry_block||"";
  const quote=`${tick.at} ${tick.symbol}，${tick.price} 元、單筆 ${tick.lots} 張`;
  if (node.trigger?.branch) return `${quote}，${tick.branch}。`;
  if (node.trigger) return `${quote}，觸發紙上委託。`;
  if (node.entry_block) return node.entry_block;
  if (node.order_id) return "";
  if (Number(tick.price)<Number(values.price))
    return `觀察期間最高成交價為 ${tick.price} 元，未達 ${values.price} 元（${tick.at} ${tick.symbol}）。`;
  if (spec.card==="volume" && tick.lots<Number(values.quantity))
    return `符合價格的單筆成交量最高 ${tick.lots} 張，未達 ${values.quantity} 張（${tick.at} ${tick.symbol}，${tick.price} 元）。`;
  return "";
}

const checkNames:Record<string,string>={price:"成交價",total:"當日累計量",pct:"漲跌幅",minute:"開盤後分鐘",regular:"非試撮",fresh:"行情新鮮度"};
function SmartEvents({node}:{node:Json}){
  return <>
    {node.activated_at&&<div>子卡啟動於 {node.activated_at}</div>}
    {Array.isArray(node.checks)&&<details><summary>條件明細（{node.checks.filter((c:Json)=>c.passed===true).length} / {node.checks.length}）</summary>
      {node.checks.map((c:Json)=>{
        const [symbol,key]=c.key.split(".");
        const units:Record<string,string>={price:" 元",total:" 張",minute:" 分"};
        const measured=c.value==null?"":key==="pct"?Number(c.value).toFixed(2)+"%":
          ["fresh","regular"].includes(key)?"":c.value+(units[key]||"");
        const reason:Record<string,string>={stale_data:"行情過期",missing_data:"缺資料",unavailable_data:"資料尚未可用"};
        return <div key={c.key}>{c.observed_at?.slice(11,16)} {symbol} · {checkNames[key]||key} {measured} · {c.passed===true?"通過":c.passed===false?"未通過":reason[c.reason]||"資料待核對"}</div>;
      })}</details>}
    {node.checks&&!Array.isArray(node.checks)&&<div>價格{node.checks.price?"達標":"未達標"} · 累計量{!node.checks.fresh?"過期或缺漏":node.checks.volume?"達標":"未達標"}</div>}
    {node.schedule?.map((r:Json)=><div key={r.day+r.at}>{r.day} {r.at} · 排程 {r.lots} 張，成交 {r.filled} 張</div>)}
    {node.alerts?.length>0&&<details><summary>通知紀錄（{node.alerts.length}）</summary>
      {node.alerts.map((r:Json,i:number)=><div key={i}>{r.at} {r.symbol} · {r.detail}</div>)}</details>}
  </>;
}

export function InstanceEvidence({member,instance,cards,evidence,closedDay}:{
  member:Json;instance:Json;cards:Json[];evidence:ReturnType<typeof batchEvidence>;closedDay:boolean
}){
  const orders=evidence.orders.filter(o=>o.instance===member.id);
  const filled=orders.reduce((sum,o)=>sum+o.filled_lots,0);
  const remaining=orders.reduce((sum,o)=>sum+o.remaining_lots,0);
  const nodes:Json[]=member.plan.cards;
  const byId=new Map(nodes.map(n=>[n.id,n]));
  return <>
    <p className="rd-outcome">本批委託 {orders.length} 筆 · 成交 {filled} 張 · 在途 {remaining} 張
      {closedDay&&" · 休市日，無行情"}
    </p>
    <ol className="rd-evidence">
      {member.plan.order.map((id:string)=>{
        const spec=byId.get(id),node=instance.nodes[id];
        if(!spec||!node) return <li key={id}>{id} · 無節點資料</li>;
        const observation=observationText(node,spec);
        const pool=node.outputs?.pool?.symbols;
        const detail=instance.status==="held" && node.state==="waiting" && !node.order_id && !spec.shareable ?
          "暫停期間不檢查新意圖。":node.detail;
        return <li key={id}>
          <div className="rd-evidence-label">{cardTitle(cards,spec)}<small>{parameters(cards,spec)}</small></div>
          <div>
            {observation&&<div>{observation}</div>}
            {detail!==observation&&!(observation&&node.state==="expired")&&<span>{detail||status(node.state)}</span>}
            <SmartEvents node={node}/>
            {pool?.length>0&&<span> {pool.join("、")}</span>}
          </div>
        </li>
      })}
    </ol>
    {orders.map(order=><div key={order.id} className="rd-trade">
      <span>{order.symbol} · {status(order.side)} {order.lots} 張 · {status(order.status)}</span>
      {evidence.fills.get(order.id)?.map(f=><span key={f.effect_id}>{f.at} 成交 {f.lots} 張，每股 {f.price} 元</span>)}
      {order.remaining_lots>0&&<span>限價 {order.price} 元，尚餘 {order.remaining_lots} 張</span>}
    </div>)}
  </>;
}
