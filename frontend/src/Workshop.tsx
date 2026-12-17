import { useEffect, useRef, useState } from "react";
import {
  activationKey, awaitingRun, blueprints, cardPreset, cards, checkDeck, checkStage, compatibleDecks, compileBlueprint,
  encodeVersions, executeRun, latestDecks, listCards, loadSources, loadVersions, makeStage, newDraft, prepareRun, resumeRun, storageKey,
} from "./workshopSimulation";
import type { Activation, BlueprintId, CardId, CatalogEntry, Draft, Replay, Run, SavedDecks, SavedVersions, Source, Stage } from "./workshopSimulation";
import WorkshopCardLibrary from "./WorkshopCardLibrary";
import WorkshopCapabilities from "./WorkshopCapabilities";
import WorkshopResearch from "./WorkshopResearch";
import WorkshopOperations from "./WorkshopOperations";
import "./workshop.css";

type View = "workshop" | "control";
type StorageState = { versions: SavedVersions; warning: string; damaged: string | null };

function readStorage(): StorageState {
  let raw: string | null = null;
  try {
    raw = window.localStorage.getItem(storageKey);
    return { versions: loadVersions(raw), warning: "", damaged: null };
  } catch {
    return { versions: {}, damaged: raw, warning: raw === null ? "瀏覽器的本機儲存無法讀取。" :
      "本機的組合版本無法讀取。復原前會保留原始資料。" };
  }
}

function makeDrafts(saved: SavedDecks): Record<BlueprintId, Draft> {
  return {
    conditions: saved.conditions || newDraft(blueprints[0]),
    bubble: saved.bubble || newDraft(blueprints[1]),
    depth: saved.depth || newDraft(blueprints[2]),
  };
}

function matchesDraft(draft: Draft, saved: Draft | undefined) {
  return Boolean(saved && draft.name === saved.name && draft.notifyFrom === saved.notifyFrom && draft.stages.length === saved.stages.length &&
    draft.stages.every((stage, index) => {
      const previous = saved.stages[index];
      const entries = Object.entries(stage.values);
      const pinned = stage.preset;
      const samePreset = pinned ? pinned.id === previous.preset?.id && pinned.version === previous.preset?.version :
        !previous.preset;
      return samePreset && stage.card === previous.card && entries.length === Object.keys(previous.values).length &&
        entries.every(([key, value]) => previous.values[key] === value);
    }));
}

function StageProgress({ run }: { run: Run }) {
  const [page, setPage] = useState(0);
  const entries = run.steps.map((step, index) => ({ step, index })).filter(item => item.step);
  const pages = Math.max(1, Math.ceil(entries.length / 3));
  const currentPage = Math.min(page, pages - 1);
  if (!run.steps.length) return <p className="sw-secondary">啟動或開啟回放後，此處會顯示引擎回報的階段狀態。</p>;
  return <section className="sw-stages" aria-label="階段進度"><h3>階段進度</h3><ol className="sw-progress">
    {entries.slice(currentPage * 3, currentPage * 3 + 3).map(({ step, index }) => {
      if (!step) return null;
      const slot = run.template.slots[index];
      const card = run.deck.stages[index].card;
      const current = index === run.index;
      return <li key={slot.label} className={current ? "sw-current" : ""} aria-current={current ? "step" : undefined}>
        <details><summary><strong>{slot.label}</strong><span className={"sw-status " + step.state}>{step.label}</span>
          {step.at && <time>{step.at}</time>}</summary>
          {card && <p className="sw-secondary">{run.deck.stages[index].preset?.title ?? cards[card].title}</p>}
          <p>{step.detail}</p>
        </details>
      </li>;
    })}
  </ol>{pages > 1 && <div className="sw-pagination" aria-label="階段進度分頁">
    <button type="button" disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>上一頁</button>
    <span>{currentPage + 1} / {pages}</span>
    <button type="button" disabled={currentPage === pages - 1} onClick={() => setPage(currentPage + 1)}>下一頁</button>
  </div>}</section>;
}

