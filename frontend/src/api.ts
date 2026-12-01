// Typed client for the Chat LMP API (packages/server/src/chatlmp/api). All requests stay on this origin;
// Vite proxies /api and /tiles to 127.0.0.1:8770 in development.

// `default`: the case the studio opens without a deep link, the reconstructed grid once it is built (none before);
// `quick`: the line the welcome view's "Start here" offers the case with (a sample case), if it offers it;
// `notice`: the notice the case's provider declares (the network payload's `case.notice` has every case's), else null
export interface CaseInfo { id: string; title: string; description: string; available: boolean; reason: string; uploaded?: boolean; default?: boolean
  quick?: string | null; notice?: string | null }

export interface Network {
  session: string
  case: { id: string; name: string; buses: number; branches: number; lines: number; transformers: number; generators: number
    load_mw: number; areas: number; geo: boolean; base_mva: number; bounds: [number, number, number, number]; terms: string
    has_renewables: boolean; cost_models: string[]; kind?: string // kind: 'grid', or one a UI extension registers
    notice?: string | null // the case's notice, its provider's own text: the notice bar under the top bar shows it
    attribution?: string | null } // the credit its data asks for (OpenStreetMap's ODbL), plain text: the map's own credits show it
  // grid cases (docs/flexibility.md, "API"): each row's PyPSA name (`key`) and whether an edit added it (`user`)
  buses: { id: number[]; name: string[]; kv: number[]; area: number[]; zone: number[]; lon: number[]; lat: number[]; sub: number[]
    pd: number[]; qd: number[]; vmin: number[]; vmax: number[]; key?: string[]; user?: boolean[] }
  branches: { f: number[]; t: number[]; kind: ('l' | 't')[]; kv: number[]; rate: number[]; r: number[]; x: number[]; b: number[]
    tap: number[]; ckt: string[]; key?: string[]; user?: boolean[] }
  gens: { bus: number[]; fuel: string[]; pmax: number[]; pmin: number[]; nameplate: number[]; on0: boolean[]; key?: string[]; user?: boolean[] }
  areas: Record<string, string>
  zones: Record<string, string>
  subs: Record<string, string>
  // an uploaded model ("Open case…"): how it was read, placed and priced, and what came with it
  imported?: Imported
  // grid cases (docs/flexibility.md, "API"): the loads one by one, and the network version these arrays describe
  loads?: { key: string[]; bus: number[]; p: number[]; q: number[]; on: boolean[]; user: boolean[] }
  network_version?: number
  removed?: Partial<Record<EditKind, string[]>> // the case's elements an edit removed, by kind
  typical?: Typical // what the Build tool proposes for an added line, transformer or unit (the solver's model/typical.py)
  // a UI extension adds the fields its cases' payloads carry by augmenting this interface (docs/extending.md)
}

// Typical parameters for added elements: lines per km by kV class, transformer banks by pair of classes, each row naming
// its source (the public table, or the case's own), and the studio fuel table's energy costs
export interface TypicalLine { kv: number; r: number; x: number; b: number; rate: number; label: string; source: string }
export interface TypicalBank { hv: number; lv: number; mva: number; x: number; xr: number; label: string; source: string }
export interface Typical { source: string; lines: TypicalLine[]; transformers: TypicalBank[]
  fuel: { cost: Record<string, number>; gas: { floor: number; premium: number; scale_mw: number }; jitter: number; source: string } }

// ---- uploaded models (packages/server/src/chatlmp/api/uploads.py) ----------------------------------
export interface ImportReport {
  format: string; version: string | number | null; files: string[]; counts: Record<string, number>
  warnings: { message: string; count: number; examples: string[] }[]
  skipped: { record: string; reason: string; count: number; examples: string[] }[]
  notes: string[]; ms?: number
}
// how an importer placed the buses: 'aux-substations' | 'cgmes-gl' | 'file' | 'schematic', or a placement an extension's
// importer reports (its label: ext/providers.ts registerImportedPart)
export type Placement = string
export interface Imported {
  upload: string; files: string[]; format: string | null; report: ImportReport | null; placement: Placement | null
  cost_notice: string | null; contingencies: number; contingency_source: string | null
  monitor: null | { branches: number; buses: number; interfaces: string[]; source: string | null }
  // an extension adds the fields its importers report by augmenting this interface
}
export interface UploadInfo {
  id: string; case_id: string; title: string; created: number; files: string[]; imported: boolean
  format?: string; format_label?: string | null; summary?: { buses: number; branches: number; generators?: number }
  report: ImportReport | null
}
export interface CtgSets { n1: number; imported: null | { count: number; source: string | null }
  monitor: null | { branches: number; buses: number; interfaces: number; source: string | null } }
