// Transfer capability with contingencies (the Transfer tool's FCITC) and the Hosting tool: their API calls, payload
// types and state. Both run as server-side jobs (the server's tools/transfer.py); one poll loop per run follows
// progress.
import { effect, signal } from '@preact/signals'
import { call, type Endpoint } from '../api'
import { followJob, lostText } from '../poll'
import * as S from '../store'

export interface TaskJob { kind: string; state: 'running' | 'done' | 'error' | 'cancelled'; done: number; total: number; phase: string
  error: string | null; version: number; elapsed_s: number; stale?: boolean }

export interface ScreenOptions { contingencies: 'n1' | 'imported' | 'none'; monitor_min_kv: number; min_tdf: number; ac_top: number }

// One (element, contingency) limiter: what binds a transfer or a site
export interface Limiter {
  element: string; branch: number | null; kv: number; interface: boolean
  contingency: string; contingency_id: number; ctg_branches: number[]; ctg_gens: number[]
  p0: number | null; limit: number | null; headroom: number | null
}
export interface AcCheck { status: 'converged' | 'collapse' | 'not_located' | 'not_reached' | 'pre_existing' | 'base_diverged'; mw: number | null; solves: number; delta_pct?: number | null; bracket?: [number, number | null] }
export interface AtcRow extends Limiter { rank: number; mw: number | null; otdf: number; ptdf: number; status: 'binding' | 'limiting' | 'pre_existing'; ac: AcCheck | null }
export interface AtcDirection {
  index: number; label: string; fcitc: number | null; pairs: number; limiters: AtcRow[]
  source: { kind: string; id: unknown; label: string }; sink: { kind: string; id: unknown; label: string }
  pre_existing: { count: number; rows: AtcRow[] }; timings: Record<string, number>
}
export interface AtcPayload { state: string; directions: AtcDirection[]; counts: { monitored: number; contingencies: number; skipped: Record<string, number> } }

export interface Site extends Partial<Limiter> { index: number; bus: number; name: string; kv: number; area: number; zone: number; mw: number; capped: boolean
  tdf?: number; ac?: AcCheck; limiter_kv?: number }  // `kv` is the site bus's; `limiter_kv` its limiter's
export interface HostingSide { mw: number[]; capped: boolean[]; element: number[]; contingency: number[]; tdf: (number | null)[]
  median: number; capped_count: number; top: Site[]; ac: { index: number; bus: number; status: AcCheck['status']; mw: number | null; dc_mw: number | null }[] }
export interface HostingPayload {
  state: string; balance: 'gen' | 'load'; max_mw: number; buses: number[]
  counts: { candidates: number; monitored: number; contingencies: number; skipped: Record<string, number>; near_pairs: number; refined: number; pre_existing: number }
  timings: Record<string, number>; gen: HostingSide; load: HostingSide
  options?: Partial<ScreenOptions> & { min_kv?: number } // the options the run used
  elements: Record<string, { element: string; branch: number | null; kv: number }>
  contingencies: Record<string, { contingency: string; contingency_id: number; ctg_branches: number[]; ctg_gens: number[] }>
}
export interface Flows { p: number[]; loading: (number | null)[]; label: string; mw: number }
export interface SiteDetail extends Site { side: 'gen' | 'load'; flows?: Flows; version: number }

type Job<T> = { job: TaskJob; result?: T }

const sid = () => S.network.value!.session

export const atcApi = {
  start: (body: object) => call<Job<AtcPayload>>('POST', `/api/sessions/${sid()}/atc/jobs`, body),
  job: () => call<Job<AtcPayload>>('GET', `/api/sessions/${sid()}/atc/jobs/current`),
  cancel: () => call<Job<AtcPayload>>('DELETE', `/api/sessions/${sid()}/atc/jobs/current`),
  flows: (d: number, rank: number) => call<Flows>('GET', `/api/sessions/${sid()}/atc/flows/${d}/${rank}`),
}
export const hostingApi = {
  start: (body: object) => call<Job<HostingPayload>>('POST', `/api/sessions/${sid()}/hosting/jobs`, body),
  job: () => call<Job<HostingPayload>>('GET', `/api/sessions/${sid()}/hosting/jobs/current`),
  cancel: () => call<Job<HostingPayload>>('DELETE', `/api/sessions/${sid()}/hosting/jobs/current`),
  site: (i: number, side: 'gen' | 'load') => call<SiteDetail>('GET', `/api/sessions/${sid()}/hosting/site/${i}?side=${side}`),
}

// ---- state ------------------------------------------------------------------------------------------------
export const atc = signal<{ payload: AtcPayload; version: number; ends: { source: Endpoint; sink: Endpoint } | null } | null>(null)
export const atcJob = signal<TaskJob | null>(null)
export const atcOptions = signal<ScreenOptions & { both: boolean }>({ contingencies: 'n1', monitor_min_kv: 0, min_tdf: 0.03, ac_top: 3, both: true })
export const atcPick = signal<{ d: number; rank: number } | null>(null)

