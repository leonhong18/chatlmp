// Server-backed actions. Each one updates the signals in store.ts; the map and panels react.
import { batch } from '@preact/signals'
import { api, ApiError, connectSocket, sessionGone, type CaseInfo, type EditPayload, type Endpoint, type HistoryEntry, type Network,
  type NetworkPatch } from './api'
import { caseKindOf, colorModes, contourModes, sessionHooks } from './ext/providers'
import { setView } from './pages/registry'
import { followJob, lostText } from './poll'
import { allTools } from './tools/registry'
import { runsApi } from './pages/runs-api'
import * as S from './store'

let socket: WebSocket | null = null

function sid(): string {
  const n = S.network.value
  if (!n) throw new Error('no session')
  return n.session
}

// Replies are applied only to the session and state they were asked for: a case switch or an edit while a request
// is in flight would otherwise put one case's numbers on another, or an old state's on a new one. Every session's
// version starts at 0, so versions compare only within one session. Exported, with `guard`, for the actions a UI
// extension adds (docs/extending.md, "UI extensions").
export type Sent = { session: string; version: number | undefined }
export const sent = (): Sent => ({ session: sid(), version: S.wstate.value?.version })
export const onSession = (t: Sent) => S.network.value?.session === t.session
export const onState = (t: Sent) => onSession(t) && S.wstate.value?.version === t.version

/** Run `fn` with `label` as the busy note; a failure is a toast (a lost session is offered back instead). */
export async function guard<T>(label: string, fn: () => Promise<T>): Promise<T | undefined> {
  S.busy.value = label
  const session = S.network.value?.session
  try {
    return await fn()
  } catch (e) {
    if (session && sessionGone(e)) { lostSession(session); return undefined }
    S.toast(`${label} failed: ${(e as Error).message}`, 'error', 6000)
    return undefined
  } finally {
    if (S.busy.value === label) S.busy.value = null
  }
}

export async function boot() {
  S.bootError.value = null
  let cases: CaseInfo[]
  try {
    cases = (await api.cases()).cases
  } catch (e) {
    S.bootError.value = (e as Error).message
    return
  }
  S.cases.value = cases
  // an agent's snapshot link (/?snapshot=<id>); if it cannot be opened, the usual case opens instead
  const snapshot = new URLSearchParams(location.search).get('snapshot')
  if (snapshot && (await openCase(S.caseId.value, snapshot))) return
  // a deep link's case, else the default (the reconstructed grid, once built); with neither nothing opens on its own
  const want = cases.find((c) => c.id === S.caseId.value && c.available) || cases.find((c) => c.default && c.available)
  if (!want) {
    S.welcomeOpen.value = true // how to build the reconstructed grid, the sample cases, and every case's reason
    return
  }
  await openCase(want.id)
}

/** The server no longer has the open session `session` (it restarted, or closed it): keep what is on screen and offer
 * to reopen the case with the session's edits replayed (ui/App.tsx CaseStatus). */
function lostSession(session: string) {
  const n = S.network.value
  if (!n || n.session !== session || S.sessionLost.value?.session === session) return
  S.sessionLost.value = { session, caseId: n.case.id, edits: S.history.value.undo.map((h) => h.op) }
}

/** Reopen the lost session's case with its edits replayed (they come back in the undo history). */
export async function reopenLost(replay = true) {
  const lost = S.sessionLost.value
  if (!lost) return
  await openCase(lost.caseId, undefined, replay ? lost.edits : undefined)
}

// The socket of the open session: the server's pushes, and its close. Code 4404: the server has no such session
// (it closed it); any other unexpected close (an API restart) is followed by a check, then a reconnect.
function follow(session: string, attempt = 0) {
  socket = connectSocket(session, onSocket, (code) => {
    if (S.network.value?.session !== session || code === 1000 || code === 1005) return // ours: a case switch
    if (code === 4404) { lostSession(session); return }
    setTimeout(() => {
      if (S.network.value?.session !== session) return
      api.state(session).then(() => follow(session), (e) => {
        if (sessionGone(e)) lostSession(session)
        else if (attempt < 20) follow(session, attempt + 1) // the API is not answering yet: try again
      })
    }, Math.min(10000, 500 * 2 ** attempt))
  })
}

// Open a case, or an agent's snapshot of one (its case comes from the server), or a case with `edits` replayed. True
// once it is open. Only the latest call opens anything: a reply to an earlier one arriving late is dropped.
let openSeq = 0

