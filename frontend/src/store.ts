// Application state as signals. The map (map/map.ts) and the panels (ui/, tools/) both read from here;
// actions.ts is the only writer for server-backed state.
import { computed, effect, signal } from '@preact/signals'
import type { Approx, CaseInfo, CtgPayload, HistoryView, Network, OPFPayload, PTDFPayload, Result, WorkState } from './api'
import { busValueProviders, type BusValues, caseKindOf, registerBusValues } from './ext/providers'
import { DEFAULT_THEME, type Mode, type ModePref, type ThemeId, THEMES } from './themes/themes'

// A tool's id (tools/registry.ts): the core's, or one a UI extension registers.
export type ToolId = string
// The line colouring: the core's 'loading' | 'kv' | 'delta' | 'ptdf' | 'price', or one an extension registers
// (ext/providers.ts registerColorMode). The contour: 'none' | 'voltage' | 'lmp' | 'angle' | 'hosting', or a registered one.
export type ColorMode = string
export type ContourMode = string
export type Selection = { kind: 'branch'; id: number } | { kind: 'sub'; id: number } | null

const KEY_THEME = 'chatlmp-theme'
const KEY_MODE = 'chatlmp-mode'

// A value saved before the project's rename sits under the earlier prefix (packages/solver/src/chatlmp/legacy.py):
// still read.
function stored(key: string): string | null {
  try { return localStorage.getItem(key) ?? localStorage.getItem(key.replace(/^chatlmp-/, 'grid-studio-')) } catch { return null }
}
export function store(key: string, v: string) {
  try { localStorage.setItem(key, v) } catch { /* storage unavailable */ }
}

const qs = new URLSearchParams(location.search)
/** A link's query parameter if it is one of `allowed` (in any case), else `fallback`: a hand-typed link never puts a
 * value the server refuses into the state (a bad one would fail every request after it). */
function param<T extends string>(key: string, allowed: readonly T[], fallback: T): T {
  const v = qs.get(key)?.toLowerCase() ?? ''
  return (allowed as readonly string[]).includes(v) ? (v as T) : fallback
}
const kvParam = Number(qs.get('monitor_kv') || NaN)
const linkKv = Number.isFinite(kvParam) && kvParam >= 0
const initialTheme = (qs.get('theme') || stored(KEY_THEME) || DEFAULT_THEME) as ThemeId
const initialMode = (qs.get('mode') || stored(KEY_MODE) || 'auto') as ModePref

export const themeId = signal<ThemeId>(THEMES.some((t) => t.id === initialTheme) ? initialTheme : DEFAULT_THEME)
export const modePref = signal<ModePref>(['light', 'dark', 'auto'].includes(initialMode) ? initialMode : 'auto')
const media = window.matchMedia('(prefers-color-scheme: dark)')
export const systemDark = signal(media.matches)
media.addEventListener?.('change', (e) => (systemDark.value = e.matches))
export const mode = computed<Mode>(() => (modePref.value === 'auto' ? (systemDark.value ? 'dark' : 'light') : modePref.value))

export const cases = signal<CaseInfo[]>([])
// Whether the API serves a basemap archive (`/api/health`, read before the map is made): without one the maps draw
// on a plain ground and never request tiles that could only 404.
export const basemap = signal(false)
export const caseId = signal<string>(qs.get('case') || '') // '' until a case opens: boot takes the API's default
export const network = signal<Network | null>(null)
export const wstate = signal<WorkState | null>(null)
export const result = signal<Result | null>(null)
export const baseline = signal<Result | null>(null) // the solve before the latest edit (for Δ views)
export const acFailure = signal<Result | null>(null) // last AC solve that diverged (map keeps the last solution)
export const history = signal<HistoryView>({ undo: [], redo: [], version: 0 })
export const approximations = signal<Approx[]>([])
export const solveMode = signal<'dc' | 'ac'>(param('solve', ['dc', 'ac'], 'ac'))

// a link's ?tool= names a tool before the tools register: main.tsx drops one that never did (`settleTool`)
export const activeTool = signal<ToolId>(qs.get('tool') || 'solve')
export const panelOpen = signal(true)
export const inspectorOpen = signal(true)
export const selection = signal<Selection>(null)
export const colorMode = signal<ColorMode>('loading')
export const contour = signal<ContourMode>('none')
export const animate = signal(!window.matchMedia('(prefers-reduced-motion: reduce)').matches && qs.get('animate') !== '0')
export const showLabels = signal(true)

