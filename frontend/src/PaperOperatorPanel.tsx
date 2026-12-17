import { useRef, useState } from "react";
import fixture from "../../examples/offline/tw-paper-operator.json";
import "./paperOperator.css";

const titles = { stop: "停止策略", reduce: "減少委託量", cancel: "撤銷委託", flatten: "平倉", logout: "登出" };
type Action = keyof typeof titles;
type Scenario = keyof typeof fixture.profiles;
type State = {
  running: boolean; signed_in: boolean; order_status: string; open_shares: number;
  position_shares: number; cash_twd: number;
};
type View = { state: State; history: Action[]; blocked: Partial<Record<Action, string>> };
const scenarioNames: Record<Scenario, string> = { paper: "已確認委託", observe: "唯讀帳戶", unresolved: "委託結果未知" };
const reasons: Record<string, string> = {
  READ_ONLY: "目前權限為唯讀，只能檢視帳戶與委託。",
  UNKNOWN_ORDER: "原單的結果與委託號待核對，保留其在途股數。",
  STOP_FIRST: "請先停止策略，避免產生新的出場意圖。",
  OPEN_ORDER: "帳戶尚有在途委託，請先確認並處理原單。",
  NO_OPEN_ORDER: "目前沒有可操作的在途委託。",
  MINIMUM_LOT: "剩餘數量已達一張；若要移除原單，請使用撤銷委託。",
  LOGGED_OUT: "本情境已登出。", ALREADY_STOPPED: "策略已停止。", NO_POSITION: "目前持股為零。",
  CONFIRMATION_MISMATCH: "確認的動作與預覽不同，請重新預覽。",
  INVALID_HISTORY: "操作紀錄與起始情境不符，請重新載入本頁。",
  FIXTURE_UNAVAILABLE: "暫時無法讀取本機合成情境。",
};
const fmt = (n: number) => n.toLocaleString("zh-TW");
const actions = Object.keys(titles) as Action[];

function startingView(scenario: Scenario): View {
  const profile = fixture.profiles[scenario];
  return { history: [], blocked: profile.initial_blocks, state: {
    running: true, signed_in: true, order_status: profile.order_status,
    open_shares: fixture.open_shares, position_shares: fixture.position_shares, cash_twd: fixture.cash_twd,
  } };
}

function preview(action: Action, state: State, order: string) {
  switch (action) {
    case "stop": return `停止這張卡產生新的意圖。現有持股 ${fmt(state.position_shares)} 股、在途 ${fmt(state.open_shares)} 股仍留在紙上帳本。`;
    case "reduce": return `原單 ${order} 減少一張，在途量由 ${fmt(state.open_shares)} 股調整為 ${fmt(state.open_shares - fixture.lot_size)} 股。`;
    case "cancel": return `撤銷原單 ${order} 剩餘的 ${fmt(state.open_shares)} 股，釋出該筆保留量。持股維持 ${fmt(state.position_shares)} 股。`;
    case "flatten": return `以範例固定價 ${fmt(fixture.fill_price_twd)} 元模擬賣出 ${fmt(state.position_shares)} 股。成交後持股為 0 股，紙上現金為 ${fmt(state.cash_twd + state.position_shares * fixture.fill_price_twd)} 元。`;
    case "logout": return `結束這個模擬帳戶會話。帳本保留持股 ${fmt(state.position_shares)} 股及現金 ${fmt(state.cash_twd)} 元。`;
  }
}

