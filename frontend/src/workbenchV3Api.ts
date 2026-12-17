const origin = typeof window !== "undefined" && "__TAURI__" in window ? `http://127.0.0.1:${import.meta.env.VITE_STEAMER_WORKSHOP_V4 === "1" ? 8040 : 8000}` : "";
const root = origin + "/api/offline/workshop/v3";
let token: string | null = null;
let sessionRequest: Promise<void> | null = null;
export class V3Error extends Error { constructor(message: string, public status = 0) { super(message); } }

async function openSession(): Promise<void> {
  const intervals = [0, 250, 500, 1000, 2000];
  for (const [attempt, delay] of intervals.entries()) {
    if (delay > 0) await new Promise(resolve => window.setTimeout(resolve, delay));
    try {
      const session = await call<{token: string}>("/session", "POST", {});
      token = session.token;
      return;
    } catch (error) {
      if (!(error instanceof V3Error) || ![0, 503].includes(error.status) || attempt === intervals.length - 1) throw error;
    }
  }
}

async function call<T>(path: string, method = "GET", body?: unknown, signal?:AbortSignal, version:3|4=3): Promise<T> {
  if (!token && path !== "/session") {
    sessionRequest ??= openSession().finally(() => { sessionRequest = null; });
    await sessionRequest;
  }
  let response: Response;
  try { response = await fetch((version===4 ? origin + "/api/offline/workshop/v4" : root) + path, { method, signal, headers: { ...(body === undefined ? {} : {"Content-Type":"application/json"}), ...(token && path !== "/session" ? {Authorization:`Bearer ${token}`} : {}) }, ...(body === undefined ? {} : {body:JSON.stringify(body)}) }); }
  catch { throw new V3Error("無法連線；操作結果可能未知。請重新讀取，勿重複送出。") }
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    if (response.status === 401) token = null;
    const detail = data && typeof data === "object" && "detail" in data ? (data as {detail:unknown}).detail : data;
    throw new V3Error(typeof detail === "string" ? detail : JSON.stringify(detail ?? `HTTP ${response.status}`), response.status);
  }
  return data as T;
}
export type Json = Record<string, any>;
export type Profile = {schema:string; id:string; name:string; source:string; account_mode:string; sharing:boolean; instances:Instance[]; allocations?:{instance:string;symbol:string;lots:number}[]};
export type Instance = {id:string; deck_id:string; deck_version:number; overrides:Record<string, Record<string, unknown>>};
export type ProfileRecord = {profile:Profile; revision:number};
export type Run = {id:string; revision:number; plan:Json; state:Json};
export type Preview = {occupied?:{id:string; name:string; status:string}|null; carryover_block?:{message:string}|null; plan:Json; preview_id:string; carryover:{required:boolean; prior_run_id?:string; prior_revision?:number; positions:Json[]; outstanding?:string[]; status?:string}};
export type Catalog = {broker?:Json;cards:Json[]; decks:{deck:Json; evidence:Json; broker?:Json; status?:string}[]; sources:{id:string; title:string; available:boolean}[]};
export type AuthorJob = {id:string; title:string; stage:string; updated:number; deck_id:string|null; version:number|null; detail:string|null; trail:string[]};
export type WorkshopDescription = {workspace_id:string; protocol:number; build:unknown; scope:unknown; permissions:unknown; sources:unknown; fields:unknown};
export type OperatorRequest = {request_id:string; author_id:string; action:string; target:{id:string; version:number}; title:string; digest:string; execution_fingerprint?:string; evidence?:Json;document:unknown; status:string; expires_at?:string};
export type OperatorState = {workspace_id:string; connections:{id:string; label:string; revoked:boolean}[]; requests:OperatorRequest[]};
export type SuggestionPreview = {profile:Profile; changes:{label:string;before:unknown;after:unknown}[]; expected_revision:number|null};
export const v4 = {
  origin: () => origin || window.location.origin,
  describe: () => call<WorkshopDescription>("/describe", "GET", undefined, AbortSignal.timeout(6500), 4),
  operator: () => call<OperatorState>("/operator", "GET", undefined, undefined, 4),
  connect: (label:string,workspace_id:string) => call<{id:string;label:string;credential:string}>("/connections", "POST", {label,workspace_id}, undefined, 4),
  revokeConnection: (workspace_id:string,author_id:string) => call<unknown>("/connections/revoke", "POST", {workspace_id,author_id}, undefined, 4),
  decide: (action:"approve"|"revoke", workspace_id:string, request:OperatorRequest) => call<unknown>(`/operator/${action}`, "POST", {workspace_id,request_id:request.request_id,author_id:request.author_id,digest:request.digest}, undefined, 4),
  suggestion: (document:unknown,profile:Profile,expected_revision:number|null) => call<SuggestionPreview>("/suggestions/preview", "POST", {document,profile,expected_revision}, undefined, 4),
};
export const api = {
  closeCenter:()=>call<Json>("/service/shutdown","POST",{}),
  acceptance:(id?:string)=>call<Json>("/acceptance"+(id?"?selected="+encodeURIComponent(id):"")),
  startAcceptance:(mode:string)=>call<Json>("/acceptance","POST",{mode}),
  tradeAcceptance:(action:"preview"|"start"|"recover",body:Json)=>call<Json>("/acceptance/trade/"+action,"POST",body),
  stopAcceptance:(id:string)=>call<Json>("/acceptance/"+encodeURIComponent(id)+"/stop","POST",{}),
  support:(id:string)=>call<{content:string}>("/acceptance/"+encodeURIComponent(id)+"/support"),
  activity: () => call<{jobs:AuthorJob[]}>("/activity", "GET", undefined, AbortSignal.timeout(6500)),
  verifyBatch: (id:string,revision:number,preview_id:string,test_document?:string) =>
    call<Json>("/verify-batch","POST",{profile_id:id,revision,preview_id,test_document}),
  verify: (id:string, version:number) => call<Json>("/verify","POST",{id,version}),
  catalog: () => call<Catalog>("/catalog"), profiles: () => call<ProfileRecord[]>("/profiles"),
  save: (p:Profile, revision:number | null) => call<ProfileRecord>(`/profiles/${encodeURIComponent(p.id)}`, "PUT", {profile:p, expected_revision:revision}),
  preflight: (id:string, revision:number) => call<Preview>("/preflight", "POST", {profile_id:id, revision}),
  start: (id:string, revision:number, preview_id:string, accept_carryover:boolean) => call<Run>("/runs", "POST", {profile_id:id, revision, preview_id, request_id:requestId(), accept_carryover}),
  runs: () => call<Run[]>("/runs"), run: (id:string) => call<Run>(`/runs/${encodeURIComponent(id)}`),
  controlPreview: (run:Run, action:string, extra:Json = {}) => call<{confirmation:string; summary:Json}>(`/runs/${encodeURIComponent(run.id)}/control-preview`, "POST", {action, expected_revision:run.revision, ...extra}),
  importPreview: (source:string, document:unknown) => call<{preview_id:string; rows:Json[]}>("/import/preview", "POST", {source,document}),
  importData: (source:string, document:unknown, preview_id:string) => call<{rows:Json[]}>("/import", "POST", {source,document,preview_id}),
  research: (deck_id:string, deck_version:number, model:string) =>
    call<Json>("/research", "POST", {deck_id,deck_version,model}),
  control: (run:Run, action:string, extra:Json = {}) => call<Run>(`/runs/${encodeURIComponent(run.id)}/control`, "POST", {action, expected_revision:run.revision, request_id:requestId(), ...extra}),
};
function requestId() { return globalThis.crypto?.randomUUID?.() ?? `req-${Date.now()}-${Math.random().toString(36).slice(2)}`; }
