import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {readFileSync, writeFileSync} from "node:fs";
import {join, resolve} from "node:path";
import {chromium} from "playwright-core";

const candidate = process.env.STEAMER_V4_TEST_CANDIDATE;
const data = process.env.STEAMER_V4_TEST_DATA;
assert.ok(candidate && data, "Pass the candidate and a fresh, isolated data directory");
assert.notEqual(resolve(data).toLowerCase(), resolve(candidate).toLowerCase());
const base = "http://127.0.0.1:8040";
const health = await fetch(base + "/api/offline/workshop/v4/health").then(response => response.json());
assert.equal(health.service, "steamer-workshop-v4");
assert.equal(resolve(health.data_directory).toLowerCase(), resolve(data).toLowerCase());
const artifact = name => join(data, name);
const example = name => join(candidate, "examples", "offline", `workshop-v4-${name}.json`);
const credential = artifact("test-author.credential");
const python = join(candidate, "python", "python.exe");

function invoke(module, args, expected = 0) {
  const result = spawnSync(python, ["-B", "-m", `steamer_card_engine.${module}`, "--port", "8040", ...args],
    {cwd: candidate, encoding: "utf8", windowsHide: true, timeout: 15000});
  assert.equal(result.status, expected, `${args[0]}: ${result.stderr || result.stdout}`);
  return JSON.parse(result.stdout);
}

function cli(args, expected = 0) {
  return invoke("workshop_v4_cli", ["--credential", credential, ...args], expected);
}

async function review(page, title) {
  await page.getByRole("button", {name: "重新讀取", exact: true}).click();
  await page.getByRole("listitem").filter({hasText: title}).filter({hasText: "pending"})
    .getByRole("button", {name: "檢視內容"}).click();
  await page.getByRole("checkbox", {name: "我已核對動作、目標、完整內容與摘要"}).check();
  await page.getByRole("button", {name: "核准", exact: true}).click();
  await page.getByRole("status").filter({hasText: "已送出核准並讀回狀態"}).waitFor();
}

async function deckVisible(page, title) {
  const query = page.getByLabel("搜尋策略組合");
  await query.fill(title);
  await page.getByRole("button", {name: new RegExp(title)}).first().waitFor();
}

async function changeStage(page, stage) {
  await page.evaluate(value => { window.location.hash = value; }, stage);
}

async function authorWorkspace(page) {
  await page.getByRole("button", {name: "作者工坊", exact: true}).click();
  await page.getByRole("heading", {name: "作者連線與授權"}).waitFor();
}

async function closeDialog(page) {
  await page.getByRole("button", {name: "關閉視窗", exact: true}).click();
  await page.getByRole("dialog").waitFor({state: "detached"});
}