export async function openCase(id: string, snapshot?: string, edits?: Record<string, unknown>[]): Promise<boolean> {
  const seq = ++openSeq
  const loading = snapshot ? 'a saved snapshot' : id // shown on the opening card: never the snapshot's id
  let opened = false
  S.loadingCase.value = loading
  S.caseError.value = null
  await guard('Loading case', async () => {
    // a failure gets its own card with a retry (ui/App.tsx CaseStatus), not a toast; a snapshot falls back to a case
    const p = await api.createSession(id, S.solveMode.value, snapshot, edits).catch((e: Error) => {
      if (seq !== openSeq) return null
      if (snapshot) S.toast(`The snapshot could not be opened: ${e.message}`, 'error', 10000)
      else S.caseError.value = { id, message: e.message }
      return null
    })
    if (!p || seq !== openSeq) return
    id = p.network.case.id
    opened = true
    const left = S.network.value?.session // the session this one replaces: its background jobs stop
    // A model whose first AC solve diverges (an upload, often) opens on a DC solution instead: a diverged
    // result carries no arrays to draw.
    const diverged = !p.result.converged
    batch(() => {
      S.caseId.value = id
      S.sessionLost.value = null
      S.acFailure.value = null
      S.override.value = null
      S.network.value = p.network
      S.wstate.value = p.state
      S.result.value = diverged ? null : p.result
      S.baseline.value = null
      S.history.value = p.history
      S.approximations.value = p.approximations
      S.selection.value = null
      S.removedEdit.value = null
      S.elementInfo.value = null
      S.ptdf.value = null
      dropCtg()
      S.opf.value = null
      S.scopfPair.value = null
      S.transferEnds.value = { source: null, sink: null }
      S.branchHighlight.value = null
      for (const h of sessionHooks.all()) h.reset?.() // the registered modules drop their state of the last session
      if (S.colorMode.value === 'ptdf' || S.colorMode.value === 'price' || colorModes.get(S.colorMode.value)?.transient) S.colorMode.value = 'loading'
      if (contourModes.get(S.contour.value)?.transient) S.contour.value = 'none'
      // the case's kind picks its opening tool (ext/providers.ts CaseKind), then a tool this case does not offer (one
      // left active from another case, an unknown ?tool=) goes to the kind's default
      const kind = caseKindOf(p.network)
      const to = kind?.toolOnOpen?.(S.activeTool.value)
      if (to) S.activeTool.value = to
      if (!allTools().some((t) => t.id === S.activeTool.value)) S.activeTool.value = kind?.defaultTool ?? 'solve'
    })
    const url = new URL(location.href)
    url.searchParams.set('case', id)
    url.searchParams.delete('snapshot') // the session is live now: a reload opens the case, not the snapshot again
    history.replaceState(null, '', url)
    socket?.close()
    follow(p.network.session)
    if (left && left !== p.network.session) api.cancelJobs(left).catch(() => { /* gone already */ })
    for (const h of sessionHooks.all()) await h.opened?.(p.network)
    if (diverged) {
      S.toast(`AC did not converge on this case (${p.result.diagnostics.message ?? 'no solution'}): showing a DC solution.`, 'warn', 8000)
      const t = sent()
      const r = await api.solve(p.network.session, 'dc')
      if (!onSession(t)) return
      S.solveMode.value = 'dc'
      takeResult(r, t)
    }
  })
  // only the latest call's card: every snapshot open shows the same words, so the text cannot tell two calls apart
  if (seq === openSeq) S.loadingCase.value = null
  return opened
}

// The command palette's "Hand this session to an agent": save it as a snapshot and copy the command that runs it.
export async function handOff() {
  const r = guard('Saving snapshot', () => api.handOff(sid()))
  await copy(r.then((x) => x?.cli), 'Snapshot command',
    { done: 'Session saved as a snapshot; the command that runs it is copied', note: 'Session saved as a snapshot.' })
}

function onSocket(m: any) {
  if (m.type === 'closed') lostSession(m.session)
  if (m.type === 'progress' && m.tool === 'scopf' && S.scopfProgress.value) {
    S.scopfProgress.value = { iteration: m.iteration, rows: m.rows, violations: m.violations }
  }
  if (m.type === 'progress' && m.tool === 'contingency' && S.ctgProgress.value) {
    S.ctgProgress.value = m.done >= m.total ? null : { done: m.done, total: m.total }
  }
}

export async function solve(mode?: 'dc' | 'ac') {
  const m = mode || S.solveMode.value
  S.solveMode.value = m
  await guard(m === 'ac' ? 'AC power flow' : 'DC power flow', async () => {
    const t = sent()
    const r = await api.solve(t.session, m)
    if (!onSession(t)) return
    S.override.value = null
    takeResult(r, t)
  })
}

/** Show solve result `r` (asked for at `t`): dropped if another case's or an older one; a diverged AC solve keeps the
 * last solution on the map. */
export function takeResult(r: import('./api').Result, t: Sent) {
  if (!onSession(t)) return // another case's reply
  const cur = S.result.value
  if (cur && r.version < cur.version) return // an older response arriving late
  if (!r.converged) {
    // Keep drawing the last solution; flag the failure in the summary bar and the Solve panel.
    S.acFailure.value = r
    S.toast(`AC did not converge (${r.diagnostics.message}). Showing the last solution; try DC or relax the scenario.`, 'warn', 7000)
    return
  }
  batch(() => {
    S.acFailure.value = null
    S.baseline.value = S.result.value
    S.result.value = r
  })
}

/** Take an edit's response (a new state, history and solve): the map and panels follow, and results of the previous
 * state (OPF, N-1) are dropped. Exported for modules that fetch their own edit payloads (ui/inspector-registry.ts):
 * pass `session`, the session the edit was sent to, so a reply that arrives after a case switch is dropped. `edit()`
 * also re-runs the cheap on-screen results afterwards. A step that added or removed an element moved the payload's rows:
 * the network payload comes first, so the map draws the new result on the new rows, never on the old ones. */
