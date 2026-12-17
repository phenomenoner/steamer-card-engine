import {useEffect, useRef, useState, type FormEvent} from "react";
import {api, type Json} from "./workbenchV3Api";

const cases = {A:"A　新單、改價與撤餘",B:"B　成交後停利或停損",C:"C　向上穿越後進場"};
const branch:Record<string,string> = {
  cancel:"未成交撤餘",profit:"停利出場",stop:"停損出場",timeout:"到期出場",book:"到期核對買一",quiet:"條件未成立",
};
const number = (n:number) => n.toLocaleString("zh-TW");
const initial = {station:"test",scenario:"A",symbol:"",limit:"",trigger:"",profit:"2",loss:"2",
  hold:"30",budget:"",cash:"",turnover:"",attempts:"1"};
type Form = typeof initial;
type Field = keyof Form;
type Props = {info:Json;active:boolean;disabled:boolean;onStart:(v:Json)=>void;onRefresh:()=>void};

export function TradeAcceptance({info,active,disabled,onStart,onRefresh}:Props) {
  const [open,setOpen] = useState(false);
  const [values,setValues] = useState<Form>(initial);
  const [preview,setPreview] = useState<Json>();
  const [waiting,setWaiting] = useState(false);
  const [message,setMessage] = useState("");
  const [expired,setExpired] = useState(false);
  const inFlight = useRef(false);
  const preset:Json|undefined = info.preset ?? info.upcoming;
  const slot:Json|undefined = info.window;
  const eligible=!!info.preset&&slot?.day===info.today&&slot?.phase==="open"&&slot?.admitted===true&&!slot.used;
  const quickDate=slot?.day??info.today;
  const prod = values.station==="production";
  const busy = disabled||waiting||active;
  const pending = info.pending;
  useEffect(()=>{
    if(!preview?.token)return;
    const timer = setTimeout(()=>setExpired(true),preview.expires*1000);
    return ()=>clearTimeout(timer);
  },[preview]);
  useEffect(()=>{if(active){setPreview(undefined);setOpen(false)}},[active]);
  useEffect(()=>{
    setPreview(undefined);setMessage("");
  },[info.today,preset?.preset,slot?.phase]);
  useEffect(()=>{
    if(active||waiting||disabled||!slot?.refreshIn)return;
    // A time boundary may refresh the local panel, never start a session.
    const delay=slot.refreshIn*1000;
    const boundary=Date.now()+delay;
    let refreshed=false;
    const refresh=()=>{
      if(refreshed)return;
      refreshed=true;
      onRefresh();
    };
    const wake=()=>{if(!document.hidden&&Date.now()>=boundary)refresh()};
    const timer=setTimeout(refresh,delay);
    window.addEventListener("focus",wake);
    document.addEventListener("visibilitychange",wake);
    return ()=>{
      clearTimeout(timer);
      window.removeEventListener("focus",wake);
      document.removeEventListener("visibilitychange",wake);
    };
  },[info,active,waiting,disabled]);

  function change(key:Field,value:string) {
    setPreview(undefined);setMessage("");
    if(key==="station"){
      setValues({...initial,station:value,scenario:value==="production"?"B":"A"});
    }else setValues(old=>({...old,[key]:value}));
  }
  async function request(op:"preview"|"start"|"recover",payload:Json,quick=false){
    if(busy||inFlight.current||quick&&!eligible)return;
    inFlight.current=true;
    setWaiting(true);setMessage("");setPreview(undefined);setExpired(false);
    try {
      let response=await api.tradeAcceptance(op,payload);
      if(op==="preview"){
        if(!quick){setPreview(response);return}
        if(!response.plan?.preset || response.plan.preset!==payload.preset
          || response.plan.station!=="production" || response.plan.case!=="B"
          || response.plan.symbol!==payload.symbol || response.day!==info.today
          || Object.keys(response.plan).length!==Object.keys(payload).length
          || Object.keys(payload).some(key=>response.plan[key]!==payload[key])) {
          throw new Error("今日設定已變動，請更新狀態後再試。");
        }
        if(response.blocked.length||!response.token||!response.rehearsal.length){
          setMessage(response.blocked.join(" ")||"尚無法開啟預檢，請更新狀態。");return;
        }
        response=await api.tradeAcceptance("start",{token:response.token});
      }
      setOpen(false);setValues(initial);onStart(response)
    }catch(e){
      setMessage((e as Error).message);
      if(op!=="preview"||quick)onRefresh();
    }finally{inFlight.current=false;setWaiting(false)}
  }
  function submit(event:FormEvent) {
    event.preventDefault();
    const v=values;
    void request("preview",{
      station:v.station,case:v.scenario,symbol:v.symbol,limit:v.limit,
      trigger:v.scenario==="C"?v.trigger:null,profit:+v.profit,loss:+v.loss,hold:+v.hold,
      cash:+v.cash,budget:+v.budget,turnover:+v.turnover,attempts:+v.attempts,
    });
  }
  const field=(name:Field,label:string,placeholder:string,lo?:number,hi?:number)=><label>
    {label}<input name={name} value={values[name]} required autoComplete="off"
      inputMode={name==="limit"||name==="trigger"?"decimal":"numeric"}
      type={lo===undefined?"text":"number"} min={lo} max={hi} step={lo!==undefined?1:undefined}
      maxLength={name==="symbol"?4:9} placeholder={placeholder}
      onChange={e=>change(name,e.target.value)}/>
  </label>;
  const choices=(name:Field,label:string,opts:Record<string,string>)=><label>
    {label}<select value={values[name]} onChange={e=>change(name,e.target.value)}>
      {Object.entries(opts).map(([v,title])=><option key={v} value={v}>{title}</option>)}
    </select>
  </label>;

  return <div className="ac-trade">
    {info.blocked&&<div role="alert" className="ac-state ac-fail">{info.blocked}</div>}
    {pending&&!active&&<div role="alert" className="ac-state ac-fail">
      <div><strong>需要人工接手 · {pending.station} · {pending.symbol}</strong>
        <p>{pending.day} 有未結意圖。先在券商端確認委託、成交及庫存，確認前不會開新批次。</p></div>
      <button disabled={busy} onClick={()=>void request("recover",{})}>登入並唯讀查核原批次</button>
    </div>}
    {!active&&!pending&&preset&&!info.blocked&&!open&&<section className="ac-quick" aria-label="單輪成交驗收">
      <div className="ac-quick-status"><b>{quickDate}　09:01 至 13:18 前</b>
        <span data-ready={!!slot?.admitted}>{slot?.admitted?(slot.supervised?"本人在場 · 限本日一輪":"限本日一輪"):"此版本未開放預檢"}</span>
      </div>
      <div className="ac-trade-head">
        <div><strong>{preset.symbol} 彩晶</strong>　<span>正式站 · 現股當沖 · 1 張</span></div>
        <button type="button" className="primary" disabled={busy||!eligible}
          onClick={()=>void request("preview",preset,true)}>{waiting?"處理中…":slot?.used?"今日已進場":slot?.phase==="ended"?"進場時段已結束":slot?.phase==="before"?"尚未到進場時段":!eligible?"正式站暫未開放":"一鍵預檢 "+preset.symbol}</button>
      </div>
      <div className="ac-metrics">
        <div><small>依賣一鎖定買進限價</small><b>最高 {preset.limit} 元</b></div>
        <div><small>停利 ／ 停損</small><b>＋{preset.profit} 格 ／ −{preset.loss} 格</b></div>
        <div><small>成交後到期</small><b>{preset.hold} 秒</b></div>
        <div><small>當日費損預算</small><b>{number(preset.budget)} 元</b></div>
      </div>
      <p>當日僅 1 輪 · 買進資金上限 {number(preset.cash)} 元 · 買賣合計上限 {number(preset.turnover)} 元。
        以買價上限試算，費損預留 {number(info.presetEstimate.reserve)} 元。未成交不追價。</p>
      {preset.expiry==="book"&&<p>到期 3 秒後仍無新成交，可用到期後的有效買一核對出場限價。到期後最多等 10 秒。失去連線、報價過期或無法確認持股時，請立即接手。</p>}
      <p>先登入並從清單選帳，程式會查核當日商品與當沖資格。{preset.expiry==="book"?"核對明細後，按住本機確認鍵 1 秒再放開才會啟動實單。":"本人另行核准後才會啟動實單。"}</p>
      <p>{slot?.reviewed?"本版已通過離線覆驗。":"本版尚無獨立覆驗通過紀錄。"}
        出場限價可能未成交而留倉，損失可能超過預算。請全程在場。</p>
    </section>}
    {!active&&!pending&&<div className="ac-trade-head">
      <div><strong>其他交易驗收</strong><p>可自訂試算或使用測試站。正式站限定本機開放的當日設定。</p></div>
      <button aria-expanded={open} disabled={busy} onClick={()=>setOpen(!open)}>{open?"收合設定":"設定交易驗收"}</button>
    </div>}
    {message&&<p role="alert" className="ac-error">{message}</p>}
    {open&&!active&&!pending&&<form onSubmit={submit} aria-label="交易驗收設定">
      <fieldset disabled={busy}>
        <legend>1　選擇這一輪的操作</legend>
        <div className="ac-fields">
          {choices("station","驗收站別",{test:"凱基測試站",production:"正式站實單"})}
          {choices("scenario","驗收案例",prod?{B:cases.B,C:cases.C}:cases)}
          {field("symbol","上市股票代號","四位數代號")}
          {field("limit","買進限價（元）","9 至 12")}
          {values.scenario==="C"&&field("trigger","向上穿越價（元）","不得高於限價")}
          {choices("profit","停利格數",{"2":"2 格","3":"3 格"})}
          {choices("loss","停損格數",{"2":"2 格","3":"3 格"})}
          {field("hold","成交後到期秒數","10 至 90",10,90)}
        </div>
        <p>{values.scenario==="A"?"測試站買單未成才降一格改價並撤餘，意外成交也會套用出場規則。":
          values.scenario==="C"?"只有授權後觀察到成交價向上穿越才進場。":"買一張成交後，依實際成交價在本機監看停利、停損與到期。"}
          每次確認只跑一輪。現股整張 1,000 股，限價 ROD。買、賣各等 10 秒後嘗試撤餘。</p>
      </fieldset>
      <fieldset disabled={busy}>
        <legend>2　設定額度</legend>
        <div className="ac-fields">
          {field("cash","單筆可用資金（元）","含買進手續費",1,1000000)}
          {field("budget","今日費損上限（元）","費稅及價差損失",1,100000)}
          {field("turnover","今日成交額上限（元）","買進與賣出合計",1,1000000)}
          {choices("attempts","今日進場次數上限",{"1":"1 次","2":"2 次","3":"3 次"})}
        </div>
        <p>台北 {info.today}，同一站別跨帳戶累計。未成也算一次，獲利不補回額度。試算不會登入或下單。</p>
      </fieldset>
      {prod&&<p className="ac-error">正式站會產生真實委託。限價可能無法成交，可能留下整張持股，損失可能超過預算。</p>}
      <button type="submit" disabled={busy}>{waiting?"處理中…":"離線演練與試算"}</button>
      {preview&&<section className="ac-review" aria-label="本輪驗收預覽" aria-live="polite">
        <h3>{preview.station} · {preview.plan.symbol} · 買進限價 {preview.plan.limit} 元</h3>
        <div className="ac-metrics">{[
          ["單張含買進費用",preview.estimates.principal],["預估費損預留",preview.estimates.reserve],
          ["預估買賣成交額",preview.estimates.notional],["今日已用費損",preview.totals.cost],
        ].map(([label,v])=><div key={label}><small>{label}</small><b>{number(v)} 元</b></div>)}</div>
        <p>以限價成交試算，停利 {preview.estimates.target}、停損 {preview.estimates.stop}。
          停損或到期以 {preview.estimates.floor} 元限價出場。
          {preview.estimates.change&&<>買單未成可降至 {preview.estimates.change} 元一次。</>}
          登入後會依當日漲跌停重算。今日進場 {preview.totals.attempts} 次，已成交 {number(preview.totals.turnover)} 元。</p>
        <p>估算採雙邊手續費各 0.1425%（每筆至少 20 元）、賣出稅 0.3% 及停損下一格。這是額度試算，實際以券商帳單為準。</p>
        {preview.rehearsal.length>0&&<div className="ac-trials">
          <strong>本機演練通過</strong>
          {preview.rehearsal.map((x:Json)=><span key={x.branch}>{branch[x.branch]}</span>)}
        </div>}
        <p>{!prod&&<>本版已核銷的測試站案例　{preview.qualified.join("、")||"尚無"}。</>}本機演練不能替代券商回報。</p>
        {preview.blocked.length>0?<div className="ac-state ac-missing"><b>暫不開放連線</b>
          <ul>{preview.blocked.map((s:string)=><li key={s}>{s}</li>)}</ul>
        </div>:expired?<p role="alert">預覽已過期，請重新演練。</p>:<>
          <p>下一步在本機視窗登入、選帳與查核。只有核准本輪操作後才會送單。請全程留在電腦前。</p>
          <button className={prod?"ac-stop":"primary"} type="button" disabled={busy||!preview.token}
             onClick={()=>void request("start",{token:preview.token})}>{prod?"開啟正式站預檢":"開啟測試站預檢"}</button>
        </>}
      </section>}
    </form>}
  </div>
}

export function TradeResult({state,status}:{state:Json;status:string}){
  return <section className="ac-review" aria-label="交易驗收進度">
    <h3>{state.symbol} · 案例 {state.case}　{state.safe?"已核對收尾":status==="running"?"核對中":"尚未確認安全收尾"}</h3>
    <p>已確認買進 {state.bought} 股，賣出 {state.sold} 股，差額 {state.remaining} 股，已知在途 {state.active} 股。
      {state.winner&&<>觸發 {state.timedBook?branch.book:branch[state.winner]}。</>}</p>
    <p>當日已用或保留費損 {state.totals.cost}／{state.budget} 元，當日進場 {state.totals.attempts} 次。</p>
    {!state.safe&&<p role="alert" className="ac-error">按停止或關閉視窗會禁止新單與改價，只嘗試撤回已確認的本輪餘單。
      請在券商端確認委託及持股，必要時立即接手。</p>}
  </section>
}
