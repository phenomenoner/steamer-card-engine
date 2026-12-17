export type Draft = { profit: string; loss: string; lots: string };

const SCHEMA = "steamer.tw-c04.draft.v1";
const MAX_BYTES = 4096;
export const draftRules = "價格須為正值，整數最多 10 位、小數最多 8 位，且停利高於停損。張數須為 1 至 1,000,000 的整數。";

// card_program.price compares positive decimals exactly. Normalizing to 8 places preserves
// distinctions above Number.MAX_SAFE_INTEGER when scaled, including the last fractional digit.
function scaledPrice(value: string): bigint | null {
  const parts = /^([0-9]{1,10})(?:\.([0-9]{1,8}))?$/.exec(value);
  return parts ? BigInt(parts[1] + (parts[2] || "").padEnd(8, "0")) : null;
}

export function validDraft({ profit, loss, lots }: Draft): boolean {
  const high = scaledPrice(profit);
  const low = scaledPrice(loss);
  return high !== null && low !== null && high > low && low > BigInt(0)
    && /^[0-9]+$/.test(lots) && Number(lots) >= 1 && Number(lots) <= 1_000_000;
}

export async function readDraftFile(file: File): Promise<Draft> {
  if (file.size > MAX_BYTES) throw new Error("草稿檔案超過 4 KiB。");
  const text = await file.text();
  let value;
  try {
    value = JSON.parse(text);
  } catch {
    throw new Error("草稿檔案必須是有效的 JSON。");
  }
  // This flat schema has four fields. Count the actual keys too, as JSON.parse merges duplicates.
  const keys = text.match(/"(?:\\.|[^"\\])*"\s*:/g);
  if (!value || typeof value !== "object" || Array.isArray(value) || keys?.length !== 4
    || Object.keys(value).length !== 4 || value.schema !== SCHEMA
    || ![value.profit, value.loss, value.lots].every(field => typeof field === "string")) {
    throw new Error("請選擇 TW-C04 第一版草稿，欄位須為停利、停損與張數。");
  }
  const draft = { profit: value.profit, loss: value.loss, lots: value.lots };
  if (!validDraft(draft)) throw new Error("草稿數值無效。" + draftRules);
  return draft;
}

export function downloadDraft({ profit, loss, lots }: Draft): void {
  if (!validDraft({ profit, loss, lots })) throw new Error("草稿數值無效。" + draftRules);
  const blob = new Blob([JSON.stringify({ schema: SCHEMA, profit, loss, lots }, null, 2) + "\n"],
    { type: "application/json" });
  if (blob.size > MAX_BYTES) throw new Error("草稿檔案超過 4 KiB。");
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "tw-c04-draft.json";
  try {
    anchor.click();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}