export async function applyEdit(p: EditPayload, t0: number = performance.now(), session: string = sid()) {
  const stale = () => S.network.value?.session !== session || (!!S.wstate.value && p.state.version < S.wstate.value.version)
  if (stale()) return // another case's reply, or an older state's
  if (p.result_error) S.toast(p.result_error, 'warn', 6000)
  const fresh = await followNetwork(p, session)
  if (stale()) return // a newer reply landed while the payload was on its way
  const old = S.network.value!
  const shown = S.result.value
  // one batch for the network, the result and the state: the map pushes its 15k feature states once per reply, not twice
  batch(() => {
    if (p.result) takeResult(p.result, { session, version: p.state.version })
    if (fresh) takeNetwork(old, fresh, S.result.value === shown)
    S.override.value = null
    S.wstate.value = p.state
    S.history.value = p.history
    // Tool results describe the previous state; they are stale after any edit.
    S.opf.value = null
    S.scopfPair.value = null
    dropCtg()
    if (S.colorMode.value === 'price') S.colorMode.value = 'loading'
    if (p.edit) S.lastEdit.value = { label: p.edit, ms: performance.now() - t0, t: Date.now() }
  })
}

/** The network payload follows the step: an element added or removed (an undo, the edit list taking an add off) moved
 * its rows, so it comes again (returned, for `applyEdit` to take with the result); a changed attribute (a derate, an
 * impedance, a unit's Pmin, a load) comes as the step's patch, written into the payload's arrays, so the Outage list's
 * ratings and the Δ-flow scale follow it; a patch that does not start from the version on screen (another client's edit
 * in between), or a reset, re-fetches it. */
async function followNetwork(p: EditPayload, session: string): Promise<Network | null> {
  const net = S.network.value
  if (!net || p.network_version == null || p.network_version === net.network_version) return null
  const st = p.structure
  const moved = !!st && (Object.keys(st.added).length > 0 || Object.keys(st.removed).length > 0)
  if (!moved && p.patch && p.patch.from === net.network_version) {
    writePatch(net, p.patch)
    S.network.value = { ...net, network_version: p.patch.to } // the same arrays: store.ts topo and the map keep theirs
    return null
  }
  try {
    return await api.network(session)
  } catch (e) {
    if (sessionGone(e)) lostSession(session)
    return null
  }
}

function writePatch(net: NonNullable<typeof S.network.value>, p: NetworkPatch) {
  const put = (cols: Record<string, (number | null)[] | number[]>, rows: number[], vals: Record<string, (number | null)[]>) => {
    for (const [k, v] of Object.entries(vals)) {
      const col = cols[k] as (number | null)[] | undefined
      if (col) rows.forEach((r, i) => { col[r] = v[i] })
    }
  }
  if (p.branch) { const { rows, ...v } = p.branch; put(net.branches as any, rows, v) }
  if (p.gen) { const { rows, ...v } = p.gen; put(net.gens as any, rows, v) }
  if (p.bus) put(net.buses as any, p.bus.rows, { pd: p.bus.pd })
  if (p.load && net.loads) { const { rows, ...v } = p.load; put(net.loads as any, rows, v) }
}

/** The payload again after an element was added or removed: the selection follows its element by key (and goes with
 * it), and the solve before the edit (the Δ view's baseline) has its flows put on the new rows by key, an added branch's
 * at 0 MW; so does the result on screen when this reply brought none (an AC solve that diverged keeps the last one). */
function takeNetwork(old: Network, n: Network, rebaseResult: boolean) {
  const sel = followSelection(S.selection.value, old, n) // read on the old payload's stations, before it goes
  S.network.value = n
  S.elementInfo.value = null
  S.selection.value = sel
  if (S.baseline.value) S.baseline.value = rebase(S.baseline.value, old, n)
  if (rebaseResult && S.result.value) S.result.value = rebase(S.result.value, old, n)
}

/** The row each of `n`'s elements had in `old` (by key), -1 for one an edit added. */
function rowsBefore(before: string[] | undefined, after: string[] | undefined): number[] | null {
  if (!before || !after) return null
  const at = new Map(before.map((k, i) => [k, i]))
  return after.map((k) => at.get(k) ?? -1)
}

function rebase(r: import('./api').Result, old: Network, n: Network): import('./api').Result | null {
  const br = rowsBefore(old.branches.key, n.branches.key)
  const bu = rowsBefore(old.buses.key, n.buses.key)
  const gn = rowsBefore(old.gens.key, n.gens.key)
  if (!br || !bu || !gn || r.branch.p.length !== old.branches.f.length) return null
  const take = <T,>(col: T[] | undefined, rows: number[], none: T): T[] | undefined => col && rows.map((i) => (i >= 0 ? col[i] : none))
  return { ...r,
    branch: { ...r.branch, p: take(r.branch.p, br, 0)!, q: take(r.branch.q, br, 0), pt: take(r.branch.pt, br, 0),
      loading: take(r.branch.loading, br, null)!, mu: take(r.branch.mu, br, 0) },
    bus: { ...r.bus, vm: take(r.bus.vm, bu, 1), va: take(r.bus.va, bu, 0)!, live: take(r.bus.live, bu, 1)! },
    gen: { ...r.gen, p: take(r.gen.p, gn, 0)!, q: take(r.gen.q, gn, 0) } }
}

