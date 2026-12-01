// The Build tool's state, defaults and requests (tools/build.tsx; docs/flexibility.md, "The Build tool"): names and bus
// numbers free in the network on screen; a new line's or transformer's parameters from the payload's typical table
// (the case's own rows where it gives them, else Chat LMP's public table: the solver's model/typical.py), with the row's
// source; a unit's energy cost from the studio fuel table; and each edit, sent through actions.ts, with its outcome kept
// for the panel's before/after line: what it added, removed and islanded, the solve before and after it, and the DC-OPF's
// load-weighted LMP on each side when that is on. Elements are held by key (their PyPSA name), never by row: an add or a
// remove moves rows.
import { signal } from '@preact/signals'
import { api, ApiError, type EditPayload, type Network, type Summary, type TypicalBank, type TypicalLine } from '../api'
import * as A from '../actions'
import * as S from '../store'
import { getMap, mapReady } from '../map/map'
import { theme } from '../themes/themes'

export const KV_CLASSES = [765, 500, 345, 230, 161, 138, 115, 69]
// the unit form's fuels: `storage` adds a unit that charges and discharges (pmin = −pmax, no state of charge)
export const FUELS: [string, string][] = [['gas', 'Gas'], ['solar', 'Solar'], ['wind', 'Wind'], ['storage', 'Battery storage'], ['coal', 'Coal'],
  ['nuclear', 'Nuclear'], ['hydro', 'Hydro'], ['oil', 'Oil'], ['biomass', 'Biomass'], ['other', 'Other']]

// ---- what the panel is working on --------------------------------------------------------------------------------
export type Mode = 'add' | 'connect'
export const mode = signal<Mode>('add')
// Add: a station (by one of its buses' keys) or a point on empty map; Connect: the two ends, stations by a bus key
export const target = signal<{ kind: 'sub'; bus: string } | { kind: 'map'; lon: number; lat: number } | null>(null)
export const ends = signal<{ a: string | null; b: string | null }>({ a: null, b: null })
// a DC-OPF before and after each change, for the load-weighted LMP in the before/after line (on by default below 5,000
// buses)
export const priceOn = signal<boolean | null>(null)

export function reset() {
  mode.value = 'add'
  target.value = null
  ends.value = { a: null, b: null }
  outcome.value = null
}

/** The station a bus key sits in now (its index in S.topo.subs), or -1 once it is gone. */
export function subOf(busKey: string | null): number {
  const net = S.network.value
  const tp = S.topo.value
  if (!busKey || !net || !tp) return -1
  const b = net.buses.key?.indexOf(busKey) ?? -1
  return b >= 0 ? tp.busSub[b] : -1
}

/** A station's handle that survives the payload's re-fetch: its highest-voltage bus's key. */
export function subKey(idx: number): string | null {
  const net = S.network.value
  const s = S.topo.value?.subs[idx]
  if (!net || !s) return null
  return net.buses.key?.[[...s.buses].sort((a, b) => net.buses.kv[b] - net.buses.kv[a])[0]] ?? null
}

// ---- names and numbers -------------------------------------------------------------------------------------------
/** `name` if no element of the kind has it, else `name (2)`, `name (3)`, … */
export function unique(taken: string[] | undefined, name: string): string {
  const used = new Set(taken ?? [])
  if (!used.has(name)) return name
  for (let i = 2; ; i++) if (!used.has(`${name} (${i})`)) return `${name} (${i})`
}

/** The first of `stem 1`, `stem 2`, … that no element of the kind has. */
export function nextName(taken: string[] | undefined, stem: string): string {
  const used = new Set(taken ?? [])
  for (let i = 1; ; i++) if (!used.has(`${stem} ${i}`)) return `${stem} ${i}`
}

export const freeBusNumber = (net: Network) => net.buses.id.reduce((m, x) => Math.max(m, x), 0) + 1

// ---- geometry ----------------------------------------------------------------------------------------------------
export function km(a: { lon: number; lat: number }, b: { lon: number; lat: number }): number {
  const r = Math.PI / 180
  const h = Math.sin(((b.lat - a.lat) * r) / 2) ** 2 + Math.cos(a.lat * r) * Math.cos(b.lat * r) * Math.sin(((b.lon - a.lon) * r) / 2) ** 2
  return 2 * 6371 * Math.asin(Math.sqrt(h))
}

