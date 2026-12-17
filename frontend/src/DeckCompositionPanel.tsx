import { useId, useState } from "react";
import type { FormEvent } from "react";
import example from "../../examples/offline/tw-deck-composition.json";
import "./deckComposition.css";

interface Endpoint {
  card: string;
  port: string;
}

interface Connection {
  from: Endpoint;
  to: Endpoint;
}

interface Port {
  name: string;
  type: string;
  scope: { market: string; session: string; frequency: string };
  snapshot?: { id: string; generated_at: string; expires_at: string };
}

export interface DeckCompositionDocument {
  schema: string;
  fixture_time: string;
  cards: { id: string; kind: string; inputs: Port[]; outputs: Port[] }[];
  connections: Connection[];
}

interface Diagnostic {
  code: string;
  path: string;
  message: string;
  severity: string;
  file?: string | null;
  line?: number | null;
  column?: number | null;
}

export type DeckPreflightResult = { schema_version: string; phase: "deck_preflight"; diagnostics: Diagnostic[] } & (
  | { status: "ok"; order: string[]; bindings: (Connection & { type: string; snapshot_id?: string })[] }
  | { status: "invalid" | "input_error" }
);

interface Props {
  initialDocument?: DeckCompositionDocument;
  preflight: (document: unknown) => Promise<DeckPreflightResult>;
}

const endpointLabel = (endpoint: Endpoint) => endpoint.card + "." + endpoint.port;
const sameEndpoint = (a: Endpoint, b: Endpoint) => a.card === b.card && a.port === b.port;

function PortSelect({ label, selected, ports, onChange }: {
  label: string; selected: Endpoint; ports: { endpoint: Endpoint; port: Port }[];
  onChange: (endpoint: Endpoint) => void;
}) {
  const index = ports.findIndex(({ endpoint }) => sameEndpoint(endpoint, selected));
  return <label><span>{label}</span>
    <select value={index} onChange={event => onChange(ports[Number(event.target.value)].endpoint)}>
      {index === -1 && <option value={-1}>{endpointLabel(selected)}（找不到接點）</option>}
      {ports.map(({ endpoint, port }, i) =>
        <option value={i} key={i}>{endpointLabel(endpoint)} · {port.type}</option>)}
    </select>
  </label>;
}

export default function DeckCompositionPanel({ initialDocument = example, preflight }: Props) {
  const title = useId();
  const [draft, setDraft] = useState(initialDocument);
  const [result, setResult] = useState<DeckPreflightResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const inputs = draft.cards.flatMap(card => card.inputs.map(port => ({
    endpoint: { card: card.id, port: port.name }, port,
  })));
  const outputs = draft.cards.flatMap(card => card.outputs.map(port => ({
    endpoint: { card: card.id, port: port.name }, port,
  })));
  const nextInput = inputs.find(({ endpoint }) =>
    !draft.connections.some(connection => sameEndpoint(connection.to, endpoint)));

  function update(next: DeckCompositionDocument) {
    setDraft(next);
    setResult(null);
    setFailure("");
  }

  function setEndpoint(index: number, side: keyof Connection, endpoint: Endpoint) {
    update({ ...draft, connections: draft.connections.map((connection, i) =>
      i === index ? { ...connection, [side]: endpoint } : connection) });
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setResult(null);
    setFailure("");
    setBusy(true);
    try {
      setResult(await preflight(draft));
    } catch (error) {
      setFailure(error instanceof Error ? error.message || "未知錯誤" : String(error) || "未知錯誤");
    } finally {
      setBusy(false);
    }
  }

  return <section className="deck-composition" aria-labelledby={title}>
    <header><h2 id={title}>Deck 接線預檢</h2>
      <p>選擇各張卡片接收資料的來源，再檢查接點、股票池快照與卡片順序。</p></header>
    <form onSubmit={submit}>
      <fieldset disabled={busy}>
        <legend>輸出來源</legend>
        <ul className="deck-sources">
          {outputs.map(({ endpoint, port }, i) => <li key={i}>
            <strong>{endpointLabel(endpoint)}</strong> <span>{port.type}</span>
            <div>{port.scope.market} · {port.scope.session} · {port.scope.frequency}</div>
            {port.snapshot && <dl>
              <dt>快照 ID</dt><dd>{port.snapshot.id}</dd>
              <dt>產生時間</dt><dd><time>{port.snapshot.generated_at}</time></dd>
              <dt>到期時間</dt><dd><time>{port.snapshot.expires_at}</time></dd>
            </dl>}
          </li>)}
        </ul>
        {!outputs.length && <p>這組卡片沒有輸出接點。</p>}
        <label><span>預檢基準時間（含時區）</span>
          <input name="fixture_time" type="text" spellCheck={false} value={draft.fixture_time}
            onChange={event => update({ ...draft, fixture_time: event.target.value })} />
        </label>
      </fieldset>
      <fieldset disabled={busy}>
        <legend>接線配置</legend>
        {draft.connections.map((connection, i) => <div role="group" aria-label={`接線 ${i + 1}`} className="deck-wire" key={i}>
          <PortSelect label="來源輸出" selected={connection.from} ports={outputs}
            onChange={endpoint => setEndpoint(i, "from", endpoint)} />
          <PortSelect label="下游輸入" selected={connection.to} ports={inputs}
            onChange={endpoint => setEndpoint(i, "to", endpoint)} />
          <button type="button" aria-label={`移除接線 ${i + 1}`} onClick={() =>
            update({ ...draft, connections: draft.connections.filter((_, index) => index !== i) })}>移除</button>
        </div>)}
        {!draft.connections.length && <p>尚未設定接線。</p>}
        <button type="button" disabled={!outputs.length || !nextInput} onClick={() => {
          if (nextInput && outputs.length) update({ ...draft, connections: [...draft.connections,
            { from: outputs[0].endpoint, to: nextInput.endpoint }] });
        }}>新增接線</button>
      </fieldset>
      <button className="deck-submit" type="submit" disabled={busy}>{busy ? "預檢中…" : "執行接線預檢"}</button>
    </form>
    <div className="deck-outcome" aria-busy={busy}>
      <h3>預檢結果</h3>
      <p role="status">{busy ? "正在檢查接線…" : failure ? "無法完成預檢" : !result ? "等待預檢" :
        result.status === "ok" ? "接線通過" : result.status === "invalid" ? "接線未通過" : "輸入資料讀取失敗"}</p>
      {failure && <p role="alert">{failure}</p>}
      {result?.status === "ok" && <>
        <h4>卡片順序</h4><ol className="deck-order">{result.order.map(card => <li key={card}>{card}</li>)}</ol>
        <h4>確認的接線</h4>
        {result.bindings.length ? <ul className="deck-bindings">{result.bindings.map((binding, i) =>
          <li key={i}><strong>{endpointLabel(binding.from)} → {endpointLabel(binding.to)}</strong>
            <span>{binding.type}{binding.snapshot_id && ` · 快照 ${binding.snapshot_id}`}</span></li>)}</ul> : <p>沒有接線。</p>}
      </>}
      {!!result?.diagnostics.length && <ul className="deck-diagnostics">{result.diagnostics.map((diagnostic, i) =>
        <li key={i}><strong>{diagnostic.code}</strong><code>{diagnostic.path}</code><span>{diagnostic.message}</span>
          {diagnostic.file && <small>{[diagnostic.file, diagnostic.line, diagnostic.column].filter(v => v != null).join(":")}</small>}
        </li>)}</ul>}
    </div>
  </section>;
}