/** A selection on `old`'s rows, on `n`'s: a branch by its key, a substation by one of its buses' (null once it is gone). */
function followSelection(sel: S.Selection, old: Network, n: Network): S.Selection {
  if (!sel) return null
  if (sel.kind === 'branch') {
    const k = old.branches.key?.[sel.id]
    const i = k == null ? -1 : (n.branches.key ?? []).indexOf(k)
    return i >= 0 ? { kind: 'branch', id: i } : null
  }
  const tp = S.topo.peek()
  const keys = new Set((tp?.subs[sel.id]?.buses ?? []).map((b) => old.buses.key?.[b]))
  const b = (n.buses.key ?? []).findIndex((k) => keys.has(k))
  return b >= 0 ? { kind: 'sub', id: S.subIndex(n, n.buses.sub[b]) } : null
}

/** An edit request: counted in S.editing while it is in flight, so the edit list and the inspectors' editors wait. */
async function editing<T>(fn: () => Promise<T>): Promise<T> {
  S.editing.value++
  try {
    return await fn()
  } finally {
    S.editing.value--
  }
}

/** One edit, re-solved in the current mode; returns its reply (the Build tool reads what it added, removed and islanded).
 * `raise`: a refusal is thrown, not toasted, so a form can show it beside its fields. */
export async function edit(op: Record<string, unknown>, opts: { raise?: boolean } = {}): Promise<EditPayload | undefined> {
  const t0 = performance.now()
  let out: EditPayload | undefined
  const send = async () => {
    const s = sid()
    const p = await api.edit(s, op, S.solveMode.value)
    await applyEdit(p, t0, s)
    S.removedEdit.value = null
    out = p
  }
  await editing(async () => {
    if (!opts.raise) return guard('Edit', send)
    const s = S.network.value?.session
    try {
      await send()
    } catch (e) {
      if (!s || !sessionGone(e)) throw e
      lostSession(s)
    }
  })
  await refreshPTDF()
  return out
}

// ---- the edit list (ui/edit-list.tsx) -----------------------------------------------------------------------------
/** Make `ops` the undo history's edits, in order (the server undoes from the first that differs and applies the rest):
 * the edit list's remove and put back. It names the history version the list was read at, so if the session moved on in
 * the meantime (an edit whose reply has not landed, another client) the server changes nothing and answers 409: the list
 * is read again and the user retries. A refusal (an op of the new list that cannot apply) changes nothing either, but
 * its undo and redo move the history's version, so the list is read again then too, or its next change would be a
 * false 409. Re-solves in the current mode, as an edit does, and says what the new list islands. */
async function setEdits(ops: Record<string, unknown>[], label: string): Promise<boolean> {
  if (S.editing.value) return false // an edit in flight: its reply moves the history this list was read from
  const t0 = performance.now()
  const s = sid()
  let ok = false
  await editing(async () => {
    try {
      const p = await api.putEdits(s, ops, S.history.value.version, S.solveMode.value)
      await applyEdit(p, t0, s)
      S.lastEdit.value = { label, ms: performance.now() - t0, t: Date.now() }
      const isl = p.structure?.islanded
      if (isl?.buses.length) S.toast(`${label}: it ${islandText(isl)}`, 'warn', 8000)
      ok = true
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        S.toast('The edits changed before this one reached the server: nothing was changed, and the list now shows them.', 'warn', 7000)
        await reloadHistory(s)
      } else if (sessionGone(e)) lostSession(s)
      else {
        S.toast(`Edit list failed: ${(e as Error).message}`, 'error', 6000)
        await reloadHistory(s, false, true) // the same edits, at the version the refusal's undo and redo left
      }
    }
  })
  await refreshPTDF()
  return ok
}

/** The session's state and history as the server holds them (`resolve`: and a solve of that state, after a 409: the
 * list was read before another edit landed; `keepPutBack`: the edits are the same, so the one last taken off can still
 * be put back). */
async function reloadHistory(session: string, resolve = true, keepPutBack = false) {
  try {
    const st = await api.state(session)
    if (S.network.value?.session !== session) return
    batch(() => {
      S.wstate.value = st.state
      S.history.value = st.history
      if (!keepPutBack) S.removedEdit.value = null
    })
    if (resolve) await solve()
  } catch (e) {
    if (sessionGone(e)) lostSession(session)
  }
}

/** "islands 3 buses, 48 MW unserved": the loaded buses an edit cut off from generation (`structure.islanded`). */
export function islandText(isl: { buses: string[]; load_mw: number }): string {
  const n = isl.buses.length
  return `islands ${n} bus${n === 1 ? '' : 'es'}, ${Math.round(isl.load_mw).toLocaleString('en-US')} MW unserved`
}

const ADDS: Record<string, { what: string; fields: string[] }> = {
  add_bus: { what: 'bus', fields: ['bus', 'from', 'to', 'sub'] }, add_branch: { what: 'branch', fields: ['branch'] },
  add_gen: { what: 'unit', fields: ['gen'] }, add_load: { what: 'load', fields: ['load'] },
}

