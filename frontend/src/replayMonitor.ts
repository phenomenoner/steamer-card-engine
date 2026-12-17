import type { Quote, ReplayResult } from "./replayTransport";

export const TRACE_PAGE_SIZE = 4;
export const QUOTE_PAGE_SIZE = 6;

export type MarketQuote = Quote & {
  kind?: string;
  available_at?: string;
  venue?: string;
  session?: string;
};

export function indexQuotes(inputs: MarketQuote[]) {
  const byId = new Map<string, MarketQuote>();
  const rows = [];
  for (const quote of inputs) {
    if (quote.kind && quote.kind !== "quote") continue;
    const duplicate = byId.has(quote.id);
    if (!duplicate) byId.set(quote.id, quote);
    rows.push({ quote, duplicate });
  }
  return { byId, rows };
}

export function matchName(kind: string) {
  if (kind === "trial") return "試撮";
  if (kind === "regular_trade") return "成交";
  if (kind === "snapshot") return "快照";
  return "類型未知";
}

export function snapshotKey(result: ReplayResult) {
  return [result.plan_id, result.scenario_hash, result.target_profile_hash, result.fill_model,
    result.trace.length].join("/");
}

const BOOKMARK = "steamer.workbench.trace.v1";

export function restoreCursor(identity: string, total: number) {
  try {
    const record = JSON.parse(sessionStorage.getItem(BOOKMARK) || "null");
    if (record?.identity === identity && Number.isSafeInteger(record.end)
        && record.end > 0 && record.end <= total && (total - record.end) % TRACE_PAGE_SIZE === 0) {
      return record.end as number;
    }
  } catch {
    // A browser with unavailable storage can still navigate in memory.
  }
  return total;
}

export function saveCursor(identity: string, end: number) {
  try {
    sessionStorage.setItem(BOOKMARK, JSON.stringify({ identity, end }));
  } catch {
    // Browsing the current snapshot does not require persistent storage.
  }
}
