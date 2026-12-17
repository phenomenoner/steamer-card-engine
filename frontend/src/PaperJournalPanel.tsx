import { useState } from "react";

const cursorKey = "steamer.paper-journal.cursor.v1";

type Cursor = { cursor: string; after: number };
type JournalEvent = {
  sequence: number;
  id: string;
  at: string;
  kind: string;
  effects: { kind: string; status?: string; state?: string; order_id?: string }[];
};

function restoredCursor(): Cursor | null {
  try {
    const saved = JSON.parse(sessionStorage.getItem(cursorKey) || "null");
    if (typeof saved?.cursor === "string" && Number.isSafeInteger(saved.after) && saved.after >= 0) {
      return saved;
    }
  } catch {
    // Storage can be disabled by the browser.
  }
  return null;
}

export default function PaperJournalPanel() {
  const [cursor, setCursor] = useState(restoredCursor);
  const [events, setEvents] = useState<JournalEvent[]>([]);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  async function read(fromBeginning = false) {
    setBusy(true);
    setMessage("");
    const prior = fromBeginning ? null : cursor;
    const args = new URLSearchParams({after: String(prior?.after || 0), limit: "20"});
    if (prior) args.set("cursor", prior.cursor);
    try {
      const response = await fetch(`/api/offline/paper/events?${args}`);
      const page = await response.json();
      if (response.status === 409) {
        setMessage("此閱讀位置不屬於目前日誌，請從第一筆讀取。");
        return;
      }
      if (response.status === 503) {
        setMessage("目前無法讀取工作台啟動時指定的紙上日誌。");
        return;
      }
      if (!response.ok || page.mode !== "offline_paper" || !Array.isArray(page.events)
          || typeof page.cursor !== "string" || !Number.isSafeInteger(page.next_after)) {
        throw new Error("日誌回覆格式不符。");
      }
      if (page.events.length || fromBeginning) setEvents(page.events);
      const saved = {cursor: page.cursor, after: page.next_after};
      setCursor(saved);
      try {
        sessionStorage.setItem(cursorKey, JSON.stringify(saved));
      } catch {
        // Reading works for the current view even without storage.
      }
      setMessage(page.has_more
        ? `第 ${page.journal_generation} 代，已讀至第 ${saved.after} 筆，後續仍有事件。`
        : `第 ${page.journal_generation} 代，已讀至第 ${saved.after} 筆。`);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "無法連線到本機工作台。");
    } finally {
      setBusy(false);
    }
  }

  return <main className="mc-panel mc-journal" aria-labelledby="paper-journal-title">
    <header className="mc-panel-head">
      <h2 id="paper-journal-title">紙上日誌</h2><span>唯讀</span>
    </header>
    <nav className="mc-pager" aria-label="紙上日誌游標">
      <button type="button" disabled={busy} onClick={() => read(true)}>從第一筆讀取</button>
      <button type="button" disabled={busy} onClick={() => read()}>讀取新事件</button>
    </nav>
    <p className="mc-note" role="status">{busy ? "正在核對日誌…" : message}</p>
    <ol className="mc-journal-events" start={events[0]?.sequence || 1}>
      {events.map(event => <li key={event.sequence}>
        <span>{event.id} · {event.kind}</span><time dateTime={event.at}>{event.at}</time>
        {event.effects.length > 0 && <details>
          <summary>事件效果</summary>
          <pre>{JSON.stringify(event.effects, null, 2)}</pre>
        </details>}
      </li>)}
    </ol>
  </main>;
}
