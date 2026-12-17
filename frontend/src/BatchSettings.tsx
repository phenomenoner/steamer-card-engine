import {useState} from "react";
import type {Catalog, Instance, Json, Profile, ProfileRecord} from "./workbenchV3Api";
import Icon from "./StudioIcon";
import StudioDialog from "./StudioDialog";
import {cardTitle,deckFor,fieldFor,idHint,instanceId,instanceIssues,parameters,profileDifferences,needsSmartSource,unit,validId} from "./batchParameters";

export default function BatchSettings(p:{catalog:Catalog|null;profile:Profile;profiles:ProfileRecord[]|null;revision:number|null;busy:boolean;dirty:boolean;conflict:boolean;
 edit:(value:Profile)=>void;choose:(r:ProfileRecord)=>void;newProfile:()=>void;copyProfile:()=>void;save:()=>Promise<void>;preflight:()=>Promise<void>}) {
 const {profile,catalog}=p;
 const [draft,setDraft]=useState<{index:number;item:Instance;copy:boolean}|null>(null);
 const [page,setPage]=useState(0),[nodeId,setNodeId]=useState(""),[advanced,setAdvanced]=useState(false);
 const [replace,setReplace]=useState<ProfileRecord|"new"|null>(null);
 const known=p.profiles?.find(record=>record.profile.id===profile.id);
 const stale=known && known.revision!==p.revision ? known : null;
 const differences=stale?profileDifferences(catalog,profile,stale.profile):[];
 const item=draft?.item,deck=item?deckFor(catalog,item):null,cards=catalog?.cards||[];
 const nodes:Json[]=deck?.cards||[],node=nodes.find(n=>n.id===nodeId)||nodes[0];
 const versions=catalog?.decks.filter(({deck,status})=>deck.id===item?.deck_id&&(deck.version===item?.deck_version||status==="available"||!status))||[];
 const orphaned=item?Object.entries(item.overrides).flatMap(([id,fields])=>Object.keys(fields).filter(k=>!(k in (nodes.find(n=>n.id===id)?.values||{}))).map(k=>[id,k])):[];
 const issues=item?instanceIssues(catalog,item):[];
 const identityError=(value:Instance,index:number)=>!validId(value.id)?idHint:
   profile.instances.some((v,i)=>i!==index&&v.id===value.id)?"這個識別已在批次中，請換一個。":
   profile.account_mode==="independent"&&value.id==="shared"?"shared 保留給共用帳戶。":"";
 const idError=draft?identityError(draft.item,draft.copy?-1:draft.index):"";
 const invalid=profile.instances.map((v,i)=>identityError(v,i)||instanceIssues(catalog,v)[0]?.message);
 const simulated=!!catalog?.broker?.sources?.[profile.source];
 const unsupported=simulated&&profile.instances.find(v=>!catalog?.decks.find(r=>r.deck===deckFor(catalog,v))?.broker?.supported);
 const problem=stale?"設定已有其他修訂，請載入或另存副本":!profile.instances.length?"請先加入組合":!validId(profile.id)?"請在進階設定修正識別。"+idHint:
   !profile.name.trim()||[...profile.name.trim()].length>80?"請提供 1～80 字的設定名稱":
   !profile.source?"請選擇資料來源":!catalog?.sources.find(s=>s.id===profile.source)?.available?"資料來源無法使用，請重新選擇":
   unsupported?`${unsupported.id} 僅供原有紙上回放，請移除或改用相容組合。`:
   !["smart-tw","superpy-sim"].includes(profile.source)&&profile.instances.some(v=>needsSmartSource(catalog,deckFor(catalog,v)))?"含智慧單卡牌，請選擇「SuperPy 本機模擬・跨日智慧單」":
   invalid.some(Boolean)?"請調整第 "+(invalid.findIndex(Boolean)+1)+" 組的參數":"";
 function open(index:number,copy:boolean){
   const original=profile.instances[index];
   setNodeId("");
   setDraft({index,copy,item:copy?{...original,id:instanceId(profile)}:original});
 }
 function update(patch:Partial<Instance>){
   if(draft)setDraft({...draft,item:{...draft.item,...patch}});
 }
 function removeField(id:string,key:string){
   if(!item)return;
   const overrides=structuredClone(item.overrides);
   delete overrides[id][key];
   if(!Object.keys(overrides[id]).length) delete overrides[id];
   update({overrides});
 }
 function commit(remove:boolean){
   if(!draft)return;
   const {index,item,copy}=draft;
   const original=profile.instances[index];
   let instances=[...profile.instances],allocations=profile.allocations;
   if(copy){instances.push(item);setPage(Math.floor((instances.length-1)/4))}
   else {
     if(remove) instances.splice(index,1); else instances[index]=item;
     allocations=allocations?.flatMap(a=>a.instance!==original.id?[a]:remove?[]:[{...a,instance:item.id}]);
   }
   p.edit({...profile,instances,allocations});
   setDraft(null);
 }
 const last=Math.max(0,Math.ceil(profile.instances.length/4)-1),current=Math.min(last,page);
 function changeRecord(next:ProfileRecord|"new",force=false){if(!force&&p.dirty&&(profile.instances.length||profile.source||profile.name!=="我的紙上批次")){setReplace(next);return}
   if(next==="new")p.newProfile();else p.choose(next);setReplace(null);setPage(0)}
 return <><div className="settings-layout"><section className="sheet form-sheet"><div className="sheet-head"><h2>批次資料</h2><button className="subtle" disabled={p.busy} onClick={()=>setAdvanced(true)}>進階設定</button></div>
  <fieldset disabled={p.busy} className="batch-fields"><label>載入已保存設定<select value="" disabled={!p.profiles?.length} onChange={e=>{const record=p.profiles?.find(r=>r.profile.id===e.target.value);if(record)changeRecord(record)}}><option value="">{p.profiles?.length?"選擇設定…":"尚無已保存設定"}</option>{p.profiles?.map(r=><option key={r.profile.id} value={r.profile.id}>{r.profile.name} · 修訂 {r.revision}</option>)}</select></label>
  {stale?<div className="profile-conflict" role="alert">
    <strong>已保存版本為修訂 {stale.revision}。目前草稿仍保留。</strong>
    {differences.length>0?<details open><summary>查看 {differences.length} 處差異</summary>
      {differences.map(d=><div key={d.label}><strong>{d.label}</strong>
        <p>目前草稿　{d.local}</p><p>已保存　　{d.remote}</p></div>)}</details>:
        <p>請先核對已保存的設定，或另存副本。</p>}
    <button onClick={()=>changeRecord(stale)}>載入修訂 {stale.revision}</button>
    <button onClick={p.copyProfile}>保留為副本</button>
  </div>:p.conflict&&<p role="alert">草稿已保留。請重新讀取，或另存副本。</p>}
 <label>設定名稱<input value={profile.name} onChange={e=>p.edit({...profile,name:e.target.value})}/></label>
 <label>資料來源<select value={profile.source} onChange={e=>p.edit({...profile,source:e.target.value})}><option value="">請選擇來源</option>{catalog?.sources.map(s=><option key={s.id} value={s.id} disabled={!s.available}>{s.title||s.id}{!s.available?"（不可用）":""}</option>)}</select></label>
  {simulated&&<p className="field-note">使用合成行情與模擬回報，不連線券商。保存後將按各組的實際參數核對能力。</p>}
  {!!profile.allocations?.length&&<p className="field-note">有 {profile.allocations.length} 筆期初分配。改為獨立帳戶時會移除這些分配。</p>}
 <label>紙上帳戶<select value={profile.account_mode} onChange={e=>p.edit({...profile,account_mode:e.target.value,allocations:[]})}><option value="independent">各實例獨立帳戶</option><option value="shared">共用紙上帳戶</option></select></label>
 <label className="v3-check"><input type="checkbox" checked={profile.sharing} onChange={e=>p.edit({...profile,sharing:e.target.checked})}/>共用符合條件的唯讀計算</label>
  <div className="v3-row"><button disabled={p.busy} onClick={()=>changeRecord("new")}>新增設定</button><button disabled={p.busy||!profile.instances.length} onClick={p.copyProfile}>另存副本</button></div>
  </fieldset>
 </section><section className="sheet form-sheet"><div className="sheet-head"><h2>已選組合</h2><span className="small-count">{profile.instances.length}</span><a className="subtle" href="#v3"><Icon name="plus" size={15}/>加入組合</a></div>
 {profile.instances.length===0&&<div className="empty-state"><Icon name="layers" size={34}/><h3>這個批次還沒有組合</h3><a href="#v3">前往組合目錄</a></div>}
  {profile.instances.slice(current*4,current*4+4).map((v,i)=>{
    const fixed=deckFor(catalog,v), index=current*4+i;
    const available=catalog?.decks.some(({deck,status})=>deck===fixed&&(!status||status==="available"));
    return <div className="instance-row" key={index}><span className="node-number">{index+1}</span>
      <div className="instance-title"><strong>{fixed?.name||v.deck_id}</strong><small>{v.id} · v{v.deck_version}</small>
      {(fixed?.cards||[]).filter((n:Json)=>Object.keys(n.values).length).map((n:Json)=>
        <small key={n.id}>{cardTitle(cards,n)} · {parameters(cards,n,v.overrides)}</small>)}
      {invalid[index]&&<small className="field-error">{invalid[index]}</small>}</div>
      <div className="instance-actions"><button disabled={p.busy} onClick={()=>open(index,false)}>調整參數</button>
        {available&&profile.instances.length<12&&<button className="subtle" disabled={p.busy} onClick={()=>open(index,true)}>複製比較</button>}
      </div></div>
  })}
 {last>0&&<div className="pager"><button disabled={!current} onClick={()=>setPage(current-1)}>上一頁</button><span>{current+1} / {last+1}</span><button disabled={current===last} onClick={()=>setPage(current+1)}>下一頁</button></div>}
  </section></div><footer className="batch-tray"><span className="tray-icon"><Icon name="sliders"/></span><div>
    <strong>{p.revision===null?"尚未保存":`修訂 ${p.revision} · ${p.dirty?"有未保存變更":"已保存"}`}</strong>
    <span aria-live="polite">{problem||(p.dirty?"保存後可進行啟動預檢":"設定已保存，請核對實際條件與紙上帳戶")}</span></div>
    <button disabled={p.busy||!!problem||!p.dirty} onClick={()=>void p.save()}>保存設定</button>
    <button className="primary" disabled={p.busy||p.dirty||p.revision===null||!!problem} onClick={()=>void p.preflight()}>預檢已保存設定 <Icon name="arrow" size={15}/></button>
  </footer>
 {advanced&&<StudioDialog title="進階設定" close={()=>setAdvanced(false)}><label>設定識別<input value={profile.id} disabled={p.revision!==null} onChange={e=>p.edit({...profile,id:e.target.value})}/></label></StudioDialog>}
 {replace&&<StudioDialog title="取代目前草稿？" close={()=>setReplace(null)}><p>目前批次有未保存變更。取代後會開啟{replace==="new"?"空白批次":replace.profile.name}。</p><div className="v3-row"><button onClick={()=>setReplace(null)}>保留草稿</button><button className="primary" onClick={()=>changeRecord(replace,true)}>取代草稿</button></div></StudioDialog>}
  {draft&&<StudioDialog title={(deck?.name||draft.item.deck_id)+" · "+(draft.copy?"複製比較":"調整參數")} close={()=>setDraft(null)}>
    <div className="v3-form">
      <label>實例識別<input value={draft.item.id} aria-invalid={!!idError} onChange={e=>update({id:e.target.value})}/>{idError&&<small className="field-error">{idError}</small>}</label>
      {versions.length>1&&<label>固定版本<select value={draft.item.deck_version} onChange={e=>update({deck_version:Number(e.target.value)})}>
        {versions.map(({deck})=><option key={deck.version} value={deck.version}>v{deck.version} · {deck.name}</option>)}
      </select></label>}
    </div>
    {!draft.copy&&profile.allocations?.some(a=>a.instance===profile.instances[draft.index].id)&&<p className="field-note">這組有期初分配。更名會同步更新草稿中的歸屬，移除此實例會一併移除其分配。</p>}
    {draft.copy&&<p className="field-note">沿用原組參數，可改一項再比較。{profile.account_mode==="shared"?"這批共用資金與可用成交量，原組的部位分配不會複製。":"每組各用一份紙上資金與成交量。"}</p>}
    {!deck&&<p role="alert">無法讀取固定版本。請重新讀取目錄或移除此實例。</p>}
    {orphaned.map(([id,k])=><p key={id+" "+k}>新版缺少 {id}.{k} <button onClick={()=>removeField(id,k)}>移除這個覆寫</button></p>)}
    {node&&<>
      <label>選擇卡牌<select value={node.id} onChange={e=>setNodeId(e.target.value)}>{nodes.map(n=><option key={n.id} value={n.id}>
        {cardTitle(cards,n)} · {n.id}{issues.some(issue=>issue.node===n.id)?"（待修正）":""}
      </option>)}</select></label>
      {simulated&&cards.find(c=>c.id===node.card)?.superpy?.hint&&<p className="field-note">{cards.find(c=>c.id===node.card)?.superpy.hint}</p>}
      <div className="parameter-fields">{Object.entries(node.values||{}).map(([key,initial])=>{
        const field=fieldFor(cards,node,key),value=item?.overrides[node.id]?.[key]??initial;
        const error=issues.find(i=>i.node===node.id&&i.key===key)?.message;
        const change=(v:unknown)=>update({overrides:{...draft.item.overrides,[node.id]:{...draft.item.overrides[node.id],[key]:v}}});
        return <div key={node.id+" "+key}>
          <label>{field?.label||key}{!field?.options&&unit(key,field)?"（"+unit(key,field).trim()+"）":""}
            {field?.options?<select value={String(value)} onChange={e=>change(e.target.value)}>
              {Object.entries(field.options).map(([k,label])=><option key={k} value={k}>{String(label)}</option>)}
            </select>:typeof initial==="boolean"?<input type="checkbox" checked={Boolean(value)} onChange={e=>change(e.target.checked)}/>:
             <input type={field?.min!==undefined?"number":"text"} min={field?.min} max={field?.max} step={field?.step}
               value={String(value??"")} aria-invalid={!!error} aria-describedby={"hint-"+key}
               onChange={e=>change(e.target.value)}/>}
          </label>
          <small id={"hint-"+key} className={error?"field-error":"field-note"}>{error||`預設 ${field?.options?.[String(initial)]??String(initial)}${!field?.options&&field?.min!==undefined?` · ${field.min}～${field.max}，每次 ${field.step}`:""}`}</small>
          {item?.overrides[node.id]?.[key]!==undefined&&<button className="subtle" onClick={()=>removeField(node.id,key)}>還原預設</button>}
        </div>
      })}{!Object.keys(node.values||{}).length&&<p>此卡牌使用固定設定。</p>}</div>
      {issues.some(i=>i.node!==node.id)&&<p role="alert">其他卡牌還有待修正的參數，請在「選擇卡牌」中查看。</p>}
    </>}
    <div className="dialog-actions">
      {!draft.copy&&<button disabled={p.busy} className="danger-text" onClick={()=>commit(true)}>移除此實例</button>}
      <button onClick={()=>setDraft(null)}>取消</button>
      <button className="primary" disabled={p.busy||!!idError||issues.length>0} onClick={()=>commit(false)}>{draft.copy?"加入比較":"完成調整"}</button>
    </div>
  </StudioDialog>}
 </>;
}
