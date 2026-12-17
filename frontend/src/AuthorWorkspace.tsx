import {useEffect, useRef, useState} from "react";
import {v4, type OperatorRequest, type OperatorState, type Profile, type SuggestionPreview, type WorkshopDescription} from "./workbenchV3Api";
import "./AuthorWorkspace.css";

const show = (v:unknown) => JSON.stringify(v, null, 2) ?? "—";
const errorText = (e:unknown) => e instanceof Error ? e.message : String(e);

export function AuthorWorkspace({description}:{description:WorkshopDescription}) {
  const [state,setState]=useState<OperatorState|null>(null), [label,setLabel]=useState("");
  const [credential,setCredential]=useState<{id:string;label:string;credential:string}|null>(null);
  const [selected,setSelected]=useState<OperatorRequest|null>(null), [confirmed,setConfirmed]=useState(false);
  const [busy,setBusy]=useState(false), [error,setError]=useState(""), [notice,setNotice]=useState("");
  async function refresh() { const next=await v4.operator(); if(next.workspace_id!==description.workspace_id) throw new Error("工坊識別不一致，請重新連線。"); setState(next); }
  useEffect(()=>{void refresh().catch(e=>setError(errorText(e)))},[description.workspace_id]);
  async function act(operation:()=>Promise<unknown>, success:string) {setBusy(true);setError("");setNotice("");try {await operation();await refresh();setNotice(success)} catch(e) {setError(`${errorText(e)}。請重新讀取狀態後再決定，勿直接重送。`)} finally {setBusy(false)}}
  async function create() {setBusy(true);setError("");setNotice("");try {const value=await v4.connect(label.trim(),description.workspace_id);setCredential(value);setLabel("");try {await refresh()} catch(e) {setError(`連線已建立，但清單讀取失敗：${errorText(e)}`)}} catch(e) {setError(`建立結果未確認：${errorText(e)}。請重新讀取，勿直接重送。`)} finally {setBusy(false)}}
  async function copy(value:string) {try {await navigator.clipboard.writeText(value);setNotice("已複製。") } catch(e) {setError(`無法複製，請手動選取：${errorText(e)}`)}}
  const endpoint = new URL(v4.origin());
  const port = endpoint.port || (endpoint.protocol === "https:" ? "443" : "80");
  const metadata=`工坊位置：${endpoint.origin}\n工坊識別：${description.workspace_id}\n作者工具說明：python\\python.exe -B -m steamer_card_engine.workshop_v4_cli --help\n本機連線參數：--port ${port} --credential <憑證檔案路徑>`;
  return <section className="sheet form-sheet author-workspace"><h2>作者連線與授權</h2><p>讓作者查詢工坊並提出請求；操作員逐筆核對內容後決定。</p>
    {error&&<p role="alert">{error}</p>}{notice&&<p role="status">{notice}</p>}
    <details><summary>連線資訊與作者工具</summary><pre>{metadata}</pre><button onClick={()=>void copy(metadata)}>複製連線資訊</button><p>連線資訊不含憑證。憑證只在建立時顯示，請自行安全交付；作者工具的憑證檔案只包含憑證文字。連接埠請依上方工坊位置確認。</p></details>
    <div className="author-create"><label>作者連線名稱<input value={label} maxLength={60} onChange={e=>setLabel(e.target.value)}/></label><button disabled={busy||!label.trim()} onClick={()=>void create()}>建立連線</button><button disabled={busy} onClick={()=>void act(async()=>{},"已重新讀取。")}>重新讀取</button></div>
    {credential&&<div className="author-secret" role="region" aria-label="一次性憑證"><strong>一次性憑證 · {credential.label}</strong><p>關閉後不再顯示，請先複製並安全交付。</p><pre>{credential.credential}</pre><button onClick={()=>void copy(credential.credential)}>複製憑證</button><button onClick={()=>setCredential(null)}>關閉並清除</button></div>}
    <h3>作者連線</h3>{!state?<p>尚未讀取連線。</p>:state.connections.length===0?<p>尚無連線。</p>:<ul>{state.connections.map(c=><li key={c.id}>{c.label} · {c.id} · {c.revoked?"已撤銷":"有效"} {!c.revoked&&<button disabled={busy} onClick={()=>{if(window.confirm(`撤銷作者連線「${c.label}」(${c.id})？`)) void act(()=>v4.revokeConnection(description.workspace_id,c.id),"已撤銷連線。")}}>撤銷連線</button>}</li>)}</ul>}
    <h3>作者請求</h3>{state?.requests.length===0&&<p>目前沒有請求。</p>}<ul>{state?.requests.map(r=><li key={`${r.author_id}:${r.request_id}`}><strong>{r.title}</strong> · {r.action} · {r.status} <button onClick={()=>{setSelected(r);setConfirmed(false)}}>檢視內容</button></li>)}</ul>
    {selected&&<div className="author-request"><h3>核對請求</h3><dl><dt>標題</dt><dd>{selected.title}</dd><dt>動作</dt><dd>{selected.action}</dd><dt>目標</dt><dd>{selected.target.id} · v{selected.target.version}</dd><dt>作者</dt><dd>{selected.author_id}</dd><dt>請求</dt><dd>{selected.request_id}</dd><dt>狀態</dt><dd>{selected.status}</dd><dt>期限</dt><dd>{selected.expires_at||"—"}</dd><dt>摘要 digest</dt><dd><code>{selected.digest}</code></dd>{selected.execution_fingerprint&&<><dt>執行指紋</dt><dd><code>{selected.execution_fingerprint}</code></dd></>}</dl>{selected.evidence?.broker&&<div className="broker-route"><strong>SuperPy 本機模擬 · 未連線券商</strong>
       <span>委託 {selected.evidence.broker.submitted} 筆 · 成交回報 {selected.evidence.broker.exec_reports} 筆</span>
       {!!selected.evidence.broker.unreached?.length&&<span>本次沒有送出模擬委託的節點　{selected.evidence.broker.unreached.join("、")}</span>}
    </div>}<h4>完整內容</h4><pre>{show(selected.document)}</pre><label><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/> 我已核對動作、目標、完整內容與摘要</label><div><button disabled={busy||!confirmed} onClick={()=>{const request=selected;setSelected(null);setConfirmed(false);void act(()=>v4.decide("approve",description.workspace_id,request),"已送出核准並讀回狀態。")}}>核准</button><button disabled={busy||!confirmed} onClick={()=>{const request=selected;setSelected(null);setConfirmed(false);void act(()=>v4.decide("revoke",description.workspace_id,request),"已送出撤銷並讀回狀態。")}}>撤銷授權</button><button onClick={()=>{setSelected(null);setConfirmed(false)}}>關閉</button></div></div>}
  </section>;
}