export const ptdf = signal<PTDFPayload | null>(null)
export const transferEnds = signal<{ source: { kind: string; id: number; label: string } | null; sink: { kind: string; id: number; label: string } | null }>({ source: null, sink: null })
export const pickTarget = signal<'source' | 'sink' | null>(null)
export const ctg = signal<CtgPayload | null>(null)
export const ctgSelected = signal<number | null>(null)
export const ctgProgress = signal<{ done: number; total: number } | null>(null)
export const ctgEstimate = signal<import('./api').CtgEstimate | null>(null)
// the N-1 job's poll gave up (poll.ts): the panel shows this and offers Resume
export const ctgLost = signal<string | null>(null)
export const opf = signal<OPFPayload | null>(null)
// The OPF tool's mode: the base-case DC-OPF, or the security-constrained dispatch (N-1 rows, reserves).
export const opfMode = signal<'base' | 'scopf'>(qs.get('opf') === 'scopf' ? 'scopf' : 'base')
export const scopfOptions = signal<import('./api').ScopfOptions>({ contingencies: 'n1', reserves: param('reserves', ['off', 'fixed', 'asdc'], 'off'),
  reference: 'slack', penalty: null, monitor_min_kv: linkKv ? kvParam : 0 })

/** The voltage classes the security-constrained mode can monitor from: the case's classes from 60 kV up, past the
 * lowest ("All" covers that one). */
export function monitorLevels(kv: number[]): number[] {
  return [...new Set(kv)].filter((v) => v >= 60).sort((a, b) => a - b).slice(1)
}
// Below 345 kV the public models are not N-1 secure, so monitoring every class leaves pairs on penalty slack and
// penalty prices set λ: the mode monitors 345 kV and up by default, as the time series does. A case with no class
// that high monitors every rated branch: its top class alone can be a handful of branches, and the result says when
// pairs sit on penalty slack.
export const BULK_KV = 345
export const defaultMonitorKv = (kv: number[]) => monitorLevels(kv).find((v) => v >= BULK_KV) ?? 0
// Each case opens at its own default (a link's ?monitor_kv= holds for the case it opens); a pick in the panel holds
// until another case opens.
let monitorCase: string | null = null
let keepLinkKv = linkKv
effect(() => {
  const net = network.value
  if (!net || net.case.id === monitorCase) return
  monitorCase = net.case.id
  if (keepLinkKv) { keepLinkKv = false; return }
  const o = scopfOptions.peek()
  const kv = defaultMonitorKv(net.buses.kv)
  if (o.monitor_min_kv !== kv) scopfOptions.value = { ...o, monitor_min_kv: kv }
})
export const scopfProgress = signal<{ iteration: number; rows: number; violations: number } | null>(null)
// The binding pair picked in the SCOPF table: its monitored element and the contingency's elements on the map.
export const scopfPair = signal<{ index: number; element: number[]; outage: number[] } | null>(null)
// Flows drawn instead of the solution's (post-contingency view); cleared whenever the state changes.
export const override = signal<{ p: number[]; loading: (number | null)[]; label: string } | null>(null)
// The hosting heatmap (tools/hosting.tsx): MW per bus (null: not a candidate), drawn as the 'hosting' contour.
export const hostingMap = signal<{ values: (number | null)[]; max: number; side: 'gen' | 'load'; n1?: boolean } | null>(null)
// A limiter a tool picks (Transfer, Hosting): the monitored element in the overload colour, the contingency's
// elements in the highlight colour, while that tool is open.
export const pairHighlight = signal<{ tool: ToolId; element: number[]; outage: number[] } | null>(null)
// Branches a tool asks the map to highlight while it is the active tool (e.g. a constraint's circuits).
export const branchHighlight = signal<{ tool: ToolId; branches: number[] } | null>(null)
// Points (and dashed links) a tool draws over the network while it is the active tool (e.g. a station, candidate
// positions for it and a placed pin). A role is drawn as its registered style (ext/providers.ts registerOverlayRole);
// `n` labels a point.
export type OverlayRole = string
export interface OverlayPoint { lon: number; lat: number; role: OverlayRole; n?: string }
export const overlay = signal<{ tool: ToolId; points: OverlayPoint[]; links: [number, number][][] } | null>(null)

// ---- the open case's kind (ext/providers.ts registerCaseKind; none registered for 'grid') -------------------------
export const caseKind = computed(() => caseKindOf(network.value))
/** Whether the open case takes edits (the edit list, the hand-off): every kind but one that says it does not. */
export const editable = computed(() => !!network.value && caseKind.value?.editable !== false)

// Bus values on the map: the first registered provider that answers (ext/providers.ts registerBusValues), such as the
// OPF's LMPs (order 50) or values a tool or a kind of case puts there.
registerBusValues({ id: 'opf', order: 50, values: () => (opf.value ? { kind: 'lmp', v: opf.value.bus.lmp } : null) })
export const busValues = computed<BusValues | null>(() => {
  for (const p of busValueProviders.all()) {
    const v = p.values()
    if (v) return v
  }
  return null
})

