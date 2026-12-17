/// <reference types="vite/client" />
import catalog from "../../src/steamer_card_engine/workshop_catalog.json";

export type BlueprintId = "conditions" | "bubble" | "depth";
export type CardId = keyof typeof catalog.cards;
type Field = { key: string; label: string; value: string; min: number; max: number; step: number };
type Slot = { label: string; input: string; output: string; choices: CardId[]; optional?: boolean };
type Blueprint = { id: BlueprintId; title: string; description: string; account: string; slots: Slot[] };
export const cards: Record<CardId, { title: string; kind: string; fields: Field[] }> = catalog.cards;
export const blueprints = catalog.blueprints as Blueprint[];

export type CardPreset = {
  schema: "steamer-workshop-card/v1"; id: string; version: number; title: string;
  base: CardId; values: Record<string, string>;
};
export type CatalogEntry = CardPreset & {
  fingerprint: string; inputs: Record<string, string>; outputs: Record<string, string>; services: string[];
};
export type Stage = { card: CardId | null; values: Record<string, string>; preset?: CardPreset };
export type Draft = { name: string; stages: Stage[]; notifyFrom?: "pool" | "entry" };
export type SavedDeck = Draft & { version: number };
export type SavedDecks = Partial<Record<BlueprintId, SavedDeck>>;

export function makeStage(card: CardId | null): Stage {
  return { card, values: Object.fromEntries(card ? cards[card].fields.map(item => [item.key, item.value]) : []) };
}

export function newDraft(template: Blueprint): Draft {
  return {
    name: template.title,
    stages: template.slots.map(slot => makeStage(slot.optional ? null : slot.choices[0])),
  };
}

export function checkStage(slot: Slot, stage: Stage): string {
  if (!stage.card) return slot.optional ? "" : "請選擇一張相容卡。";
  if (!slot.choices.includes(stage.card)) return "卡牌的輸入或輸出與本階段不相容。";
  for (const item of cards[stage.card].fields) {
    const raw = stage.values[item.key] ?? "";
    const value = Number(raw);
    const units = (value - item.min) / item.step;
    if (!raw.trim() || !Number.isFinite(value) || value < item.min || value > item.max ||
        Math.abs(units - Math.round(units)) > 1e-7) {
      return item.label + "須介於 " + item.min + "～" + item.max + "，每次增減 " + item.step + "。";
    }
  }
  if (stage.card === "shortPool" && Number(stage.values.min) > Number(stage.values.max)) {
    return "最低股價須小於或等於最高股價。";
  }
  return "";
}

export function checkDeck(template: Blueprint, deck: Draft): string {
  if (!deck.name.trim() || deck.name.length > 42) return "組合名稱須為 1～42 個字。";
  if (deck.stages.length !== template.slots.length) return "藍圖的階段數與範本不符。";
  for (const [index, slot] of template.slots.entries()) {
    const issue = checkStage(slot, deck.stages[index]);
    if (issue) return slot.label + "：" + issue;
  }
  return "";
}

export const storageKey = "steamer.workshop.local.v1";
export type SavedVersions = Partial<Record<BlueprintId, SavedDeck[]>>;
const historySchema = "steamer-workshop-history/v2";

function validSaved(template: Blueprint, candidate: SavedDeck): boolean {
  return Boolean(candidate && typeof candidate.name === "string" && Array.isArray(candidate.stages) &&
    Number.isSafeInteger(candidate.version) && candidate.version > 0 &&
    candidate.stages.every(stage => stage && stage.values && typeof stage.values === "object" &&
      !Array.isArray(stage.values) && Object.values(stage.values).every(value => typeof value === "string")) &&
    !checkDeck(template, candidate));
}

export function loadVersions(raw: string | null): SavedVersions {
  if (raw === null) return {};
  const decoded = JSON.parse(raw);
  if (!decoded || typeof decoded !== "object" || Array.isArray(decoded)) throw new Error("Invalid saved deck file");
  const isHistory = decoded.schema === historySchema;
  if ("schema" in decoded && !isHistory) throw new Error("Unsupported saved deck file");
  const byBlueprint = isHistory ? decoded.decks : decoded;
  if (!byBlueprint || typeof byBlueprint !== "object" || Array.isArray(byBlueprint)) {
    throw new Error("Invalid saved deck history");
  }
  const valid: SavedVersions = {};
  for (const [key, entry] of Object.entries(byBlueprint)) {
    const template = blueprints.find(item => item.id === key);
    if (!template) throw new Error("Unknown saved blueprint");
    const versions = (isHistory ? entry : [entry]) as SavedDeck[];
    if (!Array.isArray(versions) || !versions.length ||
        versions.some((candidate, index) => !validSaved(template, candidate) ||
          (index > 0 && versions[index - 1].version >= candidate.version))) throw new Error("Invalid saved deck history");
    valid[template.id] = versions;
  }
  return valid;
}