/** The first later active edit that names what edit `i` adds (a bus by its number or name; a branch, unit or load by
 * its name), and how it names it: taking `i` off alone would leave that edit pointing at nothing. */
function dependent(undo: HistoryEntry[], i: number): { j: number; what: string } | null {
  const op = undo[i].op
  const add = ADDS[String(op.op)]
  if (!add) return null
  const refs = new Set([String(op.name), ...(op.op === 'add_bus' && op.number != null ? [String(op.number)] : [])])
  for (let j = i + 1; j < undo.length; j++) {
    const o = undo[j].op
    if (o.op === 'reset') return null
    const f = add.fields.find((k) => o[k] != null && refs.has(String(o[k])))
    if (f) return { j, what: `${add.what} ${op.op === 'add_bus' ? op.number ?? op.name : op.name}` }
  }
  return null
}

/** Take edit `i` (its index in the undo history) off the list; the later edits are applied again without it. An add a
 * later edit uses (a line to a new bus, a unit's derate) is not sent: the list names that edit, to take off first. */
export async function removeEdit(i: number) {
  const h = S.history.value
  const e = h.undo[i]
  if (!e) return
  const dep = dependent(h.undo, i)
  if (dep) {
    const n = S.activeEdits.value.findIndex((x) => x.i === dep.j) + 1
    const later = h.undo[dep.j]
    S.toast(`Edit ${n} (${S.entryLabel(later)}) uses ${dep.what}, which this one adds: take edit ${n} off first.`, 'warn', 9000)
    return
  }
  const ops = h.undo.map((x) => x.op)
  ops.splice(i, 1)
  const label = e.plain ?? e.label
  if (await setEdits(ops, `Removed · ${label}`)) S.removedEdit.value = { op: e.op, index: i, label }
}

/** Put the edit last taken off back where it was. */
export async function putBackEdit() {
  const r = S.removedEdit.value
  if (!r) return
  const ops = S.history.value.undo.map((x) => x.op)
  ops.splice(Math.min(r.index, ops.length), 0, r.op)
  if (await setEdits(ops, `Put back · ${r.label}`)) S.removedEdit.value = null
}

/** Copy the CLI command (or the MCP tool call) that runs the session's edits as the map shows them: while it shows the
 * OPF tool's prices, `opf`, or `scopf` with the options the security-constrained result was run with; else the power
 * flow in the current solve mode. */
export async function copyReproduce(form: 'cli' | 'mcp'): Promise<{ r: import('./api').Reproduce; copied: boolean } | null> {
  const o = S.opf.value && S.colorMode.value === 'price' ? S.opf.value : null
  const command = o ? (o.kind === 'scopf' ? 'scopf' : 'opf') : S.solveMode.value
  const reply = guard('Reproduce', () => api.reproduce(sid(), command, o?.scopf?.options))
  // the copy starts now, inside the click, with the text to follow (Safari refuses a write begun after the reply)
  const copied = await copy(reply.then((x) => x && (form === 'cli' ? x.cli : JSON.stringify(x.mcp, null, 1))), form === 'mcp' ? 'MCP tool call'
    : reply.then((x) => `${(x?.command ?? command).toUpperCase()} command`))
  const r = await reply
  return r ? { r, copied } : null
}

/** Save the session's edits as a snapshot (`label` names it): it reopens from the Runs page or its link. */
export async function saveSnapshot(label: string): Promise<import('./api').HandOff | undefined> {
  return guard('Saving snapshot', () => api.handOff(sid(), label.trim()))
}

/** The editable attributes of the selected element (`rows` in the network payload), now and in the case: fetched for
 * each history version, so the inspectors' editors show what the server holds. */
let elementsFor = ''
export async function loadElements(key: string, rows: { branch?: number[]; gen?: number[]; bus?: number[] }) {
  const n = S.network.value
  if (!n || S.elementInfo.value?.key === key || elementsFor === key) return
  elementsFor = key
  try {
    const data = await api.elements(n.session, rows)
    if (elementsFor === key) S.elementInfo.value = { key, data }
  } catch (e) {
    if (sessionGone(e)) lostSession(n.session)
  } finally {
    if (elementsFor === key) elementsFor = ''
  }
}

// Tool results describe one state: after any change, recompute the cheap ones that are on screen (a transfer PTDF
// and its capability: < 1 ms; the DC-OPF while its tool is open: ~60 ms on Texas2k). The security-constrained
// mode is a job of many solves, so an edit only drops its result and the panel offers to run it again.
async function refreshPTDF() {
  if (S.ptdf.value && S.transferEnds.value.source && S.transferEnds.value.sink) await runPTDF(true)
  if (S.activeTool.value === 'opf' && S.opfMode.value !== 'scopf') await runOPF()
}

export async function toggleBranch(k: number) {
  const on = S.wstate.value?.branch_on[k] === 1
  await edit({ op: 'branch_status', branch: k, on: !on })
}

export async function undo() {
  if (!S.history.value.undo.length) return
  const t0 = performance.now()
  await editing(() => guard('Undo', async () => {
    const s = sid()
    const p = await api.undo(s)
    await applyEdit(p, t0, s)
    S.removedEdit.value = null
    if (p.edit) S.lastEdit.value = { label: `Undo · ${p.edit}`, ms: performance.now() - t0, t: Date.now() }
  }))
  await refreshPTDF()
}