export function nearestSub(lon: number, lat: number): { idx: number; km: number } | null {
  const tp = S.topo.value
  if (!tp?.subs.length) return null
  let best = -1, d = Infinity
  for (const s of tp.subs) {
    const x = km({ lon, lat }, s)
    if (x < d) { d = x; best = s.idx }
  }
  return { idx: best, km: d }
}

// ---- typical parameters ------------------------------------------------------------------------------------------
const logDist = (a: number, b: number) => Math.abs(Math.log(Math.max(a, 0.1) / Math.max(b, 0.1)))

/** The typical line for a kV: its class's row, or the nearest class's (`nearest`: the kV is not a class of the table). */
export function lineType(net: Network, kv: number): { row: TypicalLine; nearest: boolean } | null {
  const rows = net.typical?.lines ?? []
  if (!rows.length) return null
  const row = rows.reduce((a, b) => (logDist(b.kv, kv) < logDist(a.kv, kv) ? b : a))
  return { row, nearest: Math.abs(row.kv - kv) > 0.5 }
}

export function bankType(net: Network, hv: number, lv: number): TypicalBank | null {
  const rows = net.typical?.transformers ?? []
  if (!rows.length) return null
  return rows.reduce((a, b) => (logDist(b.hv, hv) + logDist(b.lv, lv) < logDist(a.hv, hv) + logDist(a.lv, lv) ? b : a))
}

// `rate` null: no typical rating (a line below the table's lowest class); `nearest`: the kV is not a class of the table
export interface BranchDefaults { kind: 'line' | 'transformer'; r: number; x: number; b: number; rate: number | null; label: string
  source: string; nearest: boolean; kv: [number, number] }

const round = (v: number, d: number) => Math.round(v * 10 ** d) / 10 ** d

/** A new branch between buses `f` and `t` (rows in the payload): a line of `length` km between equal voltages, per unit
 * on the system base from the table's per-km values at the from bus's kV; a transformer between two, its bank's X on
 * its own base moved to the system base. A line at a kV between the table's classes takes the nearest class's conductor
 * with its rating scaled to the kV (the same ampacity: √3·kV·A); below the lowest class there is no typical rating. */
export function branchDefaults(net: Network, f: number, t: number, length: number): BranchDefaults | null {
  const kf = net.buses.kv[f], kt = net.buses.kv[t]
  const base = net.case.base_mva || 100
  if (Math.abs(kf - kt) < 0.5) {
    const lt = lineType(net, kf)
    if (!lt) return null
    const zb = (kf * kf) / base
    const L = Math.max(length, 0.1)
    const lowest = Math.min(...(net.typical?.lines ?? []).map((r) => r.kv))
    const rate = !lt.nearest ? lt.row.rate : kf < lowest ? null : round((lt.row.rate * kf) / lt.row.kv, 0)
    return { kind: 'line', r: round((lt.row.r * L) / zb, 6), x: round(Math.max((lt.row.x * L) / zb, 1e-6), 6), b: round(lt.row.b * 1e-6 * L * zb, 5),
      rate, label: `${F0(lt.row.kv)} kV line · ${lt.row.label}`, source: lt.row.source, nearest: lt.nearest, kv: [kf, kt] }
  }
  const hv = Math.max(kf, kt), lv = Math.min(kf, kt)
  const bk = bankType(net, hv, lv)
  if (!bk) return null
  const x = (bk.x * base) / bk.mva
  return { kind: 'transformer', r: round(x / bk.xr, 6), x: round(x, 6), b: 0, rate: bk.mva,
    label: `${F0(bk.hv)}/${F0(bk.lv)} kV · ${bk.label}, X ${bk.x} pu on its own base, X/R ${bk.xr}`, source: bk.source,
    nearest: Math.abs(bk.hv - hv) > 0.5 || Math.abs(bk.lv - lv) > 0.5, kv: [kf, kt] }
}

const F0 = (v: number) => (Math.abs(v - Math.round(v)) < 0.05 ? String(Math.round(v)) : v.toFixed(1))

/** The studio fuel table's energy cost for a unit of this fuel and size (null when the payload has no table). */
export function fuelCost(net: Network, fuel: string, pmax: number): number | null {
  const f = net.typical?.fuel
  if (!f) return null
  if (fuel === 'gas') return round(f.gas.floor + f.gas.premium * Math.exp(-Math.max(pmax, 1) / f.gas.scale_mw), 2)
  return f.cost[fuel] ?? f.cost.other ?? null
}