export function SuggestionImport({profile,revision,edit}:{profile:Profile;revision:number|null;edit:(p:Profile)=>void}) {
  const [input,setInput]=useState(""), [boundPreview,setPreview]=useState<{key:string; result:SuggestionPreview}|null>(null), [busy,setBusy]=useState(false), [error,setError]=useState("");
  const generation=useRef(0), key=JSON.stringify([profile,revision]);
  const preview=boundPreview?.key===key ? boundPreview.result : null;
  useEffect(()=>{generation.current++;setPreview(null)},[key]);
  async function inspect() {const current=++generation.current;setPreview(null);setError("");setBusy(true);try {const doc:unknown=JSON.parse(input);const result=await v4.suggestion(doc,profile,revision);if(result.expected_revision!==revision || result.profile.id!==profile.id) throw new Error("預覽與目前設定不符，請重新預覽。");if(current===generation.current) setPreview({key,result})} catch(e) {if(current===generation.current)setError(`預覽失敗：${errorText(e)}`)} finally {setBusy(false)}}
  return <section className="sheet form-sheet suggestion-import"><h2>匯入作者建議</h2><p>預覽差異後可採用至目前草稿；採用不會自動保存或啟動。</p><label>選擇建議 JSON<input type="file" accept=".json,application/json" onChange={e=>{const current=++generation.current;setPreview(null);const file=e.target.files?.[0];if(file)void file.text().then(value=>{if(current===generation.current)setInput(value)}).catch(err=>{if(current===generation.current)setError(errorText(err))})}}/></label><label>建議內容<textarea rows={5} value={input} onChange={e=>{generation.current++;setPreview(null);setInput(e.target.value)}}/></label><button disabled={busy||!input.trim()} onClick={()=>void inspect()}>{busy?"正在預覽…":"預覽建議差異"}</button>{error&&<p role="alert">{error}</p>}{preview&&<div><h3>建議差異</h3>{preview.changes.length===0?<p>沒有變更。</p>:preview.changes.map((c,i)=><div key={i}><strong>{c.label}</strong><p>原本</p><pre>{show(c.before)}</pre><p>建議</p><pre>{show(c.after)}</pre></div>)}<button onClick={()=>{edit(preview.profile);setPreview(null)}}>採用至目前草稿</button></div>}</section>;
}