export function latestDecks(history: SavedVersions): SavedDecks {
  return Object.fromEntries(Object.entries(history).map(([key, versions]) => [key, versions[versions.length - 1]]));
}

export function encodeVersions(decks: SavedVersions): string {
  return JSON.stringify({ schema: historySchema, decks });
}

export type PaperLedger = {
  cash: string; reserved_cash: string; positions: Record<string, number>;
  shortPositions?: { symbol: string; strategy: string; shares: number }[];
  orders: { order_id: string; symbol: string; remaining_shares: number; state?: string; limit_price: string }[];
  audit: { kind: string; order_id?: string; at: string; quantity_shares?: number; symbol?: string }[];
};

export type Operation = {
  requestId: string; action: "pause" | "resume" | "replace" | "cancel";
  blueprint?: BlueprintId; orderId?: string; limit?: string;
};
export type OperationPreview = { previewId: string; action: Operation["action"]; state: string; detail: string };
export type OperationReceipt = OperationPreview & { operationId: string; seq: number };

export type Run = {
  template: Blueprint;
  deck: SavedDeck;
  index: number;
  steps: ({ label: string; detail: string; state: "waiting" | "done" | "skipped"; at?: string } | null)[];
  receipts: { at: string; title: string; detail: string }[];
  remainingLots: number;
  planId?: string;
  ledger?: PaperLedger;
  marketResources?: Record<string, string>;
  market?: Record<string, { quote: string; book: string; price?: number | string; bid?: number | string }>;
  lastOutcome: "waiting" | "done" | "skipped";
};

export type Source = { id: string; title: string; blueprints: BlueprintId[]; available: boolean };
type FrameReport = { seq?: number; at: string; event: string; runs: Run[] };
export type Replay = {
  schema: "steamer-workshop-replay/v1";
  mode: "offline_paper";
  brokerMutations: 0;
  status: "ok";
  replayId: string;
  source: { id: string; title: string; origin: "synthetic" | "recorded_input"; sourceHash: string;
    date: string; counts: Record<string, number>; description: string };
  framesSeen: number;
  frames: FrameReport[];
};

export async function loadSources(signal: AbortSignal): Promise<Source[]> {
  const response = await fetch(workshopUrl("sources"), { signal, cache: "no-store" });
  if (!response.ok || !response.headers.get("Content-Type")?.includes("application/json")) {
    throw new Error("無法讀取本機引擎的回放來源。請確認本機 Steamer 服務正在執行。");
  }
  return response.json();
};

export type Activation = {
  activationId: string;
  requestId: string;
  status: "waiting" | "completed";
  source: string;
  request: { source: string; sourceHash: string; decks: SavedDecks };
  planIds: Partial<Record<BlueprintId, string>>;
  replay?: Replay;
  controls?: OperationReceipt[];
};

export const activationKey = "steamer.workshop.activation.v2";

export function compatibleDecks(source: Source, decks: SavedDecks): SavedDecks {
  return Object.fromEntries(Object.entries(decks).filter(([key]) => source.blueprints.includes(key as BlueprintId)));
}

function workshopUrl(path: string) {
  const localPath = "/api/offline/workshop/" + path;
  if (!window.__TAURI__) return localPath;
  const nativePort = import.meta.env.VITE_STEAMER_WORKSHOP_V4 === "1" ? 8040 : 8000;
  const engine = new URL(import.meta.env.VITE_STEAMER_WORKSHOP_ENGINE || `http://127.0.0.1:${nativePort}`);
  if (engine.protocol !== "http:" || engine.hostname !== "127.0.0.1" ||
      engine.username || engine.password || !engine.port) throw new Error("桌面工坊只連接已設定的本機引擎。");
  return engine.origin + localPath;
}