// ---- an edit and what it did -------------------------------------------------------------------------------------
export interface Outcome {
  label: string; version: number // the history version after it: the line shows only while nothing else has moved it
  before: Summary | null; after: Summary | null; diverged: boolean
  price: [Price, Price] | null // the DC-OPF's load-weighted LMP before and after (when that is on)
  // the overloaded branches (by key) the change added and relieved, and how many are over after it (with both solves)
  overloads: { added: string[]; relieved: string[]; after: number } | null
  islanded: { buses: string[]; load_mw: number } | null; added: Record<string, string[]>; removed: Record<string, string[]>
}
export const outcome = signal<Outcome | null>(null)

/** One side's price: the load-weighted LMP, or why there is none (`infeasible`: the DC-OPF found no dispatch that meets
 * the load, the server's 409; otherwise the solve failed, `error` saying how). */
export type Price = { lmp: number } | { lmp: null; infeasible: boolean; error: string }

let priceAt: { session: string; version: number; value: Price } | null = null

/** The DC-OPF's load-weighted LMP for the state on screen (once per state version): the mean price the load pays. Not
 * λ, the reference bus's price: an edit that moves or empties the reference (removing its unit or bus) changes which
 * bus λ is, and λ before and after would be two different buses' prices. */
async function priceNow(): Promise<Price> {
  const n = S.network.value
  const v = S.wstate.value?.version
  if (!n || v == null) return { lmp: null, infeasible: false, error: 'no session' }
  if (priceAt && priceAt.session === n.session && priceAt.version === v) return priceAt.value
  let value: Price
  try {
    value = { lmp: (await api.opf(n.session)).summary.lmp_load_weighted }
  } catch (e) {
    value = { lmp: null, infeasible: e instanceof ApiError && e.status === 409, error: (e as Error).message }
  }
  priceAt = { session: n.session, version: v, value }
  return value
}

/** The branches over their rating in the solution on screen, by key (a change moves rows, keys stay): over 100% as the
 * server counts an overload (the solver's session.violation_counts). */
function overloaded(): string[] {
  const r = S.result.value
  const net = S.network.value
  if (!r?.converged || !net) return []
  const out: string[] = []
  r.branch.loading.forEach((l, k) => { if (l != null && l > 100 + 1e-9) out.push(net.branches.key?.[k] ?? `row ${k}`) })
  return out
}

export const priceWanted = () => priceOn.value ?? (S.network.value?.case.buses ?? 0) < 5000

/** Send one op (a Build form, an inspector's Remove) and keep what it did; a refusal comes back as text for the form.
 * After a change that added or removed an element the lines show the Δ since the edit, and what it added pulses. The
 * whole of it counts as an edit in flight (S.editing), the price before it included, so no other edit is sent from a
 * payload position this one is about to move. */
export async function send(op: Record<string, unknown>): Promise<{ ok: true; p: EditPayload } | { ok: false; error: string }> {
  S.editing.value++
  try {
    return await sendNow(op)
  } finally {
    S.editing.value--
  }
}

async function sendNow(op: Record<string, unknown>): Promise<{ ok: true; p: EditPayload } | { ok: false; error: string }> {
  const before = S.result.value?.summary ?? null
  const over0 = overloaded()
  const wantPrice = priceWanted()
  const price0 = wantPrice ? await priceNow() : null
  let p: EditPayload | undefined
  try {
    p = await A.edit(op, { raise: true })
  } catch (e) {
    return { ok: false, error: (e as Error).message }
  }
  if (!p) return { ok: false, error: 'The session is gone: reopen the case' }
  // the edit's reply is on screen (the network re-fetched if it moved rows): its overloads, by key, against the ones before
  const over1 = before && p.result?.converged ? overloaded() : null
  const st = p.structure ?? { added: {}, removed: {} }
  const structural = Object.keys(st.added).length > 0 || Object.keys(st.removed).length > 0
  if (structural && p.result?.converged) S.colorMode.value = 'delta'
  if (structural) pulseAdded(st.added)
  const price1 = wantPrice ? await priceNow() : null
  const isl = st.islanded ?? null
  outcome.value = { label: p.edit ?? String(op.op), version: S.history.value.version, before,
    after: p.result?.converged ? p.result.summary : null, diverged: !!p.result && !p.result.converged,
    price: price0 && price1 ? [price0, price1] : null, islanded: isl && isl.buses.length ? isl : null,
    overloads: over1 ? { added: over1.filter((k) => !over0.includes(k)), relieved: over0.filter((k) => !over1.includes(k)), after: over1.length } : null,
    added: st.added, removed: st.removed }
  if (isl?.buses.length && S.activeTool.value !== 'build') S.toast(`${p.edit}: it ${A.islandText(isl)}`, 'warn', 8000)
  return { ok: true, p }
}