export const hosting = signal<{ payload: HostingPayload; version: number } | null>(null)
export const hostingJob = signal<TaskJob | null>(null)
export const hostingOptions = signal<ScreenOptions & { min_kv: number; balance: 'gen' | 'load'; max_mw: number }>(
  { contingencies: 'n1', monitor_min_kv: 0, min_tdf: 0.03, ac_top: 10, min_kv: 138, balance: 'gen', max_mw: 3000 })
export const hostingSide = signal<'gen' | 'load'>(new URLSearchParams(location.search).get('side') === 'load' ? 'load' : 'gen')
export const site = signal<SiteDetail | null>(null)
// a run whose poll gave up (poll.ts): the panel shows this with Resume, which follows the job again
export const atcLost = signal<string | null>(null)
export const hostingLost = signal<string | null>(null)

// A result describes the network it was run on: an edit makes it stale, a new case drops it.
let session = ''
effect(() => {
  const net = S.network.value
  if (net && net.session !== session) {
    session = net.session
    atc.value = null; atcJob.value = null; atcPick.value = null; atcLost.value = null
    hosting.value = null; hostingJob.value = null; site.value = null; hostingLost.value = null
    S.hostingMap.value = null
  }
})
// A picked limiter draws its post-contingency flows: they belong to the tool that picked it.
effect(() => {
  const tool = S.activeTool.value
  if (tool !== 'transfer' && atcPick.peek()) { atcPick.value = null; S.pairHighlight.value = null; S.override.value = null }
  if (tool !== 'hosting' && site.peek()) { site.value = null; S.pairHighlight.value = null; S.override.value = null }
})
export const current = (r: { version: number } | null) => !!r && r.version === (S.wstate.value?.version ?? -1)

/** Whether a hosting run screened outages (N-1 or an imported list) or the base case only. */
export const withOutages = (p: HostingPayload) =>
  p.options?.contingencies ? p.options.contingencies !== 'none' : p.counts.contingencies > 0

// The heatmap follows the hosting result and the side shown; `n1` tells the legend whether outages were screened.
effect(() => {
  const h = hosting.value
  const net = S.network.value
  const side = hostingSide.value
  if (!h || !net || !current(h)) { S.hostingMap.value = null; return }
  const v: (number | null)[] = new Array(net.buses.id.length).fill(null)
  h.payload.buses.forEach((b, i) => (v[b] = h.payload[side].mw[i]))
  const map = { values: v, max: h.payload.max_mw, side, n1: withOutages(h.payload) }
  S.hostingMap.value = map
})

// ---- runs -------------------------------------------------------------------------------------------------
async function follow<T>(start: (() => Promise<Job<T>>) | null, poll: () => Promise<Job<T>>, job: typeof atcJob, lost: typeof atcLost,
  latest: () => boolean): Promise<Job<T> | null> {
  const session = S.network.value?.session
  const run = () => latest() && S.network.value?.session === session // a case switch ends the run
  lost.value = null
  let first: Job<T> | undefined
  if (start) {
    try {
      first = await start()
    } catch (e) {
      S.toast(`${(e as Error).message}`, 'error', 6000)
      return null
    }
    if (!run()) return null // a case switch landed while it started: the new session's panel stays clear
    job.value = first.job
  }
  const r = await followJob({ first, poll, running: (p) => p.job.state === 'running', every: () => 300, alive: run, onView: (p) => (job.value = p.job) })
  if (!r) return null
  if ('lost' in r) { lost.value = lostText(r.lost); return null }
  return r.view
}

let atcRun = 0
let atcAsked: AtcEnds | null = null // the run's first direction: the source and sink its result is for
export async function runAtc(directions: { source: Endpoint; sink: Endpoint }[]) {
  const run = ++atcRun
  const o = atcOptions.value
  atcPick.value = null
  S.pairHighlight.value = null
  S.override.value = null
  atcAsked = directions[0] ?? null
  const body = { directions, contingencies: o.contingencies, monitor_min_kv: o.monitor_min_kv, min_tdf: o.min_tdf, ac_top: o.ac_top, limit: 40 }
  takeAtc(await follow(() => atcApi.start(body), atcApi.job, atcJob, atcLost, () => run === atcRun))
}
/** Follow the session's transfer-capability job again after its poll gave up. */
export async function resumeAtc() {
  const run = ++atcRun
  takeAtc(await follow(null, atcApi.job, atcJob, atcLost, () => run === atcRun))
}
function takeAtc(p: Job<AtcPayload> | null) {
  if (!p) return
  if (p.job.state === 'error') S.toast(`Transfer capability failed: ${p.job.error}`, 'error', 8000)
  else if (p.result) atc.value = { payload: p.result, version: p.job.version, ends: atcAsked }
}