function Results({ run }: { run: Run }) {
  const [page, setPage] = useState(0);
  const pages = Math.max(1, Math.ceil(run.receipts.length / 2));
  const currentPage = Math.min(page, pages - 1);
  return <section className="sw-results" aria-label="執行成果">
    <header>
      <h3>執行成果</h3>
      {run.remainingLots > 0 && <span className="sw-status waiting">仍納管 {run.remainingLots} 張</span>}
    </header>
    {run.receipts.length > 0
      ? <ol start={currentPage * 2 + 1}>{run.receipts.slice(currentPage * 2, currentPage * 2 + 2).map((receipt, index) => <li key={currentPage * 2 + index}>
        <time>{receipt.at}</time>
        <div><strong>{receipt.title}</strong><p>{receipt.detail}</p></div>
      </li>)}</ol>
      : <p className="sw-secondary">成果會在階段有輸出或略過時出現在這裡。</p>}
    {pages > 1 && <div className="sw-pagination" aria-label="執行成果分頁">
      <button type="button" disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>上一頁</button>
      <span>{currentPage + 1} / {pages} · 共 {run.receipts.length} 筆</span>
      <button type="button" disabled={currentPage === pages - 1} onClick={() => setPage(currentPage + 1)}>下一頁</button>
    </div>}
  </section>;
}