export async function redo() {
  if (!S.history.value.redo.length) return
  const t0 = performance.now()
  await editing(() => guard('Redo', async () => {
    const s = sid()
    const p = await api.redo(s)
    await applyEdit(p, t0, s)
    S.removedEdit.value = null
    if (p.edit) S.lastEdit.value = { label: `Redo · ${p.edit}`, ms: performance.now() - t0, t: Date.now() }
  }))
  await refreshPTDF()
}

export async function runPTDF(quiet = false) {
  const asked = S.transferEnds.value
  const { source, sink } = asked
  if (!source || !sink) return
  const ok = await guard('Transfer PTDF', async () => {
    const t = sent()
    const p = await api.ptdf(t.session, source as Endpoint, sink as Endpoint)
    if (!onState(t) || S.transferEnds.value !== asked) return true // the edit or the new end that moved on re-runs it
    batch(() => {
      S.ptdf.value = p
      S.colorMode.value = 'ptdf'
    })
    if (!quiet) S.toast(`PTDF ${source.label} → ${sink.label} in ${p.ms.toFixed(1)} ms`)
    return true
  })
  // it failed: the PTDF on screen is of other ends or an earlier state, so it goes rather than stand under these labels
  if (!ok && S.transferEnds.value === asked) S.ptdf.value = null
}

type TransferEnds = typeof S.transferEnds.value

/** Set the transfer's source or sink (the Transfer tool's pickers, a map pick, the substation inspector). The PTDF on
 * screen always describes the ends shown: a complete pair is computed at once (one sparse solve), an incomplete one
 * clears it. A transfer-capability result of other ends stays, marked as such (tools/transfer.tsx). */
export async function setTransferEnds(ends: Partial<TransferEnds>, quiet = false) {
  S.transferEnds.value = { ...S.transferEnds.value, ...ends }
  const { source, sink } = S.transferEnds.value
  if (source && sink) await runPTDF(quiet)
  else S.ptdf.value = null
}

// N-1 runs as a server-side job: the DC ranking arrives at once, then AC results stream in (worst DC
// outages first) while the rest of the studio stays usable. One poll loop per run.
let ctgRun = 0

export async function runContingency(acTopK?: number, runOf: { source?: 'n1' | 'imported'; monitored?: boolean } = {}) {
  const run = ++ctgRun
  S.override.value = null
  S.ctgSelected.value = null
  let p: import('./api').CtgPayload
  try {
    p = await api.ctgStart(sid(), acTopK, runOf)
  } catch (e) {
    S.toast(`N-1 contingency analysis failed: ${(e as Error).message}`, 'error', 6000)
    return
  }
  takeCtg(p, run)
  await followCtg(run, p)
}

const ctgActive = (p: import('./api').CtgPayload) => !!p.job && ['pending', 'screening', 'running'].includes(p.job.state)

/** Follow the session's N-1 job to its end (poll.ts: a failed poll is retried; one that keeps failing leaves
 * S.ctgLost for the panel, whose Resume calls this again). */
async function followCtg(run: number, first?: import('./api').CtgPayload) {
  const session = S.network.value?.session
  if (!session) return
  S.ctgLost.value = null
  const r = await followJob({ first, poll: () => api.ctgJob(session), running: ctgActive, every: (p) => (p.job!.total > 4000 ? 700 : 350),
    alive: () => run === ctgRun && S.network.value?.session === session, onView: (p) => takeCtg(p, run) })
  if (!r) return
  if ('lost' in r) {
    if (sessionGone(r.lost)) lostSession(session)
    else S.ctgLost.value = lostText(r.lost)
    return
  }
  const p = r.view
  if (p.job?.state === 'done' && p.job.mode !== 'dc') {
    const list = p.job.source === 'imported'
    S.toast(`${list ? 'Imported list' : 'N-1'}: ${p.screened.toLocaleString('en-US')} ${list ? 'contingencies' : 'outages'}, AC on ${p.ac_confirmed.toLocaleString('en-US')} in ${(p.job.elapsed_s).toFixed(1)} s`)
  }
  if (p.job?.state === 'failed') S.toast(`N-1 failed: ${p.job.error ?? 'unknown error'}`, 'error', 8000)
}

/** Pick the N-1 job up again after its poll gave up (the panel's Resume). */
export function resumeContingency() {
  return followCtg(++ctgRun)
}

function takeCtg(p: import('./api').CtgPayload, run: number) {
  if (run !== ctgRun) return
  const prev = S.ctg.value
  const sel = S.ctgSelected.value
  // Ranks move while AC results stream in: keep the selected outage selected by its branch and name
  // (an imported list can hold several contingencies that start with the same branch).
  const key = (it: import('./api').CtgItem) => `${it.branch}|${it.label}`
  const selKey = prev && sel !== null && prev.items[sel] ? key(prev.items[sel]) : undefined
  batch(() => {
    S.ctg.value = p
    if (selKey !== undefined) {
      const i = p.items.findIndex((it) => key(it) === selKey)
      S.ctgSelected.value = i >= 0 ? i : null
    }
    const j = p.job
    S.ctgProgress.value = j && ['pending', 'screening', 'running'].includes(j.state) ? { done: j.done, total: j.total } : null
  })
}