export interface CostsPayload { report: ImportReport; cost_models: string[]; cost_model: string }

export interface WorkState {
  version: number; branch_on: number[]; gen_on: number[]; pg: number[]; vg: number[]; pmax: number[]
  area_scale: Record<string, number>; renewables: number | null; cost_model: string; load_mw: number
}

export interface Summary {
  load_mw: number; gen_mw: number; losses_mw: number; max_loading: number | null; max_loading_branch: number
  violations: { overloads: number; voltage: number }; rated_branches: number; solve_ms: number; iterations?: number
  method: string; warm_start?: boolean; factor_ms?: number; islands: number; dead_buses: number
}

export interface Result {
  // A diverged AC solve carries no arrays: branch/bus/gen are null and only diagnostics are meaningful.
  mode: 'dc' | 'ac'; version: number; converged: boolean
  branch: { p: number[]; q?: number[]; pt?: number[]; loading: (number | null)[]; mu?: number[] }
  bus: { vm?: number[]; va: number[]; live: number[] }
  gen: { p: number[]; q?: number[] }
  summary: Summary
  diagnostics: { history?: { p: number; q: number; bus: number }[]; q_limited?: number; message?: string; timings: Record<string, number> }
  controls?: ControlsSummary // AC on a case with voltage controls (docs/voltage-controls.md)
}

// What the voltage controls (PSS/E tap changers and switched shunts) did in an AC solve
export interface ControlsSummary {
  converged: boolean; rounds: number; ltc: number; shunts: number; ltc_moves: number; shunt_moves: number
  status: Record<'ok' | 'limit' | 'held' | 'hunting' | 'outside' | 'unsolved' | 'out', number>; message: string
}

// One edit as the history lists it (the solver's edit_list.py): its op in the CLI's terms, the element it acts on
// (`row`: its position in the network payload now, -1 once it is gone), the attributes it set as [before, after, the
// case's value] and a person's label ("A – B: rating 1,327 → 1,062 MVA (80%)")
export type EditKind = 'branch' | 'gen' | 'load' | 'bus'
export interface HistoryEntry {
  label: string; op: Record<string, unknown>; plain?: string
  target?: { kind: EditKind; key: string; row: number; name?: string } // `name`: how it read when the op applied
  values?: Record<string, [number | boolean | null, number | boolean | null, number | boolean | null]>
}
// `undo`: every edit the undo history holds, in order; `logged`: older edits only the server's log keeps
export interface HistoryView { undo: HistoryEntry[]; redo: { label: string }[]; version: number; logged?: number; network_version?: number }

export interface Approx {
  id: string; title: string; exact: string; active: boolean; adopted: boolean | null; error: number | null
  error_metric: string | null; speedup: number | null; summary: string | null; toggle: boolean
  kind?: 'exact' | 'approximation' | 'model' | null; verdict?: string | null; case?: string | null
}

// A UI session saved as an agent snapshot (POST /api/sessions/{sid}/snapshot)
export interface HandOff { snapshot: string; case: string; edits: Record<string, unknown>[]; label: string | null; ui: string; cli: string }

export interface SessionPayload { network: Network; state: WorkState; result: Result; history: HistoryView; approximations: Approx[] }
export interface EditPayload { edit: string | null; state: WorkState; history: HistoryView; result?: Result; result_error?: string
  // what the step added and removed (names by kind), and the loaded buses it cut off from generation
  network_version?: number; structure?: { added: Record<string, string[]>; removed: Record<string, string[]>
    islanded?: { buses: string[]; load_mw: number } | null }
  // the network payload's columns the step changed, for the elements it acted on (null: a reset, re-fetch the payload)
  patch?: NetworkPatch | null }
export interface NetworkPatch { from: number; to: number
  branch?: { rows: number[]; rate: number[]; r: number[]; x: number[]; b: number[]; tap: number[] }
  gen?: { rows: number[]; pmax: number[]; pmin: number[] }
  load?: { rows: number[]; p: number[]; q: number[] }
  bus?: { rows: number[]; pd: number[] } }

