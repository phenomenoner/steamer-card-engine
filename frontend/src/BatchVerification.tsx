import {useRef, useState} from "react";
import StudioDialog from "./StudioDialog";
import {CaseRow} from "./BranchVerification";
import {api, type Json, type Profile, type Preview} from "./workbenchV3Api";
import {parameters, cardTitle} from "./batchParameters";

const checks:Record<string,string> = {
  completion:"回放完整性", runtime:"執行狀態", ownership:"帳戶與實例歸屬",
  positions:"部位數量", allocation:"庫存分配", report_scope:"回報歸屬",
  request:"委託參數與短碼",fill_price:"成交價與行情",fill_time:"成交與送出時間",
  ack:"委託回報", execution_identity:"逐筆成交識別", liquidity:"行情可成交量",
  balance:"成交與撤餘數量", cash:"資金與預留", limit:"成交限價", resume:"中途恢復一致性",
};

const probeFields:Record<string,string> = {
  orders:"委託筆數",buy_lots:"買進張數",sell_lots:"賣出張數",positions:"期末庫存",
  order_times:"委託時間",order_lots:"每筆委託張數",notification_nodes:"通知節點",
  fills:"逐筆成交",branch:"分支",alerts:"通知次數",activated_at:"子卡啟動",triggered_at:"觸發時間",
};

function describe(value:unknown,field:string):string {
  if(Array.isArray(value)&&field!=="fills")return value.length?value.join("、"):"無";
  if(Array.isArray(value)) return value.length?value.map(f=>f.at+" "+f.symbol+" "+(f.side==="buy"?"買":"賣")+" "+f.lots+" 張 × "+f.price+" 元").join("\n"):"無成交";
  if(value&&typeof value==="object") return Object.entries(value).map(([key,v])=>key+" "+(v??"無")).join("\n");
  return String(value);
}

