import { useEffect, useState } from "react";
import { cards, loadCapabilities } from "./workshopSimulation";
import type { WorkshopCapabilities as Capabilities } from "./workshopSimulation";

export default function WorkshopCapabilities() {
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState<Capabilities | null>(null);
  const [session, setSession] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open || value) return;
    const controller = new AbortController();
    setError("");
    void loadCapabilities(controller.signal).then(result => {
      setValue(result);
      setSession(result.marketProfiles[0]?.session ?? "");
    }, error => {
      if (!controller.signal.aborted) setError(error instanceof Error ? error.message : "引擎能力暫時無法讀取。");
    });
    return () => controller.abort();
  }, [open, value]);

  const current = value?.marketProfiles.find(profile => profile.session === session);
  return <details className="sw-card-library" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>盤別能力與實機關卡</summary>
    {error && <p role="status">{error}。收起後再展開可重新讀取。</p>}
    {value && <>
      <label htmlFor="sw-capability-session">能力盤別</label>
      <select id="sw-capability-session" value={session} onChange={event => setSession(event.target.value)}>
        {value.marketProfiles.map(item => <option key={item.session} value={item.session}>{item.title}</option>)}
      </select>
      {current && <p>{current.executable ? "可執行紙上回放" : "參考資料與接線預檢"} · 每單位 {current.sharesPerUnit} 股</p>}
      {current && <ul>{current.cards.map(card => <li key={card}>{cards[card].title}</li>)}</ul>}
      <details>
        <summary>實機驗證所需的授權與證據</summary>
        <ul>{value.externalGates.map(gate => <li key={gate.id}>
          <strong>{gate.title}</strong><p>{gate.owner} · 待外部授權</p><p>{gate.required_evidence}</p>
        </li>)}</ul>
      </details>
    </>}
  </details>;
}