// An element's editable attributes now and in the case (GET …/elements; `base` null for an element an edit added)
export type NowBase<T = number | null> = { now: T; base: T }
export interface BranchInfo { row: number; key: string; label: string; transformer: boolean
  values: { on: NowBase<boolean | null>; rate: NowBase; rate_b: NowBase; rate_c: NowBase; r: NowBase; x: NowBase; b: NowBase; tap: NowBase; shift: NowBase } }
export interface GenInfo { row: number; key: string; label: string; fuel: string; cost_editable: boolean; cost_model: string
  values: { on: NowBase<boolean | null>; p: NowBase; v: NowBase; pmax: NowBase; pmin: NowBase; cost: NowBase } }
export interface LoadInfo { key: string; on: boolean; values: { pd: NowBase; qd: NowBase } }
export interface BusInfo { row: number; key: string; label: string; number: number; loads: LoadInfo[]; values: { pd: NowBase; factor: NowBase } }
export interface ElementsPayload { network_version: number; branch: BranchInfo[]; gen: GenInfo[]; bus: BusInfo[] }
// The CLI command and the MCP call that run the session's edits as one scenario (GET …/reproduce)
export interface Reproduce { command: 'dc' | 'ac' | 'opf' | 'scopf'; case: string; edits: string[]; cli: string
  mcp: { name: string; arguments: Record<string, unknown> }; notes: string[] }

export interface Endpoint { kind: 'bus' | 'area' | 'zone' | 'buses' | 'system'; id: number | string | number[] }
export interface PTDFPayload {
  ptdf: number[]; source: { label: string; buses: number[]; weights: number[] }; sink: { label: string; buses: number[]; weights: number[] }
  top: { branch: number; label: string; ptdf: number }[]; max_abs: number; limit: { mw: number | null; branch: number | null; label: string | null; skipped_overloaded?: number }
  ms: number; threshold: number
}

export interface CtgItem {
  // branch is -1 for a contingency that only trips generators; list contingencies open `branches` and trip `gens`
  rank: number; branch: number; label: string; kv: number | null; radial: boolean; islanded: number
  lost_mw: number; lost_gen_mw?: number // the load and the generation on the buses it cuts off, MW
  branches?: number[]; gens?: number[]; elements?: string[] | null
  not_simulated?: string[] // an imported contingency's actions left out of its results (load changes, ...)
  // `added`: a violation the outage adds to the base case or makes materially worse (the others are the base case's);
  // `base`: its base-case loading or voltage; `new`/`worsened` count them
  dc: { max_loading: number; worst: number; worst_label: string | null; new?: number; worsened?: number
    overloads: { branch: number; label: string; loading: number; base: number; added?: boolean }[] }
  ac: null | { converged: boolean; ms: number; iterations: number; max_loading: number | null
    overloads: { branch: number; label: string; loading: number; base?: number | null; added?: boolean }[]
    voltage: { bus: number; name: string; vm: number; limit: number; base?: number | null; added?: boolean }[]
    vmin: number | null; severity: number; severity_all?: number; new?: number | null; worsened?: number | null
    interfaces?: { name: string; mw: number; loading: number; missing?: string[] }[] }
}
export interface CtgJob { state: 'pending' | 'screening' | 'running' | 'done' | 'cancelled' | 'failed'; done: number; total: number
  elapsed_s: number; eta_s: number | null; mode: 'full' | 'top' | 'dc'; error: string | null; stale: boolean
  source?: 'n1' | 'imported'; monitored?: boolean }
export interface CtgPayload { items: CtgItem[]; screened: number; ac_confirmed: number; base: string; with_violations: number
  // with_violations counts what outages add to the base case (`violations_note`); with_any_violations also counts
  // the outages that only repeat its violations
  with_new_violations?: number; with_any_violations?: number; base_violations?: number; violations_note?: string
  diverged?: number; voltage_violations?: number; timings: Record<string, number>; version: number; job?: CtgJob }
export interface CtgEstimate { outages: number; workers: number; ms_per_outage: number | null; full_s: number | null; ac: boolean }
export interface PostOutagePayload { branch: number; p: number[]; loading: (number | null)[]; radial: boolean; islanded: number[]; version: number }