function ProbeResults({proof}:{proof:Json}) {
  const probes:Json[]=proof.probes;
  if(!probes.length)return null;
  const failed=probes.filter(p=>!p.passed).length;
  return <section className="probe-results" aria-label="自訂測例結果">
    <h4>自訂測例　{probes.length-failed} / {probes.length} 符合</h4>
    {probes.map((p,index)=>{
      const steps:Json[]=proof.input.probes[index].steps||[];
      return <details key={p.id} open={!p.passed}>
        <summary><strong>{p.id}</strong><span>{p.checks.length} 項核對</span>
          <b className={p.passed?"":"mismatch"}>{p.passed?"符合":"不符"}</b></summary>
        <div className="branch-body">
          <p>{steps.length?steps.map(s=>s.at+" "+(s.symbol||"DEMO-A")+" "+s.price+" 元"+(s.volume?" × "+s.volume+" 張":"")).join(" → "):"沿用原始合成行情"}</p>
          {p.failed_checks.length>0&&<p className="mismatch">帳本檢查　{p.failed_checks.map((k:string)=>checks[k]||k).join("、")}</p>}
          <table className="branch-compare">
            <thead><tr><th scope="col">實例與項目</th><th scope="col">預期</th><th scope="col">實際</th></tr></thead>
            <tbody>{p.checks.map((q:Json)=><tr key={q.instance+"."+q.field} className={q.passed?"":"probe-failure"}>
              <th scope="row">{q.instance}<br/>{probeFields[q.field]||q.field}</th>
              <td>{describe(q.expected,q.field)}</td><td>{!q.passed&&<strong>不符<br/></strong>}{describe(q.actual,q.field)}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </details>;
    })}
    <h4>自動分支測例　{proof.automatic_verdict==="passed"?"符合":proof.automatic_verdict==="failed"?"不符":"覆蓋不足"}</h4>
  </section>;
}

function download(proof:Json, full:boolean) {
  const content=full?proof:proof.input;
  const file=new Blob([JSON.stringify(content,null,2)],{type:"application/json"});
  const url=URL.createObjectURL(file);
  const link=document.createElement("a");
  link.href=url;
  link.download=(full?"steamer-evidence-":"steamer-verify-")+proof.batch_plan_id.slice(0,12)+".json";
  link.click();
  window.setTimeout(()=>URL.revokeObjectURL(url),1000);
}

function BatchResult({proof, preview, cards}:{proof:Json;preview:Preview;cards:Json[]}) {
  const members:Json[] = proof.members;
  const focus = members.find(m=>m.failed)||members.find(m=>m.differences)||members.find(m=>m.gaps.length)||members[0];
  const [id,pick]=useState<string>(focus.id);
  const member=members.find(m=>m.id===id) || focus;
  const nodes:Json[]=preview.plan.members.find((m:Json)=>m.id===member.id).plan.cards;
  const changed=nodes.filter(n=>Object.keys(member.overrides[n.id]||{}).length);
  const problems=[...new Set<string>([...proof.baseline.failed_checks,...proof.paths.flatMap((p:Json)=>p.failed_checks)])];
  const gaps=members.filter(m=>m.gaps.length).length;
  const differences=members.reduce((n,m)=>n+m.differences,0);
  const failed=members.reduce((n,m)=>n+m.failed,0);
  const cases:Json[]=member.cases;
  return <>
    <div role="status" className={"branch-count "+proof.verdict}>
      <strong>{proof.verdict==="passed"?"本機批次驗證通過":proof.verdict==="incomplete"?"仍有待核對項目":"批次驗證失敗"}</strong>
      <span>{members.length} 個實例 · {proof.paths.length} 條自動路徑{proof.probes.length>0&&" · "+proof.probes.length+" 個自訂測例"}</span>
    </div>
    <ProbeResults proof={proof}/>
    <div className="batch-proof-stats">
      <div><span>符合預期</span><strong>{proof.case_count?`${proof.case_count-differences-failed} / ${proof.case_count}`:"無自動案例"}</strong></div>
      <div><span>合跑差異</span><strong>{differences} 案</strong></div>
      <div><span>缺樣本</span><strong>{gaps} 個實例</strong></div>
    </div>
    <p>原始行情共 {proof.baseline.broker.submitted} 筆委託、{proof.baseline.broker.exec_reports} 筆成交回報。
      {proof.baseline.resume_equal?"中途存檔恢復與連續執行一致。":"恢復結果不一致。"}
    </p>
    {problems.length>0&&<p className="mismatch">待檢查　{problems.map(c=>checks[c]||c).join("、")}</p>}
    {proof.account_mode==="shared"&&<p>實例共用資金與成交量。若和單獨執行不同，請展開案例核對成交先後、可用量和庫存分配。</p>}
    <label className="proof-picker">查看實例
      <select value={member.id} onChange={e=>pick(e.currentTarget.value)}>
        {members.map(m=><option value={m.id} key={m.id}>{m.id} · {m.name} {m.failed?"（不符）":m.differences?"（合跑差異）":m.gaps.length?"（缺樣本）":""}</option>)}
      </select>
    </label>
    <div className="proof-member" key={member.id}>
      <strong>{member.deck_id} · v{member.deck_version}</strong>
      {changed.map(n=><p key={n.id}>本批覆寫　{cardTitle(cards,n)} · {parameters(cards,{...n,values:member.overrides[n.id]})}</p>)}
      <p>原始行情有 {member.baseline.broker.submitted} 筆委託、{member.baseline.broker.exec_reports} 筆成交回報。
        {member.baseline.broker.unreached.length>0&&"未送出委託的節點有 "+member.baseline.broker.unreached.join("、")+"。"}
      </p>
      {member.gaps.map((gap:string)=><p className="open-lots" key={gap}>{gap}</p>)}
      {cases.map(item=><CaseRow key={item.id} item={item}/>)}
    </div>
    <p>自動情境採用各實例覆寫後的參數和接線。每條合成行情都從同一份批次設定重新開始。留倉指模擬期末部位。</p>
  </>;
}

export default function BatchVerification({profile,revision,preview,cards,disabled}:{
  profile:Profile;revision:number;preview:Preview;cards:Json[];disabled:boolean;
}) {
  const [open,setOpen]=useState(false);
  const [pending,setPending]=useState(false);
  const [error,setError]=useState("");
  const [proof,setProof]=useState<Json|null>(null);
  const picker=useRef<HTMLInputElement>(null);
  async function run(file?:File) {
    setOpen(true);
    if(pending) return;
    setPending(true);
    setError("");
    setProof(null);
    try {
      if(file&&file.size>1048576)throw new Error("測例檔超過 1 MB。");
      const source=file?await file.text():undefined;
      const result=await api.verifyBatch(profile.id,revision,preview.preview_id,source);
      if(result.preview_id!==preview.preview_id || result.batch_plan_id!==preview.plan.batch_plan_id ||
          result.revision!==revision || result.profile_id!==profile.id || result.live!==false) {
        throw new Error("驗證與預檢版本不一致，請重新預檢。");
      }
      setProof(result);
    } catch(e) {
      setError(e instanceof Error?e.message:"未取得批次驗證結果。");
    } finally {
      setPending(false);
    }
  }
  return <>
    <button disabled={disabled} onClick={()=>run()}>驗證批次</button>
    {open&&<StudioDialog title="批次策略驗證" close={()=>setOpen(false)}>
      <section className="branch-check batch-proof">
        <h3>{profile.name} · 修訂 {revision}</h3>
        <p>SuperPy 本機模擬 · {profile.account_mode==="shared"?"共用":"獨立"}紙上帳戶。只重播驗證，不啟動批次或連線券商。</p>
        <div className="probe-actions">
          {proof&&<button type="button" onClick={()=>download(proof,false)}>匯出離線輸入</button>}
          <button type="button" disabled={pending} onClick={()=>picker.current?.click()}>匯入自訂測例</button>
          <input hidden ref={picker} type="file" aria-label="選擇自訂測例檔" accept=".json,application/json" onChange={e=>{
            const file=e.currentTarget.files?.[0];
            e.currentTarget.value="";
            if(file)run(file);
          }}/>
          {proof&&<button type="button" onClick={()=>download(proof,true)}>下載驗證結果</button>}
          {(error||!!proof?.probes?.length)&&<button type="button" disabled={pending} onClick={()=>run()}>只跑自動測例</button>}
        </div>
        <p className="probe-hint">離線輸入含策略與有效參數。可交給 AI 加入 probes 後匯回，系統會核對原批次。檔案只在本機處理。</p>
        {pending&&<p role="status">正在重播整批策略並核對成交、庫存與恢復結果…</p>}
        {error&&<p role="alert" className="mismatch">{error}</p>}
        {proof&&<BatchResult proof={proof} preview={preview} cards={cards}/>}
      </section>
    </StudioDialog>}
  </>;
}