export async function cancelContingency() {
  const n = S.network.value
  if (!n) return
  try {
    const p = await api.ctgCancel(n.session)
    takeCtg(p, ctgRun)
    S.ctgLost.value = null
  } catch (e) {
    S.toast(`Cancel failed: ${(e as Error).message}`, 'error', 6000)
  }
}

/** Drop the N-1 result and stop following its job (an edit: the server cancels it; a case switch: `openCase` asks the
 * server to stop the old session's jobs). */
function dropCtg() {
  ctgRun++
  S.ctgLost.value = null
  S.ctg.value = null
  S.ctgSelected.value = null
  S.ctgProgress.value = null
  S.ctgEstimate.value = null
}

export async function loadCtgEstimate() {
  const n = S.network.value
  if (!n || S.ctgEstimate.value) return
  try {
    const e = await api.ctgEstimate(n.session)
    if (S.network.value?.session === n.session) S.ctgEstimate.value = e
  } catch {
    // the estimate is a nicety; the run itself reports its ETA
  }
}

export async function runOPF() {
  if (S.opfMode.value === 'scopf') return runSCOPF()
  await guard('DC optimal power flow', async () => {
    const t = sent()
    const p = await api.opf(t.session)
    if (onState(t)) showOPF(p) // after an edit, the edit's own refresh shows the new state's
  })
}

function showOPF(p: import('./api').OPFPayload) {
  batch(() => {
    S.opf.value = p
    S.scopfPair.value = null
    S.override.value = null
    S.colorMode.value = 'price'
    if (S.contour.value === 'none' || S.contour.value === 'voltage') S.contour.value = 'lmp'
  })
}

// The security-constrained mode runs as a server-side job: constraint-generation iterations stream in over the
// socket (S.scopfProgress) and one poll loop picks up the result.
let scopfRun = 0

export async function runSCOPF() {
  const run = ++scopfRun
  const t = sent()
  S.scopfProgress.value = { iteration: 0, rows: 0, violations: 0 }
  let p: import('./api').ScopfJob
  try {
    p = await api.scopfStart(t.session, S.scopfOptions.value)
  } catch (e) {
    S.scopfProgress.value = null
    S.toast(`Security-constrained OPF failed: ${(e as Error).message}`, 'error', 6000)
    return
  }
  const r = await followJob({ first: p, poll: () => api.scopfJob(t.session), running: (v) => v.job.state === 'running', every: () => 250,
    alive: () => run === scopfRun && onSession(t), onView: (v) => {
      const last = v.job.iterations?.[v.job.iterations.length - 1] // the poll's iterations, should a push be missed
      if (last && S.scopfProgress.value) S.scopfProgress.value = { iteration: last.iteration, rows: last.rows, violations: last.violations }
    } })
  if (!r) return
  S.scopfProgress.value = null
  if ('lost' in r) {
    if (sessionGone(r.lost)) lostSession(t.session)
    else S.toast(`Security-constrained OPF: ${lostText(r.lost)} Run it again for the result.`, 'error', 8000)
    return
  }
  p = r.view
  if (p.job.state === 'error') S.toast(`Security-constrained OPF failed: ${p.job.error ?? 'unknown error'}`, 'error', 8000)
  else if (p.result && !p.job.stale) showOPF(p.result)
}

export async function cancelSCOPF() {
  scopfRun++
  S.scopfProgress.value = null
  try { await api.scopfCancel(sid()) } catch { /* nothing running */ }
}

// Pick a binding (element, contingency) pair: draw the post-contingency flows and mark both on the map.
export async function selectScopfPair(index: number | null) {
  const o = S.opf.value
  const pr = index === null ? undefined : o?.scopf?.pairs[index]
  if (!o || !pr || index === null) {
    batch(() => { S.scopfPair.value = null; S.override.value = null })
    return
  }
  S.scopfPair.value = { index, element: pr.element_branches, outage: pr.outaged_branches }
  await guard('Post-contingency flows', async () => {
    const t = sent()
    const f = await api.scopfFlows(t.session, pr.contingency_id)
    if (!onState(t) || S.scopfPair.value?.index !== index || S.opf.value !== o) return
    S.override.value = { p: f.p, loading: f.loading, label: pr.contingency_id < 0 ? 'Base case at the SCOPF dispatch' : `Post-contingency: ${f.label} out` }
  })
}

export async function setApprox(body: Record<string, unknown>) {
  await guard('Approximation settings', async () => {
    const t = sent()
    const p = await api.setApproximations(t.session, body)
    if (onSession(t)) S.approximations.value = p.catalogue
  })
}

// ---- uploaded models ("Open case…", ui/open-case.tsx) ------------------------------------------------
export async function refreshCases() {
  try {
    S.cases.value = (await api.cases()).cases
  } catch (e) {
    S.toast(`The case list could not be refreshed: ${(e as Error).message}`, 'error', 6000)
  }
}

/** Leave the open case with none in its place: the welcome view offers the others. */
function closeCase() {
  batch(() => {
    S.caseId.value = ''
    S.network.value = null
    S.wstate.value = null
    S.result.value = null
    S.baseline.value = null
    S.acFailure.value = null
    S.sessionLost.value = null
    S.selection.value = null
    S.welcomeOpen.value = true
  })
  socket?.close()
  const url = new URL(location.href)
  url.searchParams.delete('case')
  history.replaceState(null, '', url)
}

