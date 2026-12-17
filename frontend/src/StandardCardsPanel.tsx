import { useId, useState } from "react";
import type { FormEvent } from "react";
import fixture from "../../examples/offline/tw-standard-cards.json";
import "./standardCards.css";

const names: Record<string, string> = {
  "TW-C01": "單一觸價", "TW-C02": "單一觸量", "TW-C03": "當日價差百分比",
  "TW-C06": "移動出場（固定點差）", "TW-C07": "移動出場（百分比）", "TW-C23": "達標只通知",
};
const scenarios: Record<string, string> = {
  "price-hit": "價格達標", "price-stale": "行情過期", "volume-hit": "累計量達標",
  "volume-new-day": "跨日重新累計", "percent-hit": "漲跌幅達標", "percent-adjustment": "參考價待調整",
  "trail-fixed-hit": "從高點回落達標", "trail-gap": "行情中斷待核對", "trail-percent-hit": "回落百分比達標",
  "trail-percent-miss": "回落百分比未達標", "notice-cooldown": "連續達標與通知冷卻", "notice-miss": "通知條件未達標",
};
const stateLabels: Record<string, string> = {
  signal: "模擬交易訊號", notification: "通知事件", needs_reconciliation: "待核對行情",
  data_unavailable: "行情不可用", reference_unavailable: "參考價不可用", invalid_cumulative_volume: "累計量無效",
};
const thresholdLabels: Record<string, string> = {
  "TW-C01": "觸發價格", "TW-C02": "累計成交量門檻", "TW-C03": "漲跌幅門檻（%）",
  "TW-C06": "從高點回落的價差", "TW-C07": "從高點回落的百分比（%）", "TW-C23": "通知價格門檻",
};
type Scenario = typeof fixture.scenarios[number];
type Result = {
  card: string; scenario_id: string; origin: string; integration: string; order_actions: number;
  trace: { time: number; state: string }[];
};
const cards = Array.from(new Set(fixture.scenarios.map(row => row.card)));

async function evaluateScenario(scenario: Scenario, config: Record<string, string | number>): Promise<Result> {
  const response = await fetch("/api/offline/standard-cards/evaluate", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scenario_id: scenario.id, config }),
  });
  if (!response.headers.get("content-type")?.includes("application/json")) {
    throw new Error("請確認本機工作台服務已啟動。");
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data?.detail || `HTTP ${response.status}`);
  if (data?.card !== scenario.card || data.scenario_id !== scenario.id || data.origin !== "synthetic" ||
      data.integration !== "standalone_offline_signal_only" || data.order_actions !== 0 ||
      !Array.isArray(data.trace) || !data.trace.every((row: Result["trace"][number]) =>
        row && Number.isSafeInteger(row.time) && typeof row.state === "string")) {
    throw new Error("回覆與所選離線情境不符，請確認引擎版本。");
  }
  return data;
}

function ScenarioForm({ scenario }: { scenario: Scenario }) {
  const { card, config } = scenario;
  const trailing = card === "TW-C06" || card === "TW-C07";
  const notice = card === "TW-C23";
  const [threshold, setThreshold] = useState(config.threshold);
  const [activation, setActivation] = useState(config.activation ?? "");
  const [direction, setDirection] = useState(config.direction ?? "gte");
  const [cooldown, setCooldown] = useState(String(config.cooldown ?? 0));
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  function clearResult() { setResult(null); setError(""); }
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    clearResult();
    setBusy(true);
    try {
      const changes: Record<string, string | number> = trailing ? { threshold, activation } : { threshold, direction };
      if (notice) changes.cooldown = Number(cooldown);
      setResult(await evaluateScenario(scenario, changes));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
    }
  }

  return <>
    <form onSubmit={submit} onChange={clearResult}>
      <fieldset className="sc-parameters" disabled={busy}>
        <legend>條件參數</legend>
        <label>{thresholdLabels[card] || "門檻"}<input name="threshold" required type="text" inputMode="decimal"
          value={threshold} maxLength={26} onChange={event => setThreshold(event.target.value)} /></label>
        {trailing
          ? <label>啟動價格<input name="activation" required type="text" inputMode="decimal" value={activation}
              maxLength={26} onChange={event => setActivation(event.target.value)} /></label>
          : <label>比較方向<select value={direction} onChange={event => setDirection(event.target.value)}>
              <option value="gte">大於或等於門檻</option><option value="lte">小於或等於門檻</option>
            </select></label>}
        {notice && <label>冷卻時間（秒）<input required name="cooldown" type="number" min="0" step="1" max={Number.MAX_SAFE_INTEGER}
          value={cooldown} onChange={event => setCooldown(event.target.value)} /></label>}
      </fieldset>
      <details className="sc-events"><summary>合成行情（{scenario.events.length} 筆）</summary>
        <ol>{scenario.events.map((row, i) => <li key={i}><strong>{row.day} · 第 {row.time} 秒</strong>
          {"price" in row && <span>價格 {row.price}</span>}
          {"cumulative_volume" in row && <span>累計量 {row.cumulative_volume}</span>}
          {"reference_price" in row && <span>參考價 {row.reference_price}{row.reference_status !== "valid" && "（待調整）"}</span>}
          {row.observed_at !== row.time && <span>行情時間 第 {row.observed_at} 秒</span>}
          {"gap" in row && row.gap && <span>行情中斷</span>}
        </li>)}</ol>
      </details>
      <button type="submit" disabled={busy}>{busy ? "評估中…" : "評估合成情境"}</button>
    </form>
    <div className="sc-result">
      <h2>評估結果</h2>
      <p role="status">{busy ? "正在評估…" : error ? "評估失敗" : result ? "評估完成" : "等待評估"}</p>
      {error && <p role="alert">{error}</p>}
      {result && <>
        <p>委託動作 <strong>{result.order_actions}</strong> 筆</p>
        {result.trace.length ? <ol aria-label="情境事件">{result.trace.map((row, i) =>
          <li key={i}><span>第 {row.time} 秒</span><strong>{stateLabels[row.state] || row.state}</strong></li>)}</ol>
          : <p>這組行情未產生事件。</p>}
      </>}
    </div>
  </>;
}

export default function StandardCardsPanel() {
  const heading = useId();
  const [scenario, setScenario] = useState(fixture.scenarios[0]);
  const choices = fixture.scenarios.filter(row => row.card === scenario.card);
  return <main className="sc-library" aria-labelledby={heading}>
    <header><h1 id={heading}>標準卡範本</h1>
      <p>使用合成行情測試卡片條件。所有結果只顯示在本機工作台。</p></header>
    <div className="sc-picker">
      <label>卡片範本<select value={scenario.card} onChange={event => {
        const first = fixture.scenarios.find(row => row.card === event.target.value);
        if (first) setScenario(first);
      }}>{cards.map(card => <option key={card} value={card}>{card} · {names[card] || card}</option>)}</select></label>
      <label>測試情境<select value={scenario.id} onChange={event => {
        const next = choices.find(row => row.id === event.target.value);
        if (next) setScenario(next);
      }}>{choices.map(row => <option key={row.id} value={row.id}>{scenarios[row.id] || row.id}</option>)}</select></label>
    </div>
    <p className="sc-mode">{scenario.card === "TW-C23" ? "輸出類型 · 僅通知事件" : "輸出類型 · 模擬交易訊號"}</p>
    <ScenarioForm key={scenario.id} scenario={scenario} />
  </main>;
}