// ---- the edit list (ui/edit-list.tsx) and the inspectors' editors (ui/inspector-edits.tsx) ----------------------
export const editsOpen = signal(false)
// edit requests in flight (an edit, an undo or redo, an edit-list rewrite): the list and the inspectors' editors wait
export const editing = signal(0)
// the edit last taken off the list, so it can be put back where it was (cleared by the next edit, undo or redo)
export const removedEdit = signal<{ op: Record<string, unknown>; index: number; label: string } | null>(null)
// the selected element's editable attributes, now and in the case, for one session and history version
export const elementInfo = signal<{ key: string; data: import('./api').ElementsPayload } | null>(null)

/** The active edits: the undo history after its last reset, each with its index in the history. */
export const activeEdits = computed(() => {
  const undo = history.value.undo
  let from = 0
  undo.forEach((e, i) => { if (e.op.op === 'reset') from = i + 1 })
  return undo.slice(from).map((entry, j) => ({ i: from + j, entry }))
})

/** An edit's label: the history's own, except that a removed unit or load is named as it read before it went ("Remove
 * unit 1-1 at Glen Rose 2 G0 (nuclear)", where the op's label has only its key). */
export function entryLabel(e: import('./api').HistoryEntry): string {
  const name = e.target?.name
  if (e.op.op === 'remove' && name && (e.target!.kind === 'gen' || e.target!.kind === 'load') && /^(Unit|Load) /.test(name)) {
    return `Remove ${name[0].toLowerCase()}${name.slice(1)}`
  }
  return e.plain ?? e.label
}

/** What the edits changed, for the map's marks: branches whose parameters an edit set (a status edit is drawn as open
 * already), and the substations with an edited unit, load or bus load. An element an edit added has a mark of its own
 * (map/map.ts, `user`), so its add sets none here. */
export const editedMarks = computed(() => {
  const branches = new Set<number>()
  const subs = new Set<number>()
  const net = network.value
  const tp = topo.value
  if (!net || !tp) return { branches, subs }
  const loads = net.loads
  for (const { entry: e } of activeEdits.value) {
    const t = e.target
    if (!t || t.row < 0) continue
    const attrs = Object.keys(e.values ?? {})
    if (!attrs.length) continue // an add: drawn as added
    if (t.kind === 'branch' && attrs.some((a) => a !== 'on')) branches.add(t.row)
    else if (t.kind === 'gen' && t.row < net.gens.bus.length) subs.add(tp.busSub[net.gens.bus[t.row]])
    else if (t.kind === 'bus' && t.row < tp.busSub.length) subs.add(tp.busSub[t.row])
    else if (t.kind === 'load' && loads && t.row < loads.bus.length) subs.add(tp.busSub[loads.bus[t.row]])
  }
  return { branches, subs }
})

export const busy = signal<string | null>(null)
export const toasts = signal<{ id: number; text: string; tone: 'info' | 'warn' | 'error' }[]>([])
export const lastEdit = signal<{ label: string; ms: number; t: number } | null>(null)
export const helpOpen = signal(false)
export const paletteOpen = signal(false)
export const themeMenuOpen = signal(false)
// "Open case…" (ui/open-case.tsx): the file list, or one upload's import report
export const openCaseDialog = signal<{ report?: string } | null>(null)
// A copy the browser refused (ui/copy-dialog.tsx): the text to copy by hand, what it is, and a line about what did happen
export const copyFallback = signal<{ text: string; what: string; note?: string } | null>(null)

let toastId = 0
export function toast(text: string, tone: 'info' | 'warn' | 'error' = 'info', ms = 3800) {
  const id = ++toastId
  toasts.value = [...toasts.value, { id, text, tone }]
  setTimeout(() => (toasts.value = toasts.value.filter((t) => t.id !== id)), ms)
}

export function setTheme(id: ThemeId) {
  themeId.value = id
  store(KEY_THEME, id)
}
export function setModePref(m: ModePref) {
  modePref.value = m
  store(KEY_MODE, m)
}

// ---- derived topology: substations (co-located buses) and drawable branches ----------------------------
export interface Sub { idx: number; key: number; name: string; lon: number; lat: number; buses: number[]; kv: number; area: number }

