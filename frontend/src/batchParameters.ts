import type {Catalog, Instance, Json, Profile} from "./workbenchV3Api";

export function instanceId(profile:Profile) {
  let n=profile.instances.length+1;
  while (profile.instances.some(item=>item.id==="instance-"+n)) n++;
  return "instance-"+n;
}

export function comparisonExample(catalog:Catalog|null): Instance[] | undefined {
  const builtIn=catalog?.decks.find(({deck,status})=>deck.id==="conditions" && deck.version===1 &&
    (!status || status==="available") && deck.cards.some((n:Json)=>n.id==="entry" && n.card==="touch"));
  if (!builtIn || !catalog?.sources.some(s=>s.id==="synthetic" && s.available)) return;
  return ["102","110"].map((price,i)=>({
    id:"instance-"+(i+1), deck_id:"conditions", deck_version:1, overrides:{entry:{price,lots:"1"}}
  }));
}

export const validId=(value:string)=>/^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$/.test(value);
export const idHint="請用英文字母或數字開頭，可含半形句點、底線與連字號，最多 80 字。";
export const deckFor=(catalog:Catalog|null,item:Instance)=>catalog?.decks.find(({deck})=>
  deck.id===item.deck_id && deck.version===item.deck_version)?.deck;
export const needsSmartSource=(catalog:Catalog|null,deck?:Json)=>!!deck?.cards?.some((n:Json)=>
  catalog?.cards.some(c=>c.id===n.card && c.source==="smart-tw"));
export const fieldFor=(cards:Json[],node:Json,key:string)=>cards.find(c=>c.id===node.card)?.fields?.find((f:Json)=>f.key===key);
export const cardTitle=(cards:Json[],node:Json)=>cards.find(c=>c.id===node.card)?.title || node.card;
export const unit=(key:string,field?:Json)=>field?.unit ? " "+field.unit : ({price:" 元",min:" 元",max:" 元",lots:" 張",quantity:" 張",count:" 檔"} as Record<string,string>)[key]||"";

export function parameters(cards:Json[],node:Json,overrides?:Instance["overrides"]) {
  return Object.entries({...node.values,...overrides?.[node.id]}).map(([key,value])=>{
    const field=fieldFor(cards,node,key);
    return (field?.label||key)+" "+(field?.options?.[String(value)]??(String(value)+unit(key,field)));
  }).join("、");
}

export function parameterError(field:Json|undefined,value:unknown) {
  if (!field || field.min===undefined) return "";
  const {min,max,step}=field;
  const input=String(value??"").trim(), v=Number(input);
  if (!input || input.length>32 || !Number.isFinite(v) || v<min || v>max) return `請輸入 ${min}～${max}。`;
  // Use the field's decimal scale so that 102.1 is not rejected by binary division.
  const scale=Math.max(...[min,step].map(n=>(String(n).split(".")[1]||"").length));
  const factor=10**scale;
  const scaled=Math.round(v*factor);
  if (scaled/factor!==v || (scaled-Math.round(min*factor))%Math.round(step*factor)!==0) return `請從 ${min} 起，每次增減 ${step}。`;
  return "";
}

export function instanceIssues(catalog:Catalog|null,item:Instance) {
  const deck=deckFor(catalog,item);
  if (!deck || !catalog) return [{node:"",key:"",message:"找不到固定版本，請重新讀取目錄或移除此實例。"}];
  const issues:{node:string;key:string;message:string}[]=[];
  for (const [id,fields] of Object.entries(item.overrides)) {
    const node=deck.cards.find((n:Json)=>n.id===id);
    for (const [key,value] of Object.entries(fields)) {
      if (!node || !Object.prototype.hasOwnProperty.call(node.values,key)) {
        issues.push({node:id,key,message:"此版本沒有這個欄位。"});
        continue;
      }
      const message=parameterError(fieldFor(catalog.cards,node,key),value);
      if (message) issues.push({node:id,key,message});
    }
    if (node?.card==="shortPool" && Number(fields.min??node.values.min)>Number(fields.max??node.values.max)) {
      issues.push({node:id,key:"min",message:"最低股價須小於或等於最高股價。"});
    }
    const values={...node?.values,...fields};
    if (["ocoExit","threeExit","alternative"].includes(node?.card) && Number(values.take??values.price)<=Number(values.loss)) {
      issues.push({node:id,key:"loss",message:"下方門檻須低於上方門檻。"});
    }
    if (["timeSlices","lotSlices"].includes(node?.card) && Number(values.start)+(Number(values.parts)-1)*Number(values.interval)>59) {
      issues.push({node:id,key:"parts",message:"最後一段須在 09:59 前或當下。"});
    }
  }
  return issues;
}

export function profileDifferences(catalog:Catalog|null,local:Profile,remote:Profile){
  function describe(profile:Profile){
    const values=new Map<string,string>([
      ["名稱",profile.name],
      ["來源",catalog?.sources.find(s=>s.id===profile.source)?.title||profile.source],
      ["紙上帳戶",profile.account_mode==="shared"?"共用":"獨立"],
      ["共用唯讀計算",profile.sharing?"開啟":"關閉"]
    ]);
    for(const item of profile.instances) {
      const deck=deckFor(catalog,item);
      values.set(item.id+" · 版本",(deck?.name||item.deck_id)+" v"+item.deck_version);
      for(const node of deck?.cards||[]){
        const label=item.id+" · "+cardTitle(catalog?.cards||[],node)+" ("+node.id+")";
        const summary=parameters(catalog?.cards||[],node,item.overrides);
        if(summary) values.set(label,summary);
      }
    }
    for(const a of profile.allocations||[]) values.set(a.instance+" · "+a.symbol+" 分配",a.lots+" 張");
    return values;
  }
  const a=describe(local),b=describe(remote);
  return [...new Set([...a.keys(),...b.keys()])].filter(k=>a.get(k)!==b.get(k))
    .map(k=>({label:k,local:a.get(k)??"無",remote:b.get(k)??"無"}));
}
