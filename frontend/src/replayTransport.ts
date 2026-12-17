export type ReplayParameters = {
  symbol: string;
  take_profit: string;
  stop_loss: string;
  lots: number;
};

export type Quote = {
  id: string;
  at: string;
  symbol: string;
  price: string;
  quantity_shares: number;
  match_kind: string;
};

export type TraceEvent = {
  kind: string;
  event_id: string;
  at?: string;
  order_id?: string;
  rule_id?: string;
  quantity_shares?: number;
  remaining_shares?: number;
  price?: string;
  limit_price?: string;
  reason?: string;
  state?: string;
  status?: string;
};

export type ReplayResult = {
  status: "ok";
  mode: "offline_paper";
  origin: "synthetic";
  broker_mutations: number;
  card_version: string;
  parameters: ReplayParameters;
  input_events: Quote[];
  trace: TraceEvent[];
  positions: Record<string, number>;
  cash: string;
  plan_id: string;
  scenario_id: string;
  scenario_hash: string;
  target_profile_hash: string;
  fill_model: string;
  counts: Record<string, number>;
};

type NativeBridge = { core: { invoke: (command: string, args: object) => Promise<unknown> } };
declare global {
  interface Window { __TAURI__?: NativeBridge }
}

export type ReplayTransport = (parameters: ReplayParameters) => Promise<ReplayResult>;

export const runReplay: ReplayTransport = async (parameters) => {
  let payload;
  if (window.__TAURI__) {
    payload = await window.__TAURI__.core.invoke("offline_replay", { parameters });
  } else {
    const response = await fetch("/api/offline/replay", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(parameters),
    });
    if (!response.headers.get("content-type")?.includes("application/json")) {
      throw new Error("未取得工作台 API 回覆，請確認本機 Mission Control 服務已啟動。");
    }
    payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || `本機 API 回應 HTTP ${response.status}`);
  }
  const result = payload as Partial<ReplayResult> | null;
  if (!result || result.status !== "ok" || result.mode !== "offline_paper" ||
      result.origin !== "synthetic" || result.broker_mutations !== 0 ||
      !Array.isArray(result.trace) || !Array.isArray(result.input_events) ||
      !result.counts || !result.positions || !result.parameters ||
      typeof result.plan_id !== "string" || typeof result.cash !== "string") {
    throw new Error("回覆與離線合成回放契約不符，請確認引擎版本。");
  }
  return result as ReplayResult;
};
