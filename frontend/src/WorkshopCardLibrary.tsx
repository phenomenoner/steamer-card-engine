import { useState } from "react";
import { cardPreset, cards as builtins, previewCard, saveCard } from "./workshopSimulation";
import type { CatalogEntry } from "./workshopSimulation";

type Props = { cards: CatalogEntry[]; issue: string; onSaved: (card: CatalogEntry) => void; onReload: () => void };

export default function WorkshopCardLibrary({ cards, issue, onSaved, onReload }: Props) {
  const [source, setSource] = useState("");
  const [preview, setPreview] = useState<CatalogEntry | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const example = { schema: "steamer-workshop-card/v1", id: "my-touch", version: 1,
    title: "我的觸價單", base: "touch", values: { price: "102", lots: "1" } };

  async function check() {
    setBusy(true);
    setPreview(null);
    setMessage("");
    try {
      setPreview(await previewCard(JSON.parse(source)));
    } catch (error) {
      setMessage(error instanceof SyntaxError ? "JSON 格式有誤，請檢查括號和引號。" :
        error instanceof Error ? error.message : "無法編譯這張卡。");
    } finally {
      setBusy(false);
    }
  }

  async function store() {
    if (!preview) return;
    setBusy(true);
    try {
      const saved = await saveCard(cardPreset(preview));
      onSaved(saved);
      setPreview(null);
      setMessage("已匯入「" + saved.title + "」v" + saved.version + "。可從相容階段選取。");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "無法儲存這張卡。");
    } finally {
      setBusy(false);
    }
  }

  return <details className="sw-card-library">
    <summary>版本卡庫 {cards.length} 張匯入卡</summary>
    {issue && <><p role="status">{issue}</p><button type="button" onClick={onReload}>重讀卡庫</button></>}
    {cards.length > 0 && <ul>{cards.map(item => <li key={item.id + ":" + item.version}>
      <strong>{item.title} · v{item.version}</strong><br />{builtins[item.base].kind} · {item.id}
    </li>)}</ul>}
    <label htmlFor="sw-card-import">卡牌 JSON</label>
    <textarea id="sw-card-import" rows={7} value={source} spellCheck={false} disabled={busy}
      onChange={event => { setSource(event.target.value); setPreview(null); setMessage(""); }} />
    <div className="sw-actions">
      <button type="button" disabled={busy} onClick={() => {
        setSource(JSON.stringify(example, null, 2)); setPreview(null); setMessage("");
      }}>帶入範例</button>
      <button type="button" onClick={() => void check()} disabled={!source.trim() || busy}>預覽並編譯</button>
    </div>
    {message && <p role="status">{message}</p>}
    {preview && <div className="sw-card-preview">
      <p>{preview.title} · v{preview.version}</p>
      <p>輸入 {Object.values(preview.inputs).join("、") || "無"} · 輸出 {Object.values(preview.outputs).join("、")}</p>
      <button type="button" disabled={busy} onClick={() => void store()}>匯入這個版本</button>
    </div>}
  </details>;
}
