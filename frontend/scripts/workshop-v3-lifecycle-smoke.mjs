import assert from "node:assert/strict";
import { execFileSync, spawn, spawnSync } from "node:child_process";
import { constants, copyFileSync, mkdirSync, readFileSync } from "node:fs";
import { isAbsolute, join } from "node:path";
import { performance } from "node:perf_hooks";
import { setTimeout as delay } from "node:timers/promises";
import { chromium } from "playwright-core";

const candidate = process.env.STEAMER_V3_PACKAGE;
const testRoot = process.env.STEAMER_V3_LIFECYCLE_DATA;
assert.ok(candidate && testRoot && isAbsolute(candidate) && isAbsolute(testRoot));
const executable = join(candidate, "steamer-workbench.exe");
const python = join(candidate, "python", "python.exe");
const data = join(testRoot, "engine");
const backup = join(testRoot, "snapshot.sqlite3");
const restore = join(testRoot, "restored");
const cdp = "http://127.0.0.1:19132";
const base = "http://127.0.0.1:8000";
const api = base + "/api/offline/workshop/v3";
mkdirSync(testRoot);

async function reachable(url) {
  try { await fetch(url, { signal: AbortSignal.timeout(300) }); return true; }
  catch { return false; }
}

async function until(observe) {
  for (let attempt = 0; attempt < 40; attempt++) {
    if (await observe()) return;
    await delay(200);
  }
  throw new Error("Timed out waiting for the local application");
}

function command(root, action, { role = "operator", args = [], body, status = 0 } = {}) {
  const result = spawnSync(python, ["-B", "-m", "steamer_card_engine.workshop_v3_cli", "--port", "8000",
    "--data-dir", root, "--role", role, action, ...args],
    { cwd: candidate, input: body === undefined ? "" : JSON.stringify(body), encoding: "utf8", timeout: 8000 });
  assert.equal(result.status, status, result.stderr || result.stdout);
  return JSON.parse(result.stdout);
}

async function open(root) {
  const start = performance.now();
  const app = spawn(executable, [], {
    cwd: candidate, stdio: "ignore", env: {
      ...process.env, STEAMER_V3_DATA: root, WEBVIEW2_USER_DATA_FOLDER: join(root, "webview"),
      WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: "--remote-debugging-port=19132",
    },
  });
  await until(async () => (await reachable(cdp + "/json/version")) && (await reachable(base + "/api/health")));
  const session = await fetch(api + "/session", {
    method: "POST", body: "{}", headers: { Origin: base, "Content-Type": "application/json" },
  });
  assert.ok(session.ok);
  const readback = await session.json();
  assert.ok(readback.token === readFileSync(join(root, "operator.token"), "ascii").trim(),
    "The window must attach to the requested local data directory");
  const browser = await chromium.connectOverCDP(cdp);
  let page;
  await until(() => {
    page = browser.contexts()[0]?.pages().find(tab => tab.url().includes("tauri.localhost"));
    return Boolean(page);
  });
  await page.getByRole("heading", { name: "組合目錄" }).waitFor({ timeout: 8000 });
  await page.getByRole("button", { name: "加入實例" }).first().waitFor({ timeout: 8000 });
  const readyMs = Math.round(performance.now() - start);
  await browser.close();
  return { app, readyMs };
}

async function close(app) {
  assert.ok(Number.isSafeInteger(app.pid));
  const exited = new Promise(resolve => app.once("exit", resolve));
  execFileSync("powershell.exe", ["-NoProfile", "-Command",
    `$window = Get-Process -Id ${app.pid} -ErrorAction Stop; if (!$window.CloseMainWindow()) { exit 4 }`],
    { timeout: 5000, windowsHide: true });
  assert.equal(await Promise.race([exited, delay(8000, "timeout", { ref: false })]), 0);
  await until(async () => !(await reachable(cdp + "/json/version")));
}

assert.equal(await reachable(base + "/api/health"), false, "Port 8000 must be unused");
assert.equal(await reachable(cdp + "/json/version"), false, "Test WebView2 port must be unused");
const cold = await open(data);
const tokenPath = join(data, "operator.token");
const startingToken = readFileSync(tokenPath, "ascii");
const catalog = command(data, "catalog", { role: "author" });
assert.ok(catalog.decks.length >= 2);
const profile = {schema:"steamer-workshop-profile/v3", id:"lifecycle", name:"生命週期演練", source:"synthetic",
  account_mode:"independent", sharing:true, instances:["alpha","beta"].map(id => ({id, deck_id:"conditions", deck_version:1}))};
command(data, "save-profile", { args:["--id", profile.id], body:{profile, expected_revision:null} });
const profileBinding = {profile_id:profile.id, revision:1};
const preview = command(data, "preflight", {body:profileBinding});
const original = command(data, "start", {body:{...profileBinding, preview_id:preview.preview_id, request_id:"lifecycle-start"}});
const runId = original.id;
const idArgs = ["--id", runId];
const active = command(data, "control", {args:idArgs, body:{action:"advance", limit:3, expected_revision:1, request_id:"tick-three"}});
await close(cold.app);
assert.deepEqual(command(data, "run", {args:idArgs}), active);
const warm = await open(data);
assert.equal(readFileSync(tokenPath, "ascii"), startingToken);
assert.deepEqual(command(data, "run", {args:idArgs}), active);
assert.equal(command(data, "shutdown-service", {status:1}).diagnostic.code, "ACTIVE_RUN");
command(data, "backup", {args:["--output", backup]});
const stopped = command(data, "control", {args:idArgs,
  body:{action:"stop", expected_revision:active.revision, request_id:"lifecycle-stop"}});
assert.equal(stopped.state.status, "stopped");
await close(warm.app);
assert.equal(command(data, "shutdown-service").status, "closing");
await until(async () => !(await reachable(base + "/api/health")));

mkdirSync(restore);
copyFileSync(backup, join(restore, "workshop-v3.sqlite3"), constants.COPYFILE_EXCL);
const recovery = await open(restore);
const restored = command(restore, "run", {args:idArgs});
assert.equal(restored.state.status, "needs_reconcile");
assert.equal(restored.state.recovery.reason, "service_restart");
assert.equal(restored.revision, active.revision + 1);
assert.equal(restored.state.cursor, active.state.cursor);
assert.deepEqual(restored.state.ledger, active.state.ledger);
const resumed = command(restore, "control", {args:idArgs,
  body:{action:"reconcile", expected_revision:restored.revision, request_id:"lifecycle-reconcile"}});
assert.equal(resumed.state.status, "running");
assert.equal(resumed.state.brokerMutations, 0);
command(restore, "control", {args:idArgs,
  body:{action:"stop", expected_revision:resumed.revision, request_id:"close-restored"}});
await close(recovery.app);
assert.equal(command(restore, "shutdown-service").status, "closing");
await until(async () => !(await reachable(base + "/api/health")));
console.log(JSON.stringify({result:"PASS", run:runId, cursor:active.state.cursor,
  coldReadyMs:cold.readyMs, warmReadyMs:warm.readyMs, restoreReadyMs:recovery.readyMs,
  preservedLedger:true, activeShutdownRefused:true, brokerMutations:0}));
