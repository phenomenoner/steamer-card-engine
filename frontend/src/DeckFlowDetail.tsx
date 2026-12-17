import {useEffect, useId, useMemo, useRef, useState} from "react";
import {Graph, graphlib, layout, type Point} from "@dagrejs/dagre";
import {cardExplanation, flowEffect, flowPayload} from "./flowLanguage";
import type {Json} from "./workbenchV3Api";
import "./deck-flow.css";

type Step = {node: Json; card?: Json; key: string; title: string};
type Link = {source: Step; target: Step; label: string};
type Box = {width: number; height: number; x: number; y: number};
type Wire = Box & {points: Point[]};
const boxWidth = 166, boxHeight = 62;

function describe(deck: Json, cards: Json[]) {
  const definitions = new Map(cards.map(card => [card.id, card]));
  const nodes: Json[] = deck.cards ?? [];
  const steps: Step[] = nodes.map((node, i) => {
    const card = definitions.get(node.card);
    const copies = nodes.filter(other => other.card === node.card);
    const title = card?.title || card?.name || "未登錄的卡牌";
    return {node, card, key: String(i), title: copies.length === 1 ? title : `${title} · ${copies.indexOf(node) + 1}`};
  });
  const instances = new Map(steps.map(step => [step.node.id, step]));
  const links: Link[] = [];
  for (const {from, to} of deck.connections ?? []) {
    const source = instances.get(from?.card), target = instances.get(to?.card);
    if (source && target) {
      links.push({source, target, label: flowPayload(source.card?.outputs?.[from.port]?.type ?? target.card?.inputs?.[to.port]?.type)});
    }
  }
  return {steps, links};
}

function position(steps: Step[], links: Link[], horizontal: boolean) {
  const graph = new Graph({multigraph: true});
  graph.setGraph({rankdir: horizontal ? "LR" : "TB", ranksep: horizontal ? 32 : 16,
    nodesep: 18, edgesep: 14, marginx: 12, marginy: 14});
  for (const step of steps) graph.setNode(step.key, {width: boxWidth, height: boxHeight});
  links.forEach((link, i) => graph.setEdge(link.source.key, link.target.key,
    {width: link.label.length * 13 + 16, height: 21, labelpos: "c"}, String(i)));
  layout(graph);
  const order: string[] = graphlib.alg.isAcyclic(graph) ? graphlib.alg.topsort(graph) : graph.nodes();
  return {boxes: steps.map(step => graph.node(step.key) as Box),
    wires: links.map((link, i) => graph.edge(link.source.key, link.target.key, String(i)) as Wire),
    order: order.map(key => steps[Number(key)]), width: graph.graph().width, height: graph.graph().height};
}

export default function DeckFlowDetail({deck, cards, evidence}: {deck: Json; cards: Json[]; evidence?: Json}) {
  const viewport = useRef<HTMLDivElement>(null);
  const [available, setAvailable] = useState(0);
  const uid = useId().replace(/:/g, "");
  useEffect(() => {
    const el = viewport.current;
    if (!el) return;
    const resize = new ResizeObserver(() => setAvailable(el.clientWidth));
    setAvailable(el.clientWidth);
    resize.observe(el);
    return () => resize.disconnect();
  }, []);
  const {steps, links} = useMemo(() => describe(deck, cards), [deck, cards]);
  const horizontal = steps.length === 2 && links.length === 1 && available >= 500;
  const chart = useMemo(() => position(steps, links, horizontal), [steps, links, horizontal]);
  const numbers = new Map(chart.order.map((step, index) => [step.key, index + 1]));
  return <div className="deck-flow">
    {deck.presentation?.summary && <p className="flow-author-summary"><b>組合說明</b>{deck.presentation.summary}</p>}
    <figure>
      <figcaption><h3>卡牌流程</h3><span>{steps.length} 張卡牌 · {links.length} 條接線</span></figcaption>
      <div ref={viewport} className="flow-canvas" tabIndex={0} role="region" aria-label="流程圖，範圍較大時可捲動">
        <svg width={chart.width} height={chart.height} role="img" aria-labelledby={uid+"-title "+uid+"-description"}>
          <title id={uid+"-title"}>{deck.name}的卡牌流程</title>
          <desc id={uid+"-description"}>{links.length ? links.map(link => `${link.source.title}將${link.label}交給${link.target.title}。`).join("") : "卡牌間沒有接線。"}</desc>
          <defs><marker id={uid+"-arrow"} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">
            <path d="M1 1 L7 4 L1 7" fill="none" stroke="#567393" strokeWidth="1.4"/>
          </marker></defs>
          {chart.wires.map((wire, i) => <g key={i} className="flow-wire">
            <polyline points={wire.points.map(p => p.x+","+p.y).join(" ")} markerEnd={`url(#${uid}-arrow)`}/>
            <rect x={wire.x-wire.width/2} y={wire.y-10.5} width={wire.width} height={21} rx="7"/>
            <text x={wire.x} y={wire.y+4}>{links[i].label}</text>
          </g>)}
          {steps.map((step, i) => {
            const box = chart.boxes[i];
            return <g key={step.key} className="flow-node" data-effect={step.card?.effect} transform={`translate(${box.x-box.width/2} ${box.y-box.height/2})`}>
              <rect className="flow-node-box" width={boxWidth} height={boxHeight} rx="10"/>
              <circle cx="21" cy="19" r="9"/><text className="flow-node-index" x="21" y="22.5">{numbers.get(step.key)}</text>
              <text className="flow-node-role" x="37" y="23">{flowEffect(step.card)}</text>
              <text className="flow-node-title" x="14" y="47">{step.title}</text>
            </g>;
          })}
        </svg>
      </div>
    </figure>
    {evidence?.authoring?.execution_equivalent === true && <p>與基底版本的執行條件相同。</p>}
    <h3>每張卡做什麼</h3>
    <ol className="flow-effects">{chart.order.map((step, i) => <li key={step.key}>
      <span className="flow-index" aria-hidden="true">{i+1}</span><div>
        <h4>{step.title}</h4><p>{cardExplanation(step.node, step.card)}</p>
        {(step.node.preset_ref || evidence?.authoring?.preset_refs?.[step.node.id]) && (()=>{const ref=step.node.preset_ref || evidence?.authoring?.preset_refs?.[step.node.id];return <p>卡牌樣板 {ref.id} · v{ref.version} · 固定快照</p>})()}
        {!step.node.preset_ref && !evidence?.authoring?.preset_refs?.[step.node.id] && step.node.preset && <p>內嵌範本快照：{typeof step.node.preset === "object" ? JSON.stringify(step.node.preset) : String(step.node.preset)}</p>}
        {typeof deck.presentation?.notes?.[step.node.id] === "string" && <p className="flow-note"><b>作者補充</b> {deck.presentation.notes[step.node.id]}</p>}
      </div>
    </li>)}</ol>
    <details className="flow-technical"><summary>技術資料與驗證紀錄</summary>
      <pre>{JSON.stringify({cards: deck.cards, connections: deck.connections, evidence}, null, 2)}</pre>
    </details>
  </div>;
}