export default function PaperOperatorPanel() {
  const [scenario, setScenario] = useState<Scenario>("paper");
  const [runs, setRuns] = useState<Partial<Record<Scenario, View>>>({});
  const [selected, setSelected] = useState<Action | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const sending = useRef(false);
  const launchButton = useRef<HTMLButtonElement | null>(null);
  const profile = fixture.profiles[scenario];
  const view = runs[scenario] || startingView(scenario);
  const { state } = view;
  const reason = selected ? view.blocked[selected] : null;
  const order = profile.order_id || "委託號未知";
  const orderState = { working: "在途", canceled: "已撤銷", unknown: "結果未知，待核對" }[state.order_status];

  function dismiss() {
    setSelected(null);
    setFailure("");
    launchButton.current?.focus();
  }

  async function confirm() {
    if (!selected || reason || sending.current) return;
    const action = selected;
    sending.current = true;
    setBusy(true);
    setFailure("");
    try {
      const response = await fetch("/api/offline/paper-operator/apply", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({ fixture_id: fixture.id, scenario, history: view.history,
          action, confirmed_action: action }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(reasons[result.detail] || `紙上操作未完成（HTTP ${response.status}）。`);
      if (result.fixture_id !== fixture.id || result.scenario !== scenario ||
          result.mode !== "offline_paper" || result.origin !== "synthetic" || result.broker_mutations !== 0 ||
          JSON.stringify(result.history) !== JSON.stringify([...view.history, action]) ||
          !result.state || !result.blocked) throw new Error("回覆與本次紙上操作不符，請重新檢視。");
      setRuns(previous => ({ ...previous, [scenario]: result }));
      setSelected(null);
    } catch (error) {
      setFailure(error instanceof Error ? error.message : "無法取得本機帳本回覆。");
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }

  return <main className="mc-main po-main">
    <header className="mc-title"><div><p>台股整股／合成帳戶</p><h1>紙上操作</h1></div></header>
    <div className="po-grid">
      <section className="mc-panel" aria-labelledby="po-account">
        <h2 id="po-account">帳戶與授權</h2>
        <label htmlFor="po-scenario">演練情境</label>
        <select id="po-scenario" value={scenario} disabled={busy} onChange={e => {
          setScenario(e.target.value as Scenario); setSelected(null); setFailure("");
        }}>{(Object.keys(scenarioNames) as Scenario[]).map(key =>
          <option key={key} value={key}>{scenarioNames[key]}</option>)}</select>
        <dl className="po-state">
          <dt>帳戶／標的</dt><dd>{fixture.account}／{fixture.symbol}</dd>
          <dt>操作權限</dt><dd>{profile.authority === "observe" ? "唯讀" : "紙上操作"}</dd>
          <dt>模擬會話</dt><dd>{state.signed_in ? "登入中" : "已登出"}</dd>
          <dt>策略</dt><dd>{state.running ? "執行中" : "已停止"}</dd>
          <dt>原單</dt><dd>{order} · {orderState}</dd>
          <dt>在途保留</dt><dd>{fmt(state.open_shares)} 股</dd>
          <dt>持股</dt><dd>{fmt(state.position_shares)} 股</dd>
          <dt>紙上現金</dt><dd>{fmt(state.cash_twd)} 元</dd>
        </dl>
      </section>
      <section className="mc-panel" aria-labelledby="po-actions">
        <h2 id="po-actions">操作預覽</h2>
        <p className="mc-note">選擇動作以檢視影響。確認後只重算此頁的合成帳本。</p>
        <div className="po-actions">{actions.map(action =>
          <button key={action} type="button" disabled={busy} aria-pressed={action === selected}
            onClick={event => { launchButton.current = event.currentTarget; setSelected(action); setFailure(""); }}>
            {titles[action]}</button>)}</div>
        {selected && <section className="po-preview" aria-live="polite" aria-label="影響與確認">
          <h3>{titles[selected]} · {fixture.account}</h3>
          <p>{reason ? reasons[reason] || reason : preview(selected, state, order)}</p>
          <div className="po-actions">
            <button type="button" disabled={busy} onClick={dismiss}>返回</button>
            <button className="po-confirm" type="button" disabled={busy || Boolean(reason)} onClick={confirm}>
              {busy ? "計算中…" : `確認${titles[selected]}`}</button>
          </div>
        </section>}
        {failure && <p role="alert" className="mc-error">{failure}</p>}
        <div className="po-log" role="status"><h3>已確認的紙上操作</h3>
          {view.history.length ? <ol>{view.history.map((action, i) => <li key={i}>{titles[action]}</li>)}</ol>
            : <p>尚無已確認操作。</p>}</div>
      </section>
    </div>
  </main>;
}