export interface OPFPayload {
  // status: the solver's, saying how many limits the LP relaxed at their penalty ("Optimal (3 limits relaxed at
  // penalty)"); solver_status: the solver's own word, the field to test
  mode: 'opf'; kind?: 'scopf'; scopf?: ScopfBlock; version: number; status: string; solver_status?: string; objective: number; lambda: number
  bus: { lmp: (number | null)[] }; branch: { p: number[]; loading: (number | null)[]; mu: number[] }; gen: { p: number[] }
  binding: { branch: number; label: string; mu: number; dir: number; flow: number; limit: number; violation: number; kv: number }[]
  summary: { cost_per_h: number; lambda: number; lmp_min: number; lmp_max: number; lmp_load_weighted: number; binding: number
    relaxed_limits?: number; relaxed_mw?: number
    congestion_rent: number; gen_mw: number; load_mw: number; solve_ms: number; backend: string; cost_model: string; max_loading: number }
}

// ---- security-constrained mode (the solver's engine/scopf.py: result_payload) -------------------------
export type AsProduct = 'REGUP' | 'REGDN' | 'RRS' | 'ECRS' | 'NSPIN'
export interface ScopfPair {
  element: string; branch: number | null; element_branches: number[]; kv: number | null
  contingency: string; contingency_id: number; outaged_branches: number[]; tripped_units: string[]; islanding: boolean
  shadow_price: number; direction: number; flow: number; limit: number; violation: number; enforced: boolean; penalty: number; iteration: number
}
export interface ScopfIteration { iteration: number; lp_ms: number; scan_ms: number; violations: number; max_violation_mw: number; rows: number; added: number; objective: number }
export interface ScopfBlock {
  status: string; solver_status?: string; certified: boolean; inputs_hash: string; objective: number; cost_per_h: number
  lambda: number; lambda_slack: number; reference: 'slack' | 'load'; lmp_load_weighted: number; max_violation_mw: number
  binding_pairs: number; unenforced_pairs: number; relaxed_limits?: number; relaxed_mw?: number
  notes?: string[]; pairs: ScopfPair[]; pairs_total: number
  bus: { lmp: (number | null)[]; energy: (number | null)[]; congestion: (number | null)[] }
  reserves: null | { mcpc: Record<AsProduct, number>; cleared_mw: Record<AsProduct, number>; requirement_mw: Record<AsProduct, number>
    demand: 'fixed' | 'asdc'; scale: number; cost: number; top_awards: Record<AsProduct, { unit: string; gen: number; mw: number }[]> }
  counts: { monitored: number; contingencies: number; active: number; single: number; multi: number; islanding: number
    skipped: Record<string, number>; rows: number; iterations: number; pairs_checked: number }
  iterations: ScopfIteration[]; timings: Record<string, number>; options: ScopfOptions
}
export interface ScopfOptions {
  contingencies: 'n1' | 'imported' | 'none'; reserves: 'off' | 'fixed' | 'asdc'; reference: 'slack' | 'load'
  penalty: number | null; monitored?: 'all' | 'imported'; islanding?: 'skip' | 'include'; rating?: 'a' | 'b'
  monitor_min_kv?: number; contingency_min_kv?: number
}
export interface ScopfJob { job: { state: 'running' | 'done' | 'error' | 'cancelled'; iterations: ScopfIteration[]; error: string | null; version: number; elapsed_s: number; stale?: boolean }; result?: OPFPayload }
export interface ScopfFlows { contingency: number; label: string; p: number[]; loading: (number | null)[]; version: number }

export interface LODFPayload { branch: number; lodf: number[]; radial: boolean; ms: number; top: { branch: number; label: string; lodf: number }[] }

/** An error reply's `detail` as one line: a string as it is, FastAPI's validation list as "field: problem; …". */
export function detailText(d: unknown, fallback: string): string {
  if (typeof d === 'string' && d) return d
  if (Array.isArray(d) && d.length) {
    return d.map((x: any) => `${(x?.loc ?? []).filter((p: unknown) => p !== 'body' && p !== 'query').join('.') || 'input'}: ${x?.msg ?? x}`).join('; ')
  }
  return fallback
}

/** A failed API call: the server's `detail` as the message, and the HTTP status. */
export class ApiError extends Error {
  constructor(message: string, readonly status: number) { super(message) }
}