/** Delete an upload's files and close its sessions; if it is the open case, switch to the default case (with none
 * built, close it and show the welcome view). */
export async function deleteUpload(id: string): Promise<boolean> {
  try {
    await api.deleteUpload(id)
  } catch (e) {
    S.toast(`Delete failed: ${(e as Error).message}`, 'error', 6000)
    return false
  }
  const open = S.network.value?.imported?.upload === id
  await refreshCases()
  if (open) { // its sessions are closed on the server
    const d = S.cases.value.find((c) => c.default && c.available)
    if (d) await openCase(d.id)
    else closeCase()
  }
  S.toast('Upload deleted from this machine')
  return true
}

// ---- agents and runs (pages/runs.tsx, the welcome view, the palette) ------------------
/** Copy text to the clipboard and say what was copied (`done`, else "<what> copied"). `text` may still be on its way
 * (a server reply): the write then starts inside the click, as Safari requires, with the text to follow; null means
 * there is nothing to copy (the reply failed and said so). A refused clipboard opens a dialog with the text selected to
 * copy by hand (ui/copy-dialog.tsx; `note` says what did happen), never a toast that prints it. */
export async function copy(text: string | Promise<string | null | undefined>, what: string | Promise<string>,
  opts: { done?: string; note?: string } = {}): Promise<boolean> {
  const cb = typeof navigator !== 'undefined' ? navigator.clipboard : undefined
  let written = false
  if (typeof text !== 'string' && typeof ClipboardItem !== 'undefined' && cb?.write) {
    const blob = text.then((s) => { if (s == null) throw new Error('nothing to copy'); return new Blob([s], { type: 'text/plain' }) })
    blob.catch(() => { /* answered below */ })
    try {
      await cb.write([new ClipboardItem({ 'text/plain': blob })])
      written = true
    } catch { /* not supported this way, or refused: writeText below */ }
  }
  const s = await Promise.resolve(text).catch(() => null)
  if (s == null) return false
  if (!written) {
    try {
      await cb!.writeText(s)
      written = true
    } catch { /* offered in the dialog below */ }
  }
  const name = await what
  if (written) S.toast(opts.done ?? `${name} copied`)
  else S.copyFallback.value = { text: s, what: name, note: opts.note }
  return written
}

/** The CLI and MCP details (/api/agent), read once. `quiet`: a failure is not announced (the copy falls back). */
export async function loadAgentInfo(quiet = false): Promise<import('./pages/runs-api').AgentInfo | null> {
  if (S.agentInfo.value) return S.agentInfo.value
  try {
    S.agentInfo.value = await runsApi.agent()
  } catch (e) {
    if (!quiet) S.toast(`Agent details unavailable: ${(e as Error).message}`, 'error', 6000)
  }
  return S.agentInfo.value
}

/** The welcome view's and the palette's "Agents": copy the MCP connect line, then show what agents ran. */
export async function connectAgent() {
  await copy(loadAgentInfo().then((a) => a?.mcp_add), 'MCP connect line')
  setView('runs')
}

/** Open a run's network (a job's case and edits, a sweep scenario, a tune's best point, a snapshot) in the network
 * view: the server stores it as a snapshot, then the usual ?snapshot= path opens it with its edits undoable. */
export async function openRun(id: string, scenario?: number | null): Promise<boolean> {
  S.openingRun.value = id
  try {
    const o = await runsApi.open(id, scenario)
    setView('network')
    const url = new URL(location.href)
    for (const k of ['run', 'runkind', 'runstate', 'runcase']) url.searchParams.delete(k) // the Runs page's own
    history.replaceState(null, '', url)
    const ok = await openCase(o.case, o.snapshot)
    if (ok) S.toast(`${scenario != null ? `Scenario ${scenario} of the run` : 'The run'} is open: ${o.edits.length} edit${o.edits.length === 1 ? '' : 's'} in the undo history`)
    return ok
  } catch (e) {
    S.toast(`The run could not be opened: ${(e as Error).message}`, 'error', 9000)
    return false
  } finally {
    S.openingRun.value = null
  }
}
// ---- end agents and runs ----------------------------------------------------------------------------------

/** Load generator costs (CSV, MATPOWER .m or PowerWorld .aux) into the session: it switches to "uploaded". */
export async function loadCosts(file: File): Promise<import('./api').CostsPayload | null> {
  const n = S.network.value
  if (!n) return null
  const p = await api.putCosts(n.session, file, file.name) // the caller shows a failure inline
  if (S.network.value?.session !== n.session) return p
  batch(() => {
    S.network.value = { ...n, case: { ...n.case, cost_models: p.cost_models },
      ...(n.imported ? { imported: { ...n.imported, cost_notice: null } } : {}) }
    if (S.wstate.value) S.wstate.value = { ...S.wstate.value, cost_model: p.cost_model }
    S.opf.value = null
  })
  await reloadHistory(n.session, false) // the switch to the uploaded costs is an edit: the list and undo show it
  if (S.activeTool.value === 'opf') await runOPF()
  return p
}
