import { useEffect, useState } from "react";
import { confirmOperation, latestLedger, previewOperation } from "./workshopSimulation";
import type { Activation, Operation, OperationPreview, PaperLedger, Run } from "./workshopSimulation";

type Props = { item: Activation | null; run?: Run; latest: boolean; onChange: (item: Activation) => void };
const names = { pause: "暫停新進場", resume: "恢復進場", replace: "改價", cancel: "撤銷餘量" };
const marketStates: Record<string, string> = { current: "有效", stale: "過期", missing: "缺資料" };
const orderStates: Record<string, string> = {
  working: "委託在途", partially_filled: "部分成交", filled: "已成交", canceled: "已撤銷", unknown: "待核對",
};

export default function WorkshopOperations({ item, run, latest, onChange }: Props) {
  const [ledger, setLedger] = useState<PaperLedger | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState<{ operation: Operation; preview: OperationPreview } | null>(null);
  const [limit, setLimit] = useState("");
  const [orderId, setOrderId] = useState("");
  const [busy, setBusy] = useState(false);
  const unit = run?.template.id;
  const active = latest ? ledger ?? run?.ledger : run?.ledger;
  const orders = active?.orders ?? [];
  const open = orders.filter(order => order.remaining_shares > 0 && order.state !== "canceled");
  const selection = open.find(order => order.order_id === orderId) ?? open[0];
  const toggle = item?.controls?.slice().reverse().find(event => event.action === "resume" || event.action === "pause");
  const canPause = Boolean(item?.status === "waiting" && (item.request.decks.conditions || item.request.decks.depth));

  useEffect(() => {
    setLedger(null);
    setPending(null);
    setError("");
    setOrderId("");
    const controller = new AbortController();
    if (item?.status === "completed" && unit && latest) {
      void latestLedger(item.activationId, unit, controller.signal).then(setLedger, reason => {
        if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "紙上帳本無法讀回。");
      });
    }
    return () => controller.abort();
  }, [item, unit, latest]);

  async function preview(action: Operation["action"]) {
    if (!item) return;
    setBusy(true);
    setError("");
    setPending(null);
    try {
      const operation: Operation = { requestId: crypto.randomUUID(), action };
      if (action === "replace" || action === "cancel") {
        operation.blueprint = unit;
        operation.orderId = selection?.order_id;
        if (action === "replace") operation.limit = limit;
      }
      setPending({ operation, preview: await previewOperation(item.activationId, operation) });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "無法取得操作預覽。");
    } finally {
      setBusy(false);
    }
  }

  async function confirm() {
    if (!item || !pending) return;
    setBusy(true);
    try {
      onChange(await confirmOperation(item.activationId, pending.operation, pending.preview.previewId));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "無法確認紙上操作。");
      setPending(null);
    } finally {
      setBusy(false);
    }
  }

  if (!active && !canPause) return null;
  const lots = new Intl.NumberFormat("zh-TW");
  const symbols = Object.keys({ ...run?.market, ...active?.positions,
    ...Object.fromEntries(orders.map(order => [order.symbol, true])) });
  return <details className="sw-evidence sw-operations">
    <summary>{unit === "conditions" ? "條件單紙上帳本" : "行情、委託與部位"}</summary>
    {active && <>
      <p>現金 {lots.format(Number(active.cash))} 元 · 預留 {lots.format(Number(active.reserved_cash))} 元</p>
      {symbols.length > 0 && <ul className="sw-account-list">{symbols.map(symbol => {
        const quote = run?.market?.[symbol];
        const short = active.shortPositions?.filter(row => row.symbol === symbol).reduce((total, row) => total + row.shares, 0) ?? 0;
        const owned = orders.filter(order => order.symbol === symbol);
        return <li key={symbol}>
          <strong>{symbol}</strong> {lots.format(active.positions[symbol] ?? 0)} 股{short > 0 && " · 空方 " + lots.format(short) + " 股"}
          {quote && <p>報價{marketStates[quote.quote]}{quote.price != null && " · 成交價 " + quote.price}
            {quote.bid != null && " · 買一 " + quote.bid} · 五檔{marketStates[quote.book]}</p>}
          {run?.marketResources?.[symbol] === "subscription_limit" && <p>行情配額已滿，等待可用資源。</p>}
          {owned.map(order => <p key={order.order_id}>
            <code>{order.order_id}</code> · 剩餘 {lots.format(order.remaining_shares)} 股
            {order.state && " · " + (orderStates[order.state] ?? order.state)}
          </p>)}
        </li>;
      })}</ul>}
      {active.audit.map((event, index) => {
        const label = { intent: "意圖", paper_order: "紙上原單", paper_fill: "紙上成交",
          risk_denied: "風控拒絕", paper_cancel: "紙上撤銷" }[event.kind];
        if (!label) return null;
        return <p key={index}>{event.at.length > 13 ? event.at.slice(11, 19) : event.at} · {label}
          {event.quantity_shares && " " + lots.format(event.quantity_shares) + " 股"}
          {event.order_id && <code> {event.order_id}</code>}</p>;
      })}
    </>}
    {canPause && <button type="button" disabled={busy} onClick={() => void preview(toggle?.action === "pause" ? "resume" : "pause")}>
      {names[toggle?.action === "pause" ? "resume" : "pause"]}
    </button>}
    {latest && item?.status === "completed" && selection && <div className="sw-operation">
      <label htmlFor="sw-paper-order">紙上原單</label>
      <select id="sw-paper-order" value={selection.order_id} onChange={event => { setOrderId(event.target.value); setPending(null); }}>
        {open.map(order => <option key={order.order_id} value={order.order_id}>{order.symbol} · {order.order_id}</option>)}
      </select>
      <label htmlFor="sw-paper-limit">新紙上限價</label>
      <input id="sw-paper-limit" inputMode="decimal" value={limit} onChange={event => setLimit(event.target.value)} />
      <div className="sw-actions">
        <button type="button" disabled={busy || !limit} onClick={() => void preview("replace")}>預覽改價</button>
        <button type="button" disabled={busy} onClick={() => void preview("cancel")}>預覽撤單</button>
      </div>
    </div>}
    {pending && <div>
      <p role="status">{pending.preview.detail}</p>
      <button type="button" disabled={busy} onClick={() => void confirm()}>確認{names[pending.operation.action]}</button>
      <button type="button" disabled={busy} onClick={() => setPending(null)}>返回</button>
    </div>}
    {error && <p role="alert">{error}</p>}
    {latest && Boolean(item?.controls?.length) && <ol aria-label="紙上操作回報">
      {item?.controls?.map(event => <li key={event.seq}>{event.detail} <code>{event.operationId}</code></li>)}
    </ol>}
  </details>;
}