const browser = await chromium.launchPersistentContext(artifact("edge-test-profile"), {
  executablePath: process.env.STEAMER_TEST_EDGE || "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  headless: true, viewport: {width: 1280, height: 900}, downloadsPath: data,
});
const endpoint = process.env.STEAMER_V4_TEST_CDP;
const native = endpoint ? await chromium.connectOverCDP(endpoint) : null;
try {
  const errors = [];
  const web = browser.pages()[0];
  web.on("pageerror", error => errors.push(error.message));
  if (!native) await web.route("**/*.webp", route => route.abort());
  await web.goto(base + "/#v3");
  const desktop = native?.contexts().flatMap(context => context.pages()).find(page => /tauri\.localhost/.test(page.url()));
  if (native) assert.ok(desktop, "Expected the actual Tauri WebView");
  const page = desktop || web;
  if (desktop) desktop.on("pageerror", error => errors.push(error.message));
  await authorWorkspace(page);
  await page.getByLabel("作者連線名稱").fill("隔離驗收作者");
  await page.getByRole("button", {name: "建立連線"}).click();
  const secret = page.getByRole("region", {name: "一次性憑證"});
  await secret.waitFor();
  writeFileSync(credential, (await secret.locator("pre").textContent()).trim(), {flag: "wx"});
  await secret.getByRole("button", {name: "關閉並清除"}).click();
  await secret.waitFor({state: "detached"});

  const descriptor = cli(["describe"]);
  assert.equal(descriptor.protocol, 4);
  assert.equal(descriptor.scope, "author");
  const workspace = descriptor.workspace_id;
  assert.equal(cli(["lookup", "--kind", "card", "--id", "volume"]).fields.find(field => field.key === "quantity").unit, "張");
  const draft = JSON.parse(readFileSync(example("volume"), "utf8"));
  const denial = cli(["publish", "--workspace", workspace, "--id", "unapproved"], 1);
  assert.equal(denial.code, "UNKNOWN_REQUEST");
  cli(["request", "--workspace", workspace, "--id", "preset-smoke", "--action", "preset", "--input", example("volume-preset")]);
  await review(page, "價量進場參數");
  cli(["publish", "--workspace", workspace, "--id", "preset-smoke"]);

  draft.cards[1].preset_ref = {id: "volume-entry", version: 1};
  draft.cards[1].values = {};
  // Presentation is arbitrary text, with actual rules still derived from the compiled card.
  draft.presentation.notes.entry = "作者補充說明，實際條件以引擎的設定為準。";
  const draftFile = artifact("draft.json");
  writeFileSync(draftFile, JSON.stringify(draft));
  const compiled = cli(["compile", "--input", draftFile]);
  const proof = cli(["dry-run", "--input", draftFile]);
  assert.equal(compiled.execution_fingerprint, proof.execution_fingerprint);
  assert.ok(proof.result.orders > 0 && proof.result.filled_lots > 0);
  cli(["request", "--workspace", workspace, "--id", "deck-smoke", "--action", "deck", "--input", draftFile, "--evidence-id", proof.evidence_id]);
  assert.equal(cli(["publish", "--workspace", workspace, "--id", "deck-smoke"], 1).code, "APPROVAL_REQUIRED");
  await review(page, draft.name);
  const receipt = cli(["publish", "--workspace", workspace, "--id", "deck-smoke"]);
  assert.deepEqual(cli(["publish", "--workspace", workspace, "--id", "deck-smoke"]), receipt);
  await closeDialog(page);
  await deckVisible(web, draft.name);
  if (desktop) await deckVisible(desktop, draft.name);
  const query = page.getByLabel("搜尋策略組合");
  await query.fill(draft.name);
  await page.getByRole("button", {name: new RegExp(draft.name)}).first().click();
  if (!desktop) await page.locator(".edition-photo[hidden]").waitFor({state: "attached"});
  await page.getByRole("button", {name: "查看接線與效果"}).click();
  await page.getByText("卡牌樣板 volume-entry · v1 · 固定快照", {exact: true}).waitFor();
  await page.getByText(/至少 3 張時/).first().waitFor();
  await closeDialog(page);

  await changeStage(page, "#v3/settings");
  await page.getByRole("heading", {name: "批次設定", exact: true}).waitFor();
  await page.locator("label").filter({hasText: /^資料來源/}).locator("select").selectOption("synthetic");
  await page.getByRole("button", {name: "匯入作者建議", exact: true}).click();
  await page.getByRole("heading", {name: "匯入作者建議"}).waitFor();
  await page.getByLabel("選擇建議 JSON").setInputFiles(example("suggestion"));
  await page.getByRole("button", {name: "預覽建議差異"}).click();
  await page.getByRole("button", {name: "採用至目前草稿"}).click();
  await page.getByRole("button", {name: "保存設定", exact: true}).click();
  await page.getByRole("button", {name: "預檢已保存設定"}).click();
  await page.getByRole("button", {name: "啟動紙上執行"}).click();
  await page.getByText("目前執行", {exact: true}).waitFor();
  const runId = await page.locator(".rd-run-identity strong").textContent();
  const readRun = () => invoke("workshop_v3_cli", ["--data-dir", data, "--role", "operator", "run", "--id", runId]);
  const initial = readRun();
  assert.equal(initial.state.status, "running");

  await changeStage(page, "#v3");
  await authorWorkspace(page);
  draft.version = 2;
  draft.name = "價量條件紙上買入新版";
  draft.presentation.notes.entry = "新版補充文字";
  writeFileSync(draftFile, JSON.stringify(draft));
  cli(["request", "--workspace", workspace, "--id", "deck-new-text", "--action", "deck", "--input", draftFile, "--evidence-id", proof.evidence_id, "--base-version", "1"]);
  await review(page, draft.name);
  cli(["publish", "--workspace", workspace, "--id", "deck-new-text"]);
  const readback = cli(["lookup", "--kind", "deck", "--id", draft.id, "--version", "2"]);
  assert.equal(readback.evidence.authoring.execution_equivalent, true);
  assert.deepEqual(readRun(), initial);
  await closeDialog(page);
  await deckVisible(web, draft.name);
  if (desktop) await deckVisible(desktop, draft.name);

  await changeStage(page, "#v3/run");
  await page.getByLabel("每格間隔").selectOption("250");
  await page.getByRole("button", {name: "播放回放"}).click();
  await page.locator(".rd-run-identity small").filter({hasText: "已完成"}).waitFor({timeout: 15000});
  const final = readRun();
  const fills = Object.values(final.state.ledger.orders).reduce((sum, order) => sum + order.filled_lots, 0);
  assert.ok(fills > 0);
  assert.equal(final.state.brokerMutations, 0);
  assert.deepEqual(errors, []);
  await web.setViewportSize({width: 390, height: 840});
  await changeStage(web, "#v3");
  await authorWorkspace(web);
  assert.equal(await web.evaluate(() => document.documentElement.scrollWidth), 390);
  const result = {workspace, initialVersion: receipt.target.version, newVersion: readback.deck.version,
    run: runId, frames: final.state.cursor, fills, brokerMutations: final.state.brokerMutations,
    triggeredNodes: proof.result.triggered_nodes, host: desktop ? "Tauri + Edge" : "Edge",
    coverFallbackExercised: !desktop, narrowWidth: 390};
  writeFileSync(artifact("browser-receipt.json"), JSON.stringify(result, null, 2));
  console.log(JSON.stringify(result));
} finally {
  await browser.close();
  if (native) await native.close();
}