type AtcEnds = { source: Endpoint; sink: Endpoint }
const sameEnd = (a: Endpoint, b: { kind: string; id: number } | null) => !!b && a.kind === b.kind && a.id === b.id
/** Whether a transfer-capability result is for the source and sink shown (its first direction's). */
export function forEnds(r: { ends: AtcEnds | null } | null, ends = S.transferEnds.value) {
  return !!r?.ends && sameEnd(r.ends.source, ends.source) && sameEnd(r.ends.sink, ends.sink)
}
// A limiter picked from an FCITC result shows that pair's post-contingency flows on the map: once the ends move off the
// result's (it is then hidden, tools/transfer.tsx), the pick and its map overlay go with it.
effect(() => {
  const ends = S.transferEnds.value
  if (atcPick.peek() && !forEnds(atc.peek(), ends)) {
    atcPick.value = null
    if (S.pairHighlight.peek()?.tool === 'transfer') S.pairHighlight.value = null
    S.override.value = null
  }
})
export async function cancelAtc() {
  atcRun++
  atcJob.value = null
  atcLost.value = null
  try { await atcApi.cancel() } catch { /* nothing running */ }
}

export async function pickAtc(d: number, rank: number | null) {
  const a = atc.value
  const row = rank == null ? undefined : a?.payload.directions[d]?.limiters[rank - 1]
  if (!a || !row || rank == null || (atcPick.value?.d === d && atcPick.value?.rank === rank)) {
    atcPick.value = null
    S.pairHighlight.value = null
    S.override.value = null
    return
  }
  atcPick.value = { d, rank }
  S.pairHighlight.value = { tool: 'transfer', element: row.branch != null ? [row.branch] : [], outage: row.ctg_branches }
  const session = sid()
  try {
    const f = await atcApi.flows(d, rank)
    if (atcPick.value?.d !== d || atcPick.value?.rank !== rank || atc.value !== a || sid() !== session) return
    S.override.value = { p: f.p, loading: f.loading, label: `${a.payload.directions[d].label} at ${f.mw} MW, ${row.contingency_id < 0 ? 'base case' : `${f.label} out`}` }
  } catch (e) {
    S.toast(`Limiter flows failed: ${(e as Error).message}`, 'error')
  }
}

let hostRun = 0
export async function runHosting() {
  const run = ++hostRun
  site.value = null
  S.pairHighlight.value = null
  S.override.value = null
  const o = hostingOptions.value
  takeHosting(await follow(() => hostingApi.start({ ...o, limit: 25 }), hostingApi.job, hostingJob, hostingLost, () => run === hostRun))
}
/** Follow the session's hosting job again after its poll gave up. */
export async function resumeHosting() {
  const run = ++hostRun
  takeHosting(await follow(null, hostingApi.job, hostingJob, hostingLost, () => run === hostRun))
}
function takeHosting(p: Job<HostingPayload> | null) {
  if (!p) return
  if (p.job.state === 'error') S.toast(`Hosting failed: ${p.job.error}`, 'error', 8000)
  else if (p.result) {
    hosting.value = { payload: p.result, version: p.job.version }
    S.contour.value = 'hosting'
  }
}
export async function cancelHosting() {
  hostRun++
  hostingJob.value = null
  hostingLost.value = null
  try { await hostingApi.cancel() } catch { /* nothing running */ }
}

let siteSeq = 0
export async function pickSite(i: number | null): Promise<SiteDetail | null> {
  const seq = ++siteSeq // the latest click wins, whatever order the replies come in
  const side = hostingSide.value
  if (i == null || (site.value?.index === i && site.value.side === side)) {
    site.value = null
    S.pairHighlight.value = null
    S.override.value = null
    return null
  }
  const asked = { session: sid(), hosting: hosting.value }
  try {
    const d = await hostingApi.site(i, side)
    if (seq !== siteSeq || sid() !== asked.session || hosting.value !== asked.hosting) return null
    site.value = d
    S.pairHighlight.value = { tool: 'hosting', element: d.branch != null ? [d.branch] : [], outage: d.ctg_branches ?? [] }
    S.override.value = d.flows ? { p: d.flows.p, loading: d.flows.loading,
      label: `${d.name} ${side === 'gen' ? 'injecting' : 'drawing'} ${d.flows.mw} MW, ${d.contingency_id != null && d.contingency_id < 0 ? 'base case' : `${d.flows.label} out`}` } : null
    return d
  } catch (e) {
    S.toast(`Site details failed: ${(e as Error).message}`, 'error')
    return null
  }
}

export const AC_LABEL: Record<AcCheck['status'], string> = {
  converged: 'AC', collapse: 'AC collapse', not_located: 'AC not located', not_reached: 'AC not reached', pre_existing: 'AC pre-existing', base_diverged: 'AC diverged',
}
// The AC check as a chip label: the limit in MW where the search found one, the bracket the limit lies in where the
// solves ran out first (`not_located`, docs/hosting.md)
const mwText = (x: number) => Math.round(x).toLocaleString('en-US')
export const acText = (a: AcCheck) => a.status === 'not_located' && a.bracket
  ? `${AC_LABEL[a.status]}: ${a.bracket[1] == null ? `over ${mwText(a.bracket[0])}` : `${mwText(a.bracket[0])}–${mwText(a.bracket[1])}`} MW`
  : `${AC_LABEL[a.status]}${a.mw != null && (a.status === 'converged' || a.status === 'collapse') ? ` ${mwText(a.mw)} MW` : ''}`