/** The server no longer has this session (it restarted, or closed it): `get_session`'s 404. */
export const sessionGone = (e: unknown) => e instanceof ApiError && e.status === 404 && e.message.startsWith('no session ')

export async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`
    try { msg = detailText((await res.json()).detail, msg) } catch { /* not JSON */ }
    throw new ApiError(msg, res.status)
  }
  return res.json() as Promise<T>
}

export const api = {
  health: () => call<{ ok: boolean; basemap: boolean }>('GET', '/api/health'),
  cases: () => call<{ cases: CaseInfo[] }>('GET', '/api/cases'),
  // `snapshot` (an agent's case + edits, docs/agents.md) replaces the case; its edits arrive in the undo history
  // `edits` (a session's history ops, in the CLI's terms) are replayed on the case: reopening a session the server lost
  createSession: (caseId: string, mode: 'dc' | 'ac' = 'dc', snapshot?: string, edits?: Record<string, unknown>[]) =>
    call<SessionPayload>('POST', '/api/sessions', { case: caseId, mode, snapshot: snapshot ?? null, edits: edits ?? null }),
  cancelJobs: (sid: string) => call<{ cancelled: string[] }>('DELETE', `/api/sessions/${sid}/jobs`),
  state: (sid: string) => call<{ state: WorkState; history: HistoryView }>('GET', `/api/sessions/${sid}/state`),
  handOff: (sid: string, label?: string) => call<HandOff>('POST', `/api/sessions/${sid}/snapshot`, { label: label || null }),
  network: (sid: string) => call<Network>('GET', `/api/sessions/${sid}/network`),
  // the edit list: make these the session's edits (remove one, put one back), all or nothing
  // `version`: the history version the list was read at (409, changing nothing, once the session has moved on)
  putEdits: (sid: string, edits: Record<string, unknown>[], version: number, solve?: 'dc' | 'ac' | 'none') =>
    call<EditPayload>('PUT', `/api/sessions/${sid}/edits${solve ? `?solve=${solve}` : ''}`, { edits, version }),
  elements: (sid: string, rows: { branch?: number[]; gen?: number[]; bus?: number[] }) =>
    call<ElementsPayload>('GET', `/api/sessions/${sid}/elements?${Object.entries(rows).filter(([, v]) => v?.length).map(([k, v]) => `${k}=${v!.join(',')}`).join('&')}`),
  reproduce: (sid: string, command: Reproduce['command'], options?: ScopfOptions) =>
    call<Reproduce>('POST', `/api/sessions/${sid}/reproduce`, { command, options: options ?? null }),
  solve: (sid: string, mode: 'dc' | 'ac', extra: Record<string, unknown> = {}) => call<Result>('POST', `/api/sessions/${sid}/solve`, { mode, ...extra }),
  edit: (sid: string, op: Record<string, unknown>, solve?: 'dc' | 'ac' | 'none') =>
    call<EditPayload>('POST', `/api/sessions/${sid}/edit${solve ? `?solve=${solve}` : ''}`, op),
  undo: (sid: string) => call<EditPayload>('POST', `/api/sessions/${sid}/undo`),
  redo: (sid: string) => call<EditPayload>('POST', `/api/sessions/${sid}/redo`),
  ptdf: (sid: string, source: Endpoint, sink: Endpoint, basis: 'gen' | 'load' = 'gen') =>
    call<PTDFPayload>('POST', `/api/sessions/${sid}/ptdf`, { source, sink, basis }),
  lodf: (sid: string, branch: number) => call<LODFPayload>('GET', `/api/sessions/${sid}/lodf/${branch}`),
  postOutage: (sid: string, branch: number) => call<PostOutagePayload>('GET', `/api/sessions/${sid}/post-outage/${branch}`),
  contingency: (sid: string, acTopK?: number) => call<CtgPayload>('POST', `/api/sessions/${sid}/contingency`, { ac_top_k: acTopK ?? null, limit: 80 }),
  ctgStart: (sid: string, acTopK?: number, run: { source?: 'n1' | 'imported'; monitored?: boolean } = {}) =>
    call<CtgPayload>('POST', `/api/sessions/${sid}/contingency/jobs`, { ac_top_k: acTopK ?? null, limit: 80, ...run }),
  ctgSets: (sid: string) => call<CtgSets>('GET', `/api/sessions/${sid}/contingency/sets`),
  ctgJob: (sid: string) => call<CtgPayload>('GET', `/api/sessions/${sid}/contingency/jobs/current?limit=80`),
  ctgCancel: (sid: string) => call<CtgPayload>('DELETE', `/api/sessions/${sid}/contingency/jobs/current?limit=80`),
  ctgEstimate: (sid: string) => call<CtgEstimate>('GET', `/api/sessions/${sid}/contingency/estimate`),
  opf: (sid: string, backend?: string) => call<OPFPayload>('POST', `/api/sessions/${sid}/opf`, { backend: backend ?? null }),
  scopfStart: (sid: string, opts: ScopfOptions) => call<ScopfJob>('POST', `/api/sessions/${sid}/scopf/jobs`, { ...opts, limit: 300 }),
  scopfJob: (sid: string) => call<ScopfJob>('GET', `/api/sessions/${sid}/scopf/jobs/current?limit=300`),
  scopfCancel: (sid: string) => call<ScopfJob>('DELETE', `/api/sessions/${sid}/scopf/jobs/current`),
  scopfFlows: (sid: string, ctg: number) => call<ScopfFlows>('GET', `/api/sessions/${sid}/scopf/flows/${ctg}`),
  approximations: (sid: string) => call<{ settings: Record<string, unknown>; catalogue: Approx[] }>('GET', `/api/sessions/${sid}/approximations`),
  setApproximations: (sid: string, body: Record<string, unknown>) =>
    call<{ settings: Record<string, unknown>; catalogue: Approx[] }>('PUT', `/api/sessions/${sid}/approximations`, body),
  lab: () => call<any>('GET', '/api/approximations'),
  uploads: () => call<{ uploads: UploadInfo[]; dir: string; formats: string[] }>('GET', '/api/uploads'),
  newUpload: (title?: string) => call<{ id: string; case_id: string; dir: string }>('POST', '/api/uploads', { title: title || null }),
  putUploadFile: (id: string, file: Blob, name: string, onProgress?: (sent: number, total: number) => void, signal?: AbortSignal) =>
    sendRaw<{ name: string; bytes: number }>(`/api/uploads/${id}/files/${encodeURIComponent(name)}`, file, onProgress, signal),
  importUpload: (id: string) => call<{ case: { id: string; title: string; buses: number; branches: number }; report: ImportReport }>('POST', `/api/uploads/${id}/import`),
  deleteUpload: (id: string) => call<{ deleted: string; sessions_closed: number }>('DELETE', `/api/uploads/${id}`),
  putCosts: (sid: string, file: Blob, name: string) => sendRaw<CostsPayload>(`/api/sessions/${sid}/costs/${encodeURIComponent(name)}`, file),
}

// A raw-body PUT (an uploaded file) with upload progress; errors carry the server's `detail`. `signal` aborts it
// (the promise then rejects with an AbortError).
function sendRaw<T>(path: string, body: Blob, onProgress?: (sent: number, total: number) => void, signal?: AbortSignal): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    if (signal?.aborted) { reject(new DOMException('the upload was cancelled', 'AbortError')); return }
    signal?.addEventListener('abort', () => { xhr.abort(); reject(new DOMException('the upload was cancelled', 'AbortError')) }, { once: true })
    xhr.open('PUT', path)
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    if (onProgress) xhr.upload.onprogress = (e) => onProgress(e.loaded, e.lengthComputable ? e.total : body.size)
    xhr.onload = () => {
      let data: any = null
      try { data = JSON.parse(xhr.responseText) } catch { /* not JSON */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data as T)
      else reject(new ApiError(detailText(data?.detail, `${xhr.status} ${xhr.statusText}`), xhr.status))
    }
    xhr.onerror = () => reject(new Error('the upload was interrupted (is the API running?)'))
    xhr.send(body)
  })
}

// `onClose` hears the close code: 4404 when the server has no such session (or has just closed it).
export function connectSocket(sid: string, onMessage: (m: any) => void, onClose?: (code: number) => void): WebSocket | null {
  try {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws'
    const ws = new WebSocket(`${proto}://${location.host}/api/sessions/${sid}/ws`)
    ws.onmessage = (e) => { try { onMessage(JSON.parse(e.data)) } catch { /* ignore */ } }
    if (onClose) ws.onclose = (e) => onClose(e.code)
    return ws
  } catch {
    return null
  }
}
