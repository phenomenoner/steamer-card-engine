import { memo, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import fixture from "../../examples/offline/tw-oco-exit.json";
import target from "../../examples/offline/tw-fixture-v1.json";
import { runReplay } from "./replayTransport";
import type { ReplayResult, ReplayTransport, TraceEvent } from "./replayTransport";
import { indexQuotes, matchName, QUOTE_PAGE_SIZE, restoreCursor, saveCursor, snapshotKey, TRACE_PAGE_SIZE } from "./replayMonitor";
import type { MarketQuote } from "./replayMonitor";
import { downloadDraft, draftRules, readDraftFile, validDraft } from "./replayDraftFile";
import type { Draft } from "./replayDraftFile";

declare const __OCO_DEFAULTS__: { takeProfit: string; stopLoss: string; exitPrice: string; lots: number };

const DRAFT_KEY = "steamer.workbench.tw-c04.draft.v1";

function initialDraft(): Draft {
  try {
    const saved = JSON.parse(sessionStorage.getItem(DRAFT_KEY) || "null");
    if (saved && [saved.profit, saved.loss, saved.lots].every(value => typeof value === "string")) {
      return { profit: saved.profit, loss: saved.loss, lots: saved.lots };
    }
  } catch {
    // The editable card also works when browser storage is unavailable.
  }
  return { profit: __OCO_DEFAULTS__.takeProfit, loss: __OCO_DEFAULTS__.stopLoss,
    lots: String(__OCO_DEFAULTS__.lots) };
}

const number = new Intl.NumberFormat("zh-TW");
const eventNames: Record<string, string> = {
  ignored_quote: "行情排除", duplicate_event: "重複行情", intent: "觸發出場意圖",
  risk_denied: "風控阻擋", paper_order: "模擬委託", paper_fill: "模擬成交",
  paper_report: "模擬回報", unmatched_report: "無對應委託",
  ready_quote: "行情就緒",
};
const reasonNames: Record<string, string> = {
  ineligible_session_or_match: "非合格盤別或成交類型", stale_quote: "行情過期",
  insufficient_available_shares: "可賣股數不足", insufficient_available_cash: "可用資金不足",
  partially_filled: "部分成交", filled: "全部成交", stop_loss: "停損", take_profit: "停利",
  unknown: "結果未知，待核對", canceled: "已取消", rejected: "已拒絕",
  wrong_market_stream: "市場或盤別不符", unidentified_session_quote: "缺少市場或盤別",
  off_tick_quote: "行情價格不符合升降單位", invalid_trade_volume: "成交量不符交易單位",
};
const translated = (value: string) => reasonNames[value] || value;
const timeOf = (stamp?: string) => stamp?.slice(11, 19) || "—";
const showPrice = (value: string) => Number(value).toLocaleString("zh-TW", {
  minimumFractionDigits: 2, maximumFractionDigits: 6,
});

function describe(event: TraceEvent) {
  if (event.reason) return translated(event.reason);
  if (event.kind === "intent") return `${translated(event.rule_id || "")} · 限價 ${event.limit_price} 元`;
  if (event.kind === "paper_fill") return `${translated(event.state || "")} · ${number.format(event.quantity_shares || 0)} 股`;
  if (event.kind === "paper_order") return `賣出 ${number.format(event.quantity_shares || 0)} 股`;
  if (event.kind === "duplicate_event") return "相同事件 ID，忽略重送";
  return event.status ? translated(event.status) : event.event_id;
}

function Pager({ name, label, before, after, onBefore, onAfter, canBefore, canAfter }: {
  name: string; label: string; before: string; after: string; onBefore: () => void;
  onAfter: () => void; canBefore: boolean; canAfter: boolean;
}) {
  return <nav className="mc-pager" aria-label={name}>
    <button type="button" disabled={!canBefore} onClick={onBefore}>{before}</button>
    <span role="status">{label}</span>
    <button type="button" disabled={!canAfter} onClick={onAfter}>{after}</button>
  </nav>;
}

const Trace = memo(function Trace({ result, quotes }: { result: ReplayResult; quotes: Map<string, MarketQuote> }) {
  const identity = snapshotKey(result);
  const total = result.trace.length;
  const [end, setEnd] = useState(() => restoreCursor(identity, total));
  const [selected, setSelected] = useState<number | null>(null);
  const start = Math.max(0, end - TRACE_PAGE_SIZE);
  function move(to: number) {
    setEnd(to);
    setSelected(null);
    saveCursor(identity, to);
  }
  return <section className="mc-panel mc-trace" aria-labelledby="trace-title">
    <header className="mc-panel-head"><h2 id="trace-title">事件明細</h2><span>紙上回放 · 由新到舊</span></header>
    {total > 0 && <Pager name="回放事件分頁" label={`第 ${end}–${start + 1} 筆／共 ${total} 筆`}
      before="較早事件" after="較新事件" canBefore={start > 0} canAfter={end < total}
      onBefore={() => move(start)} onAfter={() => move(Math.min(total, end + TRACE_PAGE_SIZE))} />}
    <ol className="mc-trace-list" reversed start={end}>
      {result.trace.slice(start, end).reverse().map((event, offset) => {
        const index = end - offset - 1;
        const expanded = selected === index;
        const quote = quotes.get(event.event_id);
        return <li key={index}>
          <button type="button" aria-expanded={expanded} aria-controls={`trace-${index}`} onClick={() => setSelected(expanded ? null : index)}>
            <time>{timeOf(event.at || quote?.at)}</time>
            <strong>{eventNames[event.kind] || event.kind}</strong>
            <span>{describe(event)}</span><b aria-hidden="true">{expanded ? "−" : "+"}</b>
          </button>
          <div id={`trace-${index}`} hidden={!expanded} className="mc-detail">
            {expanded && <><dl><dt>事件序號</dt><dd>{index + 1}</dd><dt>來源事件</dt><dd>{event.event_id}</dd>
              {quote && <><dt>輸入價量</dt><dd>{showPrice(quote.price)} 元 · {number.format(quote.quantity_shares)} 股</dd>
                <dt>成交類型</dt><dd>{matchName(quote.match_kind)}</dd>
                <dt>行情時間</dt><dd>{quote.at}</dd><dt>可用時間</dt><dd>{quote.available_at || "來源未提供"}</dd>
                <dt>來源市場／盤別</dt><dd>{quote.venue || "未知"}／{quote.session || "未知"}</dd></>}
              {event.order_id && <><dt>模擬委託 ID</dt><dd>{event.order_id}</dd></>}
              {event.remaining_shares !== undefined && <><dt>剩餘委託</dt><dd>{number.format(event.remaining_shares)} 股</dd></>}
            </dl>
            <details><summary>原始事件 JSON</summary><pre>{JSON.stringify(event, null, 2)}</pre></details></>}
          </div>
        </li>;
      })}
    </ol>
    {!result.trace.length && <p className="mc-note">本次回放沒有產生策略事件。</p>}
  </section>;
});

const MarketTape = memo(function MarketTape({ rows, result }: {
  rows: ReturnType<typeof indexQuotes>["rows"]; result: ReplayResult | null;
}) {
  const [start, setStart] = useState(0);
  const end = Math.min(rows.length, start + QUOTE_PAGE_SIZE);
  return <section className="mc-panel" aria-labelledby="quotes-title">
    <header className="mc-panel-head"><div><p className="mc-overline">{result?.parameters.symbol || fixture.events[0].symbol} · {fixture.trade_date}</p><h2 id="quotes-title">回放行情</h2></div><span>合成資料</span></header>
    <ol className="mc-tape" start={start + 1} aria-label="按時間排序的合成行情">
      {rows.slice(start, end).map(({ quote, duplicate }, offset) => <li key={start + offset}>
        <span>{timeOf(quote.at)}</span><strong>{showPrice(quote.price)}</strong>
        <small>{duplicate ? "重送" : matchName(quote.match_kind)}</small>
      </li>)}
    </ol>
    {rows.length > QUOTE_PAGE_SIZE && <Pager name="回放行情分頁" label={`第 ${start + 1}–${end} 筆／共 ${rows.length} 筆`}
      before="上一批行情" after="下一批行情" canBefore={start > 0} canAfter={end < rows.length}
      onBefore={() => setStart(Math.max(0, start - QUOTE_PAGE_SIZE))} onAfter={() => setStart(end)} />}
    {result && <div className="mc-summary"><span>行情排除 <b>{result.counts.ignored_quote || 0} 筆</b></span>
      <span>重複事件 <b>{result.counts.duplicate_event || 0} 筆</b></span></div>}
  </section>;
});

export default function Workbench({ replay = runReplay }: { replay?: ReplayTransport }) {
  useEffect(() => { performance.mark("steamer.workbench.ready"); }, []);
  const [draft, setDraft] = useState(initialDraft);
  const draftFile = useRef<HTMLInputElement>(null);
  const [importing, setImporting] = useState(false);
  const [fileNotice, setFileNotice] = useState<{ error: boolean; text: string } | null>(null);
  const { profit, loss, lots } = draft;
  useEffect(() => {
    try {
      sessionStorage.setItem(DRAFT_KEY, JSON.stringify(draft));
    } catch {
      // Keep edits in this view if storage is unavailable.
    }
  }, [draft]);
  function edit(field: keyof Draft, value: string) {
    setFileNotice(null);
    setDraft(current => ({ ...current, [field]: value }));
  }
  const [detailTab, setDetailTab] = useState<"overview" | "trace">("overview");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<ReplayResult | null>(null);
  const inputs = result?.input_events || fixture.events;
  const quotes = useMemo(() => indexQuotes(inputs), [inputs]);
  const symbol = "DEMO_A";
  const valid = validDraft(draft);
  const locked = busy || importing;
  const draftChanged = result && (profit !== result.parameters.take_profit ||
    loss !== result.parameters.stop_loss || Number(lots) !== result.parameters.lots);
  const shares = Number(lots) * target.lot_size;
  const filled = useMemo(() => result?.trace.reduce((sum, e) =>
    sum + (e.kind === "paper_fill" ? e.quantity_shares || 0 : 0), 0), [result]);
  const fmtMetric = (value?: number) => value === undefined ? "—" : number.format(value);

  async function importFile(file: File) {
    setImporting(true);
    try {
      const next = await readDraftFile(file);
      setDraft(next);
      setFileNotice({ error: false, text: "已匯入 TW-C04 草稿。" });
    } catch (cause) {
      setFileNotice({ error: true, text: cause instanceof Error ? cause.message : "無法讀取草稿檔案。" });
    } finally {
      setImporting(false);
    }
  }

  function exportFile() {
    try {
      downloadDraft(draft);
      setFileNotice({ error: false, text: "已送出 TW-C04 草稿下載。" });
    } catch (cause) {
      setFileNotice({ error: true, text: cause instanceof Error ? cause.message : "無法下載草稿。" });
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!valid || locked) return;
    setBusy(true);
    setError("");
    setResult(null);
    try {
      const output = await replay({ symbol, take_profit: profit, stop_loss: loss, lots: Number(lots) });
      setResult(output);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
    }
  }

  return <main className="mc-main">
    <header className="mc-title"><div><p>台股整股 <span>/</span> 模擬交易</p><h1>策略卡工作台</h1></div>
      <span className="mc-mode"><i aria-hidden="true" />離線模擬</span></header>
    <div className="mc-columns">
      <section className="mc-strategy" aria-labelledby="card-title">
        <header className="mc-card-top"><span className="mc-code">TW-C04</span><span>交易卡 · OCO</span></header>
        <h2 id="card-title">停利停損二擇一</h2>
        <p className="mc-description">第一個命中的條件觸發限價賣出，並鎖定另一分支。</p>
        <div className="mc-position"><span>示範持倉</span><strong>{symbol}</strong><span>{number.format(fixture.positions.DEMO_A)} 股</span></div>
        <form onSubmit={submit} aria-busy={locked}>
          <fieldset disabled={locked}><legend>出場條件</legend>
            <div className="mc-field-pair">
              <label><span>停利價 ≥</span><div><input name="take_profit" type="number" step="any" min="0" required value={profit} onChange={e => edit("profit", e.target.value)} aria-label="停利價" /><span>元</span></div></label>
              <label><span>停損價 ≤</span><div><input name="stop_loss" type="number" step="any" min="0" required value={loss} onChange={e => edit("loss", e.target.value)} aria-label="停損價" /><span>元</span></div></label>
            </div>
            <label className="mc-lots"><span>出場張數</span><div><input name="lots" type="number" step="1" min="1" required value={lots} onChange={e => edit("lots", e.target.value)} aria-label="出場張數" /><span>張</span></div></label>
          </fieldset>
          <div className="mc-order-preview">限價 {showPrice(__OCO_DEFAULTS__.exitPrice)} 元 · 當日有效 · {Number.isSafeInteger(shares) && shares > 0 ? number.format(shares) : "—"} 股</div>
          {!valid && <p className="mc-warning" role="status">{draftRules}</p>}
          {valid && shares > fixture.positions.DEMO_A && <p className="mc-warning">出場數量超過示範持倉，可回放檢視風控結果。</p>}
          <button className="mc-run" type="submit" disabled={!valid || locked}><span aria-hidden="true">▷</span>{busy ? "正在回放…" : result ? "重新執行回放" : "執行離線回放"}</button>
        </form>
        <div className="mc-pager mc-draft-actions" role="group" aria-label="TW-C04 草稿檔案">
          <button type="button" disabled={locked} onClick={() => draftFile.current?.click()}>匯入草稿</button>
          <button type="button" disabled={locked || !valid} onClick={exportFile}>匯出草稿</button>
          <input ref={draftFile} type="file" hidden accept=".json,application/json" aria-label="選擇草稿 JSON"
            onChange={event => {
              const file = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              if (file && !locked) void importFile(file);
            }} />
        </div>
        {fileNotice && <p className={fileNotice.error ? "mc-error" : "mc-note"}
          role={fileNotice.error ? "alert" : "status"}>{fileNotice.text}</p>}
        {error && <p className="mc-error" role="alert">{error}</p>}
      </section>
      <div className="mc-right">
        <nav className="tool-tabs" aria-label="回放結果檢視">
          <button type="button" aria-pressed={detailTab === "overview"} onClick={() => setDetailTab("overview")}>行情與帳本</button>
          <button type="button" aria-pressed={detailTab === "trace"} onClick={() => setDetailTab("trace")}>事件明細與來源</button>
        </nav>
        <div className="mc-overview" hidden={detailTab !== "overview"}>
        <MarketTape key={result ? snapshotKey(result) : "preview"} rows={quotes.rows} result={result} />
        <section className="mc-panel" aria-labelledby="result-title" aria-busy={busy}>
          <header className="mc-panel-head"><h2 id="result-title">模擬帳本</h2><span role="status">{busy ? "計算中" : error ? "回放失敗" : draftChanged ? "顯示上次參數結果" : result ? "回放完成" : "等待回放"}</span></header>
          <dl className="mc-metrics">
            <div><dt>模擬委託</dt><dd>{fmtMetric(result ? result.counts.paper_order || 0 : undefined)}<small>筆</small></dd></div>
            <div><dt>模擬成交</dt><dd>{fmtMetric(filled)}<small>股</small></dd></div>
            <div><dt>剩餘持股</dt><dd>{fmtMetric(result?.positions[symbol])}<small>股</small></dd></div>
          </dl>
          {result ? <div className="mc-summary"><span>模擬現金 <b>{showPrice(result.cash)} 元</b></span><span>風控阻擋 <b>{result.counts.risk_denied || 0} 筆</b></span></div>
            : <p className="mc-note">執行回放後可查看風控、成交及事件明細。</p>}
        </section>
        </div>
        <div className="mc-result-detail" hidden={detailTab !== "trace"}>
        {!result && <p className="mc-note">執行回放後可查看事件明細與來源。</p>}
        {result && <><Trace key={snapshotKey(result)} result={result} quotes={quotes.byId} />
          <details className="mc-panel mc-identity"><summary>編譯版本與回放來源</summary>
            <dl><dt>卡片版本</dt><dd>{result.card_version}</dd><dt>編譯計畫 ID</dt><dd>{result.plan_id}</dd>
              <dt>執行參數</dt><dd>{result.parameters.symbol} · 停利 {result.parameters.take_profit} · 停損 {result.parameters.stop_loss} · {result.parameters.lots} 張</dd>
              <dt>場景 ID</dt><dd>{result.scenario_id}</dd><dt>場景指紋</dt><dd>{result.scenario_hash}</dd>
              <dt>能力檔指紋</dt><dd>{result.target_profile_hash}</dd><dt>撮合模型</dt><dd>{result.fill_model}</dd>
              <dt>模式 / 來源</dt><dd>{result.mode} / {result.origin}</dd><dt>券商異動</dt><dd>{result.broker_mutations}</dd>
            </dl></details></>}
        </div>
      </div>
    </div>
  </main>;
}