async function readWorkshop<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const target = workshopUrl(path);
  let response: Response;
  try {
    response = await fetch(target, {
      cache: "no-store", signal,
      ...(body === undefined ? {} : {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      }),
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new Error("本機引擎目前未回應。啟動後可沿用原本的執行識別讀回。");
  }
  if (!response.headers.get("Content-Type")?.includes("application/json")) {
    throw new Error("本機引擎 API 未就緒。請從本機瀏覽器工作台開啟發明工坊。");
  }
  const result = await response.json();
  if (!response.ok) {
    const path = result.diagnostic?.path;
    throw new Error((path ? path + " · " : "") + (result.detail || "本機引擎無法完成操作。"));
  }
  return result as T;
}

export function latestLedger(activationId: string, blueprint: BlueprintId, signal: AbortSignal) {
  return readWorkshop<PaperLedger>("activations/" + activationId + "/ledgers/" + blueprint, undefined, signal);
}

export function previewOperation(activationId: string, operation: Operation) {
  return readWorkshop<OperationPreview>("activations/" + activationId + "/operations/preview", operation);
}

export async function confirmOperation(activationId: string, operation: Operation, previewId: string) {
  return checkedActivation(await readWorkshop<Activation>("activations/" + activationId + "/operations/confirm",
    { operation, previewId }));
}

export type WorkshopCapabilities = {
  marketProfiles: { market: string; session: string; title: string; data: string; cards: CardId[];
    sharesPerUnit: number; executable: boolean }[];
  externalGates: { id: string; title: string; owner: string; required_evidence: string; allowed: false }[];
};

export function loadCapabilities(signal: AbortSignal) {
  return readWorkshop<WorkshopCapabilities>("capabilities", undefined, signal);
}

export function listCards(signal: AbortSignal): Promise<CatalogEntry[]> {
  return readWorkshop<CatalogEntry[]>("cards", undefined, signal);
}

export function previewCard(document: unknown): Promise<CatalogEntry> {
  return readWorkshop<CatalogEntry>("cards/preview", document);
}

export function saveCard(card: CardPreset): Promise<CatalogEntry> {
  return readWorkshop<CatalogEntry>("cards", card);
}

export function cardPreset(entry: CatalogEntry): CardPreset {
  const { schema, id, version, title, base, values } = entry;
  return { schema, id, version, title, base, values };
}

export type ResearchReport = {
  model: "ticks" | "ohlc"; source: string; plan_id: string; input_fingerprint: string;
  report_fingerprint: string; assumptions: Record<string, string | number>;
  limitations: string[];
  results: { symbol?: string; status?: string; filled_shares?: number; fill_price?: string;
    total_cost?: string; lastOutcome?: string; receipts?: Run["receipts"] }[];
};

export function researchReport(blueprint: BlueprintId, deck: SavedDeck, source: string, model: ResearchReport["model"]) {
  return readWorkshop<ResearchReport>("research", { blueprint, deck, source, model });
}

export async function compileBlueprint(blueprint: BlueprintId, deck: SavedDeck): Promise<string> {
  const plan = await readWorkshop<{ plan_id: string }>("compile", { blueprint, deck });
  if (!/^[a-f0-9]{64}$/.test(plan.plan_id)) throw new Error("本機引擎沒有回覆有效的計畫識別。");
  return plan.plan_id;
}

function checkedActivation(result: Activation, source?: string): Activation {
  const replay = result.replay;
  if (!/^[a-f0-9]{32}$/.test(result.activationId) || !["waiting", "completed"].includes(result.status) ||
      (source && result.source !== source) || result.request?.source !== result.source ||
      (result.status === "completed" && (!replay || replay.schema !== "steamer-workshop-replay/v1" ||
        replay.mode !== "offline_paper" || replay.brokerMutations !== 0 || !replay.replayId ||
        replay.source?.id !== result.source || !Array.isArray(replay.frames) || !replay.frames.length))) {
    throw new Error("本機引擎回覆與紙上執行契約不符。");
  }
  return result;
}

export async function prepareRun(source: Source, decks: SavedDecks): Promise<Activation> {
  return checkedActivation(await readWorkshop<Activation>("activations", {
    requestId: crypto.randomUUID(), source: source.id, decks: compatibleDecks(source, decks),
  }), source.id);
}

export async function resumeRun(id: string, signal: AbortSignal): Promise<Activation> {
  if (!/^[a-f0-9]{32}$/.test(id)) throw new Error("本機的啟用識別已損毀。");
  return checkedActivation(await readWorkshop<Activation>("activations/" + id, undefined, signal));
}

export async function executeRun(activation: Activation): Promise<Activation> {
  return checkedActivation(await readWorkshop<Activation>("activations/" + activation.activationId + "/replay", {}),
    activation.source);
}

export function awaitingRun(template: Blueprint, deck: SavedDeck): Run {
  return { template, deck, index: 0, steps: [], receipts: [], remainingLots: 0, lastOutcome: "waiting" };
};