export const islandText = A.islandText

/** The stations of the buses an edit islanded (by name), for the panel's Connect. */
export function islandedSub(isl: { buses: string[] }): string | null {
  const net = S.network.value
  for (const name of isl.buses) if (net?.buses.key?.includes(name)) return name
  return null
}

// ---- the pulse on what an edit added -------------------------------------------------------------------------------
const PULSE = 'build-pulse'
let pulseRaf = 0

/** Pulse what an edit added for two seconds (a ring on each new station, unit or load, a glow along each new branch),
 * in the theme's `user` colour; still, for a person who asked for less motion. */
function pulseAdded(added: Record<string, string[]>) {
  const net = S.network.value
  const tp = S.topo.value
  const map = getMap()
  if (!net || !tp || !map || !mapReady.value) return
  const at = (bus: number) => { const s = tp.subs[tp.busSub[bus]]; return [s.lon, s.lat] }
  const busOf = (kind: string, key: string): number => {
    if (kind === 'bus') return net.buses.key?.indexOf(key) ?? -1
    if (kind === 'gen') { const g = net.gens.key?.indexOf(key) ?? -1; return g >= 0 ? net.gens.bus[g] : -1 }
    if (kind === 'load') { const l = net.loads?.key.indexOf(key) ?? -1; return l >= 0 ? net.loads!.bus[l] : -1 }
    return -1
  }
  const features: any[] = []
  for (const [kind, keys] of Object.entries(added)) for (const key of keys) {
    if (kind === 'branch') {
      const k = net.branches.key?.indexOf(key) ?? -1
      if (k >= 0) features.push({ type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: [at(net.branches.f[k]), at(net.branches.t[k])] } })
    } else {
      const b = busOf(kind, key)
      if (b >= 0) features.push({ type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: at(b) } })
    }
  }
  if (!features.length) return
  const g = theme(S.themeId.value).modes[S.mode.value].grid
  if (!map.getSource(PULSE)) {
    map.addSource(PULSE, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } } as any)
    map.addLayer({ id: `${PULSE}-line`, type: 'line', source: PULSE, filter: ['==', ['geometry-type'], 'LineString'],
      layout: { 'line-cap': 'round' }, paint: { 'line-color': g.user, 'line-width': 6, 'line-blur': 3, 'line-opacity': 0.8 } } as any)
    map.addLayer({ id: `${PULSE}-pt`, type: 'circle', source: PULSE, filter: ['==', ['geometry-type'], 'Point'],
      paint: { 'circle-radius': 8, 'circle-color': 'rgba(0,0,0,0)', 'circle-stroke-color': g.user, 'circle-stroke-width': 2.5, 'circle-stroke-opacity': 0.9 } } as any)
  }
  map.setPaintProperty(`${PULSE}-line`, 'line-color', g.user)
  map.setPaintProperty(`${PULSE}-pt`, 'circle-stroke-color', g.user)
  const src = map.getSource(PULSE) as any
  src.setData({ type: 'FeatureCollection', features })
  ;(window as any).__buildPulse = { features: features.length, at: Date.now() }
  cancelAnimationFrame(pulseRaf)
  const t0 = performance.now()
  const still = !S.animate.value
  const step = () => {
    const u = (performance.now() - t0) / 2000
    if (u >= 1 || !map.getLayer(`${PULSE}-pt`)) {
      src.setData({ type: 'FeatureCollection', features: [] })
      return
    }
    const w = still ? 0.5 : (u * 2) % 1 // two beats in two seconds
    map.setPaintProperty(`${PULSE}-pt`, 'circle-radius', 8 + 22 * w)
    map.setPaintProperty(`${PULSE}-pt`, 'circle-stroke-opacity', 0.95 * (1 - w))
    map.setPaintProperty(`${PULSE}-line`, 'line-width', 5 + 12 * w)
    map.setPaintProperty(`${PULSE}-line`, 'line-opacity', 0.85 * (1 - w))
    pulseRaf = requestAnimationFrame(step)
  }
  pulseRaf = requestAnimationFrame(step)
}
