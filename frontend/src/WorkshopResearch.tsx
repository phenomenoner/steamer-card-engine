import { useState } from "react";
import { researchReport } from "./workshopSimulation";
import type { BlueprintId, ResearchReport, SavedDeck, Source } from "./workshopSimulation";

type Props = { blueprint: BlueprintId; deck: SavedDeck; sources: Source[] };
type Receipt = { report: ResearchReport; name: string; version: number };
const modelNames = { ticks: "逐筆回放", ohlc: "K 棒回測" };
const assumptionNames: Record<string, string> = {
  fill_policy: "撮合假設", portfolio: "帳本", fee_bps: "手續費（bps）",
  buy_tax_bps: "買進稅（bps）", slippage_bps: "滑價（bps）", shares_per_lot: "每張股數",
};
const statuses: Record<string, string> = {
  done: "完成", skipped: "略過", waiting: "等待", filled: "成交", partial_fill: "部分成交",
  no_signal: "未觸發", no_next_bar: "缺少下一根 K 棒", missing_next_bar: "下一根 K 棒資料缺失",
  no_liquidity: "後續成交量不足", data_not_available_before_next_open: "下一根開盤時資料尚未可用",
};

export default function WorkshopResearch({ blueprint, deck, sources }: Props) {
  const [model, setModel] = useState<ResearchReport["model"]>("ticks");
  const [source, setSource] = useState("synthetic");
  const [receipts, setReceipts] = useState<Receipt[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  async function submit() {
    setBusy(true);
    setMessage("");
    try {
      const report = await researchReport(blueprint, deck, model === "ohlc" ? "synthetic" : source, model);
      setReceipts(previous => [{ report, name: deck.name, version: deck.version }, ...previous].slice(0, 2));
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "無法執行本機研究。");
    } finally {
      setBusy(false);
    }
  }

  function download() {
    const file = new Blob([JSON.stringify(receipts, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(file);
    const link = document.createElement("a");
    link.href = url;
    link.download = "steamer-research-results.json";
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const comparable = receipts.length === 2 && receipts[0].report.model === receipts[1].report.model &&
    receipts[0].report.input_fingerprint === receipts[1].report.input_fingerprint;

  return <details className="sw-research">
    <summary>回放與回測</summary>
    <p>使用「{deck.name}」v{deck.version}，可保留最近兩筆結果比對。</p>
    <label htmlFor="sw-research-model">研究模型</label>
    <select id="sw-research-model" value={model} disabled={busy}
      onChange={event => setModel(event.target.value === "ohlc" ? "ohlc" : "ticks")}>
      {Object.entries(modelNames).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
    </select>
    {model === "ticks" ? <>
      <label htmlFor="sw-research-source">研究資料</label>
      <select id="sw-research-source" value={source} disabled={busy} onChange={event => setSource(event.target.value)}>
        {sources.filter(item => item.available && item.blueprints.includes(blueprint))
          .map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
      </select>
    </> : <p>合成 K 棒支援簡單選股與價格門檻，依可見時間在下一根開盤模擬。</p>}
    <div className="sw-actions">
      <button type="button" onClick={() => void submit()} disabled={busy}>{busy ? "研究執行中" : "執行指定版本"}</button>
      {receipts.length > 0 && <button type="button" onClick={download}>匯出研究結果</button>}
    </div>
    {message && <p role="status">{message}</p>}
    {receipts.length > 1 && <p>{comparable ? "資料與模型相同，可對照不同計畫版本。" : "資料或模型不同，請並列查看各自的撮合假設。"}</p>}
    {receipts.map(({ report, name, version }, index) => <details key={index + report.report_fingerprint} open={index === 0}>
      <summary>{name} v{version} · {modelNames[report.model]} · {report.source}</summary>
      <p>計畫 <code>{report.plan_id}</code></p>
      <p>資料指紋 <code>{report.input_fingerprint}</code></p>
      <p>{Object.entries(report.assumptions).map(([key, value]) => (assumptionNames[key] ?? key) + " " + value).join(" · ")}</p>
      {report.results.map((item, row) => <p key={row}>
        {item.symbol} {statuses[item.status ?? item.lastOutcome ?? ""] ?? item.status ?? item.lastOutcome}
        {item.fill_price && " · 成交價 " + item.fill_price}
        {item.receipts && " · " + item.receipts.map(receipt => receipt.detail).join(" ")}
      </p>)}
      {report.limitations.map(text => <p key={text}>{text}</p>)}
    </details>)}
  </details>;
}