function buildTopo(net: Network) {
  const subByKey = new Map<number, Sub>()
  const busSub = new Int32Array(net.buses.id.length)
  const subs: Sub[] = []
  net.buses.id.forEach((_, i) => {
    const key = net.buses.sub[i]
    let s = subByKey.get(key)
    if (!s) {
      s = { idx: subs.length, key, name: net.subs[String(key)] || net.buses.name[i], lon: net.buses.lon[i], lat: net.buses.lat[i], buses: [], kv: 0, area: net.buses.area[i] }
      subByKey.set(key, s)
      subs.push(s)
    }
    s.buses.push(i)
    s.kv = Math.max(s.kv, net.buses.kv[i])
    busSub[i] = s.idx
  })
  // Branches whose ends sit in different substations are drawn; parallel circuits get offsets.
  const drawn: number[] = []
  const offset = new Float32Array(net.branches.f.length)
  const pairCount = new Map<string, number[]>()
  net.branches.f.forEach((f, k) => {
    const a = busSub[f]
    const b = busSub[net.branches.t[k]]
    if (a === b) return
    drawn.push(k)
    const key = a < b ? `${a}-${b}` : `${b}-${a}`
    const list = pairCount.get(key) || []
    list.push(k)
    pairCount.set(key, list)
  })
  // MapLibre offsets a line to the right of its own direction, and a branch is drawn from its from-end station: a
  // circuit drawn against its group's reference direction (lower station index first) takes the opposite sign, so
  // the circuits fan out instead of landing on one another
  for (const list of pairCount.values()) {
    if (list.length < 2) continue
    list.forEach((k, i) => {
      const along = busSub[net.branches.f[k]] < busSub[net.branches.t[k]] ? 1 : -1
      offset[k] = (i - (list.length - 1) / 2) * along
    })
  }
  const internal = net.branches.f.map((f, k) => busSub[f] === busSub[net.branches.t[k]])
  return { subs, busSub, drawn, offset, internal }
}

/** A station's index in `topo.subs` for payload `net`: stations are numbered by their first bus's appearance. */
export function subIndex(net: Network, key: number): number {
  const seen = new Set<number>()
  for (const k of net.buses.sub) {
    if (k === key) return seen.size
    seen.add(k)
  }
  return -1
}

// A network patch (a derate: actions.ts applyEdit) gives a new payload object over the same arrays: the stations and the
// drawn branches stay as they were, so the map and every reader of them see no change.
let topoMemo: { buses: Network['buses']; branches: Network['branches']; subs: Network['subs']; value: ReturnType<typeof buildTopo> } | null = null
export const topo = computed(() => {
  const net = network.value
  if (!net) return null
  if (topoMemo && topoMemo.buses === net.buses && topoMemo.branches === net.branches && topoMemo.subs === net.subs) return topoMemo.value
  const value = buildTopo(net)
  topoMemo = { buses: net.buses, branches: net.branches, subs: net.subs, value }
  return value
})

/** Wind and solar availability as a share of nameplate: the session's own setting, else what the case dispatches. The
 * Solve and OPF panels' sliders start from it (the slider sets an absolute share). */
export function windShare(): number {
  const net = network.value
  const st = wstate.value
  if (!net || !st) return 0
  if (st.renewables != null) return st.renewables
  let p = 0, np = 0
  net.gens.fuel.forEach((f, g) => { if (f === 'wind' || f === 'solar') { p += st.pmax[g]; np += net.gens.nameplate[g] } })
  return np > 0 ? p / np : 0
}

export function branchName(k: number): string {
  const net = network.value
  if (!net) return `Branch ${k}`
  const named = caseKind.value?.branchName
  if (named) return named(net, k)
  const b = net.branches
  return `${net.buses.name[b.f[k]]} – ${net.buses.name[b.t[k]]}${b.ckt[k] !== '1' ? ` #${b.ckt[k]}` : ''}`
}

// ---- app shell: the welcome view, case loading and its failures (ui/App.tsx) -----------------------------
const KEY_WELCOME = 'chatlmp-welcome'
// First visit only, and never over a deep link (?case=, ?view=, ?tool=, ?snapshot=): those go straight to the studio.
export const welcomeOpen = signal(!['case', 'view', 'tool', 'snapshot'].some((k) => qs.has(k)) && stored(KEY_WELCOME) !== 'seen')
export function closeWelcome() {
  welcomeOpen.value = false
  store(KEY_WELCOME, 'seen')
}
export const loadingCase = signal<string | null>(null) // the case a session is being built for
export const caseError = signal<{ id: string; message: string } | null>(null) // the last case that failed to open
// the open session the server no longer has (an API restart, or its store closed it): the UI offers to reopen it
export const sessionLost = signal<{ session: string; caseId: string; edits: Record<string, unknown>[] } | null>(null)
export const bootError = signal<string | null>(null) // the case list could not be fetched (API down)

// ---- agents and runs (pages/runs.tsx, the welcome view's Agents action, the palette) ------
// How to drive this install from an agent (GET /api/agent): the CLI and the line that connects an MCP client.
export const agentInfo = signal<import('./pages/runs-api').AgentInfo | null>(null)
// The run whose network is being opened from the Runs page (its button shows the wait).
export const openingRun = signal<string | null>(null)
// ---- end agents and runs ----------------------------------------------------------------------------------