export default function Workshop() {
  const [storage, setStorage] = useState(readStorage);
  const [drafts, setDrafts] = useState(() => makeDrafts(latestDecks(storage.versions)));
  const [selectedVersion, setSelectedVersion] = useState<Partial<Record<BlueprintId, number>>>({});
  const [active, setActive] = useState<SavedDecks>({});
  const [activation, setActivation] = useState<Activation | null>(null);
  const [resumeId, setResumeId] = useState("");
  const [planId, setPlanId] = useState("");
  const [checking, setChecking] = useState(false);
  const [catalog, setCatalog] = useState<CatalogEntry[]>([]);
  const [catalogIssue, setCatalogIssue] = useState("");
  const [catalogReload, setCatalogReload] = useState(0);
  const [selected, setSelected] = useState<BlueprintId>("conditions");
  const [editStage, setEditStage] = useState(0);
  const [view, setView] = useState<View>("workshop");
  const [replay, setReplay] = useState<Replay | null>(null);
  const [cursor, setCursor] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [loading, setLoading] = useState(false);
  const [sources, setSources] = useState<Source[]>([]);
  const [sourceId, setSourceId] = useState("synthetic");
  const [sourceError, setSourceError] = useState("");
  const [sourceRetry, setSourceRetry] = useState(0);
  const [checked, setChecked] = useState(false);
  const [notice, setNotice] = useState("");
  const configHeading = useRef<HTMLHeadingElement>(null);
  const engineHeading = useRef<HTMLSpanElement>(null);
  const template = blueprints.find(item => item.id === selected)!;
  const draft = drafts[selected];
  const currentDecks = latestDecks(storage.versions);
  const history = storage.versions[selected] ?? [];
  const latest = currentDecks[selected];
  const saved = history.find(item => item.version === selectedVersion[selected]) ?? latest;
  const isSaved = matchesDraft(draft, saved);
  const isActive = Boolean(active[selected] && active[selected]?.version === saved?.version);
  const frame = replay?.frames[cursor];
  const finished = Boolean(replay && cursor === replay.frames.length - 1);
  const flight = Boolean(loading || replay && !finished);
  const source = sources.find(item => item.id === sourceId);
  const ready = Boolean(source?.available && source.blueprints.some(key => active[key]));
  const unavailableUnits = source ? blueprints.filter(item => active[item.id] && !source.blueprints.includes(item.id)) : [];
  const count = Object.keys(active).length;
  const slot = template.slots[editStage];
  const stage = draft.stages[editStage];
  const selectedCard = stage.card && cards[stage.card];
  const compatibleCards = catalog.filter(item => slot.choices.includes(item.base));
  const pinnedCardValue = stage.preset ? "preset:" + stage.preset.id + ":" + stage.preset.version : "";
  const versionAvailable = compatibleCards.some(item => item.id === stage.preset?.id && item.version === stage.preset?.version);
  const issue = checkDeck(template, draft);
  const showIssue = checked ? checkStage(slot, stage) : "";
  const runs = frame?.runs ?? blueprints.flatMap(item => {
    const deck = active[item.id];
    return deck ? [awaitingRun(item, deck)] : [];
  });
  const [focusRun, setFocusRun] = useState<BlueprintId>("conditions");
  const run = runs.find(item => item.template.id === focusRun) ?? runs[0];

  useEffect(() => {
    const selector = ".sw-card-library, .sw-research, .sw-operations";
    function onToggle(event: Event) {
      const panel = event.target;
      if (!(panel instanceof HTMLDetailsElement) || !panel.matches(selector) || !panel.open) return;
      document.querySelectorAll<HTMLDetailsElement>(selector).forEach(other => {
        if (other !== panel) other.open = false;
      });
    }
    function onKeyDown(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      const panel = document.querySelector<HTMLDetailsElement>(".sw-card-library[open], .sw-research[open], .sw-operations[open]");
      if (!panel) return;
      panel.open = false;
      panel.querySelector<HTMLElement>(":scope > summary")?.focus();
    }
    document.addEventListener("toggle", onToggle, true);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("toggle", onToggle, true);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  useEffect(() => {
    if (!playing || !replay || finished) return;
    const timer = window.setTimeout(() => setCursor(index => Math.min(index + 1, replay.frames.length - 1)), 1100);
    return () => window.clearTimeout(timer);
  }, [playing, replay, cursor, finished]);

  useEffect(() => {
    const request = new AbortController();
    setSourceError("");
    loadSources(request.signal).then(setSources, error => {
      if (!request.signal.aborted) setSourceError(error instanceof Error ? error.message : "無法連線至本機引擎。");
    });
    return () => request.abort();
  }, [sourceRetry]);

  useEffect(() => {
    const controller = new AbortController();
    setCatalogIssue("");
    void listCards(controller.signal).then(setCatalog, error => {
      if (!controller.signal.aborted) setCatalogIssue(error instanceof Error ? error.message : "本機卡庫無法讀取。");
    });
    return () => controller.abort();
  }, [catalogReload]);

  useEffect(() => {
    const controller = new AbortController();
    try {
      const id = window.localStorage.getItem(activationKey);
      if (id) {
        setResumeId(id);
        setLoading(true);
        void resumeRun(id, controller.signal).then(item => {
          if (!controller.signal.aborted) showActivation(item);
        }, error => {
          if (!controller.signal.aborted) {
            setView("control");
            setNotice(error instanceof Error ? error.message : "無法讀回上次的紙上執行。");
          }
        }).finally(() => {
          if (!controller.signal.aborted) setLoading(false);
        });
      }
    } catch {
      setNotice("無法讀取此瀏覽器保存的啟用識別。");
    }
    return () => controller.abort();
  }, []);

  function showActivation(item: Activation) {
    const remembered = remember(item);
    setActive(item.request.decks);
    setSourceId(item.source);
    setReplay(item.replay ?? null);
    setCursor(item.replay ? item.replay.frames.length - 1 : 0);
    setView("control");
    setPlaying(false);
    const message = item.replay ? "已從本機引擎讀回上次的紙上成果。" : "已讀回待執行的紙上啟用紀錄。";
    setNotice(message + (remembered ? "" : "此視窗無法保存接回識別。"));
  }

  async function reattach() {
    setLoading(true);
    try {
      showActivation(await resumeRun(resumeId.trim(), new AbortController().signal));
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "無法連線至本機引擎。");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (view === "control") engineHeading.current?.focus();
  }, [view]);

  function chooseBlueprint(id: BlueprintId) {
    setSelected(id);
    setPlanId("");
    setEditStage(0);
    setChecked(false);
    setNotice("");
  }

  function edit(change: Partial<Draft>) {
    setPlanId("");
    setDrafts(previous => ({ ...previous, [selected]: { ...previous[selected], ...change } }));
    setChecked(false);
    setNotice("");
  }

  function setStage(value: Stage) {
    const stages = draft.stages.map((item, index) => index === editStage ? value : item);
    edit({ stages, ...(slot.optional && !value.card ? { notifyFrom: undefined } : {}) });
  }

  function pickCard(value: string) {
    const item = compatibleCards.find(card => "preset:" + card.id + ":" + card.version === value);
    if (item) {
      setStage({ card: item.base, values: { ...item.values }, preset: cardPreset(item) });
    } else if (!value.startsWith("preset:")) {
      setStage(makeStage((value || null) as CardId | null));
    }
  }

  function check() {
    setChecked(true);
    if (issue) {
      const first = template.slots.findIndex((item, index) => checkStage(item, draft.stages[index]));
      if (first >= 0) setEditStage(first);
      setNotice(issue);
      return false;
    }
    setNotice("檢查通過，所有必填階段都已接上。");
    return true;
  }

  function save() {
    if (!check()) return;
    if (isSaved) {
      setNotice("目前的設定已儲存為 v" + saved?.version + "。");
      return;
    }
    if (storage.warning) {
      setNotice("本機存檔無法讀取，這次的設定仍在工坊。");
      return;
    }
    try {
      const original = loadVersions(window.localStorage.getItem(storageKey));
      const existing = original[selected] ?? [];
      const frozen = { ...draft, name: draft.name.trim(), version: (existing[existing.length - 1]?.version ?? 0) + 1 };
      const versions = { ...original, [selected]: [...existing, frozen] };
      window.localStorage.setItem(storageKey, encodeVersions(versions));
      setStorage({ versions, warning: "", damaged: null });
      setSelectedVersion(previous => ({ ...previous, [selected]: frozen.version }));
      setDrafts(previous => ({ ...previous, [selected]: frozen }));
      setNotice("已儲存 v" + frozen.version + "。可以啟用這個版本。");
    } catch {
      setNotice("無法安全寫入本機儲存。這次編輯仍保留在工坊。若是存檔損毀，請重開工坊使用復原入口。");
    }
  }

  function recoverStorage() {
    if (storage.damaged === null) return;
    try {
      if (window.localStorage.getItem(storageKey) !== storage.damaged) {
        setStorage(readStorage());
        setNotice("存檔已在另一個分頁更新。請核對目前版本後再儲存。");
        return;
      }
      const backup = "steamer.workshop.recovery." + crypto.randomUUID();
      window.localStorage.setItem(backup, storage.damaged);
      window.localStorage.setItem(storageKey, encodeVersions({}));
      setStorage({ versions: {}, warning: "", damaged: null });
      setNotice("已保留損毀存檔並開啟新的版本目錄。當前草稿可繼續儲存。備份識別 " + backup);
    } catch {
      setNotice("無法保留損毀存檔。請先下載原始資料。");
    }
  }

  function chooseVersion(version: string) {
    const deck = history.find(item => String(item.version) === version);
    if (!deck) return;
    setSelectedVersion(previous => ({ ...previous, [selected]: deck.version }));
    setDrafts(previous => ({ ...previous, [selected]: deck }));
    setPlanId("");
    setChecked(false);
    setNotice("");
  }

  function remember(item: Activation) {
    setActivation(item);
    setResumeId(item.activationId);
    try {
      window.localStorage.setItem(activationKey, item.activationId);
      return true;
    } catch {
      return false;
    }
  }

  async function checkPlan() {
    if (!check()) return;
    setChecking(true);
    try {
      const candidate = isSaved && saved ? saved : { ...draft, version: (latest?.version ?? 0) + 1 };
      setPlanId(await compileBlueprint(selected, candidate));
      setNotice("本機引擎編譯通過。");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "本機引擎無法編譯。");
    } finally {
      setChecking(false);
    }
  }

  async function activate() {
    if (!saved || !isSaved || issue || flight) return;
    const next = { ...active, [selected]: saved };
    const target = source?.available && source.blueprints.includes(selected)
      ? source : sources.find(item => item.id === "synthetic" && item.available);
    if (!target) {
      setNotice("請先連上本機引擎，再啟用已存版本。");
      return;
    }
    setLoading(true);
    try {
      const item = await prepareRun(target, next);
      const remembered = remember(item);
      setActive(next);
      setSourceId(target.id);
      setFocusRun(selected);
      setView("control");
      setReplay(null);
      setPlaying(false);
      setNotice("引擎已啟用「" + saved.name + "」v" + saved.version + "。" +
        (remembered ? "選擇資料來源後即可回放。" : "此瀏覽器無法保存接回識別。"));
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "本機引擎無法啟用。");
    } finally {
      setLoading(false);
    }
  }

  async function start(autoplay: boolean) {
    if (!source || !ready || flight) return;
    setLoading(true);
    setPlaying(false);
    setNotice("正在請本機引擎讀取錄檔並執行紙上回放…");
    try {
      const compatible = compatibleDecks(source, active);
      const prior = activation?.status === "waiting" && activation.source === source.id &&
        blueprints.every(item => {
          const candidate = compatible[item.id], frozen = activation.request.decks[item.id];
          return candidate ? frozen?.version === candidate.version && matchesDraft(candidate, frozen) : !frozen;
        })
        ? activation : null;
      const pending = prior ?? await prepareRun(source, active);
      const remembered = remember(pending);
      const completed = await executeRun(pending);
      if (!completed.replay) throw new Error("尚未收到引擎的完整回報。");
      setActivation(completed);
      setCursor(0);
      setReplay(completed.replay);
      setPlaying(autoplay);
      setNotice("引擎已回報 " + completed.replay.framesSeen + " 個已處理事件。" +
        (remembered ? "" : "此瀏覽器無法保存接回識別。"));
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "本機引擎無法取得回放。");
    } finally {
      setLoading(false);
    }
  }

  function move(delta: number) {
    setPlaying(false);
    if (replay) setCursor(index => Math.max(0, Math.min(index + delta, replay.frames.length - 1)));
  }

  return <main className="sw-shell">
    <header className="sw-hero">
      <div>
        <h1>發明工坊</h1>
        <p>{view === "workshop" ? "選一張藍圖，接好每個階段，再儲存要啟用的版本。" :
          "查看已啟用單元正在等待的條件，以及每一步的執行成果。"}</p>
      </div>
      <nav aria-label="發明工坊導覽" className="sw-tabs">
        <button type="button" aria-current={view === "workshop" ? "page" : undefined}
          onClick={() => { setView("workshop"); setNotice(""); }}>組牌工作檯</button>
        <button type="button" aria-current={view === "control" ? "page" : undefined}
          onClick={() => { setView("control"); setNotice(""); }}>指揮台 <span>{count}</span></button>
      </nav>
    </header>
    {storage.warning && <div className="sw-warning">
      <p>{storage.warning}</p>
      {storage.damaged !== null && <div className="sw-actions">
        <a download="steamer-workshop-original.json" href={"data:application/octet-stream," + encodeURIComponent(storage.damaged)}>下載原始存檔</a>
        <button type="button" onClick={recoverStorage}>保留原件並開啟新目錄</button>
      </div>}
    </div>}
    <p className="sw-message" role="status" aria-atomic="true">{notice}</p>
    {view === "workshop" ? <div className="sw-workspace">
      <aside className="sw-panel sw-shelf" aria-label="三張本機模擬藍圖">
        <h2>藍圖</h2>
        {blueprints.map(item => <button key={item.id} type="button" aria-pressed={item.id === selected}
          onClick={() => chooseBlueprint(item.id)}>
          <strong>{item.title}</strong>
          <span>{currentDecks[item.id] ? "已存 v" + currentDecks[item.id]?.version : "內建範本"}
            {active[item.id] && " · 已啟用 v" + active[item.id]?.version}</span>
        </button>)}
        <WorkshopCardLibrary cards={catalog} issue={catalogIssue} onReload={() => setCatalogReload(value => value + 1)}
          onSaved={item => setCatalog(previous => [...previous.filter(card => card.id !== item.id || card.version !== item.version), item])} />
        <WorkshopCapabilities />
      </aside>
      <section aria-labelledby="sw-blueprint" className="sw-panel sw-blueprint">
        <header>
          <div><h2 id="sw-blueprint">{template.title}</h2><p>{template.description}</p></div>
          <span className={"sw-status " + (isSaved ? "done" : "waiting")}>
            {isSaved ? "已存 v" + saved?.version : saved ? "有未儲存變更" : "待儲存"}
          </span>
        </header>
        <ol className="sw-board" aria-label="組合階段">
          {template.slots.map((item, index) => {
            const configured = draft.stages[index];
            const card = configured.card && cards[configured.card];
            return <li key={item.label}>
              <button type="button" aria-pressed={editStage === index} onClick={() => {
                setEditStage(index);
                if (window.matchMedia("(max-width: 610px)").matches) configHeading.current?.focus();
              }}>
                <span className="sw-stage-top"><span>{item.label}</span><span>{card ? card.kind : item.optional ? "選配" : "欠缺卡牌"}</span></span>
                <strong>{configured.preset?.title ?? (card ? card.title : item.optional ? "加入成果通知" : "選擇階段卡牌")}</strong>
                <span className="sw-wire"><span>{item.input}</span><span aria-hidden="true">→</span><span>{item.output}</span></span>
              </button>
            </li>;
          })}
        </ol>
        <p className="sw-board-footer">{template.account} · 各藍圖使用獨立的紙上帳本。</p>
      </section>
      <section aria-labelledby="sw-config" className="sw-panel sw-config">
        <h2 id="sw-config" ref={configHeading} tabIndex={-1}>設定 · {slot.label}</h2>
        <a download="steamer-workshop-v2.json" href={`data:application/json;charset=utf-8,${encodeURIComponent(encodeVersions(storage.versions))}`}>
          匯出已保存的組合歷史
        </a>
        {history.length > 1 && <>
          <label htmlFor="sw-version">讀回版本</label>
          <select id="sw-version" value={saved?.version ?? ""} onChange={event => chooseVersion(event.target.value)}>
            {history.map(item => <option key={item.version} value={item.version}>v{item.version} · {item.name}</option>)}
          </select>
        </>}
        <label htmlFor="sw-name">組合名稱</label>
        <input id="sw-name" maxLength={42} value={draft.name} onChange={event => edit({ name: event.target.value })} />
        <label htmlFor="sw-card">階段卡牌</label>
        <select id="sw-card" value={pinnedCardValue || stage.card || ""} onChange={event => pickCard(event.target.value)}>
          <option value="">{slot.optional ? "略過這個階段" : "選擇相容卡牌"}</option>
          {slot.choices.map(id => <option key={id} value={id}>{cards[id].title}</option>)}
          {compatibleCards.map(item => <option key={item.id + ":" + item.version} value={"preset:" + item.id + ":" + item.version}>
            {item.title} · v{item.version}
          </option>)}
          {stage.preset && !versionAvailable && <option value={pinnedCardValue}>{stage.preset.title} · v{stage.preset.version}</option>}
        </select>
        {selected === "conditions" && stage.card === "journal" && <>
          <label htmlFor="sw-notify">通知來源</label>
          <select id="sw-notify" value={draft.notifyFrom ?? "entry"}
            onChange={event => edit({ notifyFrom: event.target.value === "pool" ? "pool" : undefined })}>
            <option value="entry">條件單成果</option>
            <option value="pool">股池就緒，同時供條件單使用</option>
          </select>
        </>}
        {selectedCard && selectedCard.fields.map(item => <div key={item.key} className="sw-field">
          <label htmlFor={"sw-" + item.key}>{item.label}</label>
          <input id={"sw-" + item.key} type="number" min={item.min} max={item.max} step={item.step}
            value={stage.values[item.key] ?? ""} onChange={event =>
              setStage({ ...stage, values: { ...stage.values, [item.key]: event.target.value } })} />
        </div>)}
        {showIssue && <p className="sw-warning">{showIssue}</p>}
        <div className="sw-actions">
          <button type="button" disabled={checking || loading} onClick={() => void checkPlan()}>檢查組合</button>
          <button type="button" onClick={save}>儲存版本</button>
        </div>
        {planId && <p className="sw-secondary">計畫識別 <code>{planId}</code></p>}
        <button type="button" className="sw-primary" disabled={!isSaved || Boolean(issue) || isActive || flight} onClick={() => void activate()}>
          {isActive ? "已啟用此版本" : "啟用已存版本"}
        </button>
        {saved && <WorkshopResearch key={selected} blueprint={selected} deck={saved} sources={sources} />}
        <p className="sw-secondary">{flight ? "這輪模擬結束後可啟用其他版本。" :
          isActive ? "到指揮台啟動模擬或查看進度。" :
          !isSaved ? "先儲存目前設定，才能啟用。" : "啟用後，在指揮台啟動這一輪模擬。"}</p>
      </section>
    </div> : <section className="sw-panel sw-control" aria-label="指揮台">
      <details className="sw-evidence">
        <summary>跨視窗接回</summary>
        <div className="sw-actions">
          <label htmlFor="sw-run-id">執行識別</label>
          <input id="sw-run-id" value={resumeId} maxLength={32} onChange={event => setResumeId(event.target.value)} />
          <button type="button" disabled={loading || resumeId.trim().length !== 32} onClick={() => void reattach()}>從本機引擎讀回</button>
        </div>
      </details>
      <div className="sw-source">
        <label htmlFor="sw-source">回放資料來源</label>
        <select id="sw-source" value={sourceId} disabled={flight || !sources.length}
          onChange={event => { setSourceId(event.target.value); setNotice(""); }}>
          {sources.map(item => <option key={item.id} value={item.id} disabled={!item.available}>
            {item.title}{item.available ? "" : "（未配置）"}
          </option>)}
        </select>
        {sourceError && <div className="sw-actions"><p className="sw-warning">{sourceError}</p>
          <button type="button" onClick={() => setSourceRetry(value => value + 1)}>重讀來源</button></div>}
        {source && count > 0 && !ready &&
          <p className="sw-secondary">這個錄檔需要先啟用「{blueprints.filter(item => source.blueprints.includes(item.id)).map(item => item.title).join("、")}」。</p>}
        {unavailableUnits.length > 0 && <p className="sw-secondary">此來源略過：{unavailableUnits.map(item => item.title).join("、")}。</p>}
      </div>
      <header className="sw-clock">
        <div><span ref={engineHeading} tabIndex={-1} className="sw-secondary">台北 · 引擎事件時鐘</span><div><time>{frame?.at ?? "—"}</time>
          <span className={"sw-status " + (finished ? "done" : "waiting")}>
            {loading ? "引擎執行中" : finished ? "本輪結束" : replay ? playing ? "播放引擎回報" : "逐步回看" : "引擎待啟動"}
          </span></div>
          <p className="sw-secondary">{frame?.event ?? "依所選來源執行紙上回放。"}</p>
        </div>
        <div className="sw-actions">
          {!flight && <>
            <button type="button" className="sw-primary" disabled={!ready} onClick={() => void start(true)}>
              {replay ? "重新執行回放" : "啟動模擬引擎"}
            </button>
            <button type="button" disabled={!ready} onClick={() => void start(false)}>開啟手動回放</button>
          </>}
          {replay && !loading && <>
            <button type="button" disabled={cursor === 0} onClick={() => move(-1)}>上一個事件</button>
            {!finished && <>
              <button type="button" onClick={() => setPlaying(value => !value)}>{playing ? "暫停時鐘" : "繼續播放"}</button>
              <button type="button" onClick={() => move(1)}>下一個事件</button>
              <button type="button" onClick={() => move(replay.frames.length)}>跳至成果</button>
            </>}
          </>}
        </div>
      </header>
      {replay && <details className="sw-evidence" key={replay.replayId}>
        <summary>{replay.source.title} · {replay.framesSeen} 個引擎事件 · 第 {cursor + 1}／{replay.frames.length} 筆回報</summary>
        <p>{replay.source.description}</p>
        <p>{Object.entries(replay.source.counts).map(([label, value]) => label + " " + value).join(" · ")}</p>
        <p>來源 SHA-256 <code>{replay.source.sourceHash}</code></p>
        <p>回放識別 <code>{replay.replayId}</code></p>
        {activation && <p>執行識別 <code>{activation.activationId}</code> · 引擎已保存回報</p>}
      </details>}
      {runs.length > 0 ? <>
        <div className="sw-unit-picker" role="group" aria-label="已啟用單元">
          {runs.map(item => <button key={item.template.id} type="button" aria-pressed={run?.template.id === item.template.id}
            onClick={() => setFocusRun(item.template.id)}>
            <strong>{item.deck.name}</strong>
            <span>v{item.deck.version} · {!frame ? "待引擎啟動" : item.index < item.steps.length ?
              item.template.slots[item.index].label : item.lastOutcome === "skipped" ? "已結束 · 有略過階段" : "已完成"}</span>
          </button>)}
        </div>
        {run && <>
          <div className="sw-inspect">
            <header><h2>{run.deck.name}</h2><p className="sw-secondary">{run.template.account} · v{run.deck.version}</p></header>
            <StageProgress key={"stages-" + run.template.id} run={run} />
            <Results key={"results-" + run.template.id} run={run} />
            <WorkshopOperations item={activation} run={run} latest={!frame || finished} onChange={setActivation} />
          </div>
        </>}
      </> : <div className="sw-empty">
        <p>目前沒有已啟用組合。</p>
        <button type="button" className="sw-primary" onClick={() => setView("workshop")}>回工坊選藍圖</button>
      </div>}
    </section>}
  </main>;
}
