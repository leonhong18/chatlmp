// Time series (J): a security-constrained dispatch for every hour of one or more Operating Days, each on that hour's
// topology, from an inputs file's load, wind and solar (the bundled sample day or yours) or a plug-in's provider
// (`registerTimeseriesSource`, ext/providers.ts; docs/timeseries.md). The run is an agent job on this session's case and edits; a timeline
// scrubber drives the map (LMP contour, flows, binding pairs) hour by hour.
import { batch, effect, signal } from '@preact/signals'
import { useEffect } from 'preact/hooks'
import type { Network } from '../api'
import { registerBusValues, registerMapProvider, timeseriesSources } from '../ext/providers'
import * as F from '../format'
import { flyToBranches } from '../map/map'
import { HourChart, Legend, useColors } from '../pages/chart'
import * as S from '../store'
import '../styles/timeseries.css'
import { Icon } from '../ui/icons'
import { Bar, Empty, EmptyState, Loading, Section, Seg, Stat } from '../ui/widgets'
import { NOT_RUN, registerTool } from './registry'
import { lostText } from '../poll'
import { follow, tsApi, type TsFile, type TsHour, type TsHourRow, type TsInputs, type TsJob, type TsOptions } from './timeseries-api'

const job = signal<TsJob | null>(null)
const sel = signal(0)
const playing = signal(false)
const hour = signal<TsHour | null>(null)
const hourError = signal<{ ts: string; message: string } | null>(null) // the hour's details could not be read
const inputs = signal<TsInputs | null>(null) // the named providers and the bundled day
const mode = signal<string>('') // a provider's id, 'sample' or 'file'
const file = signal<TsFile | null>(null) // the uploaded inputs file
const uploading = signal(false)
const ranAt = signal<{ session: string; version: number } | null>(null)
const startError = signal<string | null>(null)
const lost = signal<string | null>(null) // the run's poll gave up (poll.ts): the panel offers Resume
const opts = signal<TsOptions>({ inputs: null, start: '', days: 1, source: 'auto', contingencies: 'n1', monitor_min_kv: null, reserves: 'off',
  penalty: null, reference: 'load' })
let runId = 0
let timer: ReturnType<typeof setInterval> | null = null

// The hour on the map: its prices, flows and shadow prices replace the solution's while the Time series tool is open.
const tsHour = signal<{ job: string; ts: string; label: string; lmp: (number | null)[]; p: number[]; loading: (number | null)[]; mu: number[] } | null>(null)
const onMap = () => (S.activeTool.value === 'timeseries' ? tsHour.value : null)
registerBusValues({ id: 'timeseries', order: 30, values: () => { const h = onMap(); return h ? { kind: 'lmp', v: h.lmp } : null } })
registerMapProvider({ id: 'timeseries', order: 30, flows: onMap, mu: () => onMap()?.mu, hidesBinding: () => !!onMap(),
  watchState: () => { void tsHour.value; void S.activeTool.value } })

const WEEKDAY = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
function hourLabel(h: TsHourRow, long = false) {
  const d = new Date(`${h.date}T12:00:00`)
  return long ? `${WEEKDAY[d.getDay()]} ${h.date.slice(5).replace('-', '/')} · HE ${h.he}` : `${h.date.slice(5).replace('-', '/')} HE${h.he}`
}

// "actual@2026-10-11T05:50:00" → "actual (published 10/11 05:50)"
function vintage(src: string | undefined) {
  if (!src) return '—'
  const [kind, at] = src.split('@')
  return at ? `${kind} (published ${at.slice(5, 10).replace('-', '/')} ${at.slice(11, 16)})` : kind
}

// ---- an inputs file's days -------------------------------------------------------------------------------------
const DAYS = [1, 2, 3, 7]
const nextDay = (d: string) => new Date(Date.parse(`${d}T00:00:00Z`) + 864e5).toISOString().slice(0, 10)
const activeFile = (): TsFile | null => (mode.value === 'sample' ? inputs.value?.sample : mode.value === 'file' ? file.value : null) ?? null
const dayRange = (f: TsFile) => (f.days.length > 1 ? `${f.days[0]} to ${f.days[f.days.length - 1]}` : f.days[0])

// How many days in a row the file covers from `start` (0: not even that one)
function covered(f: TsFile, start: string) {
  let n = 0
  for (let d = start; f.days.includes(d); d = nextDay(d)) n++
  return n
}

// The day count kept when the start moves: the longest that still fits (unchanged when the start itself is not covered,
// so Run says why)
function fitDays(f: TsFile, start: string, days: number) {
  const n = covered(f, start)
  return !n || days <= n ? days : Math.max(...DAYS.filter((d) => d <= n))
}

// Why Run is off, or null: no day picked, or days the inputs file does not have
function blocked(): string | null {
  const o = opts.value
  if (!o.start) return NO_DAY
  const f = activeFile()
  const n = f ? covered(f, o.start) : Infinity
  if (!f || n >= o.days) return null
  return n ? `The file covers ${F.count(n)} day${n === 1 ? '' : 's'} from ${o.start}: pick fewer days` : `Pick a day the file covers (${dayRange(f)})`
}

// A server message in words (F.plain), and this tool's pick is a day, not hours
const plain = (s: string) => F.plain(s).replace('pick hours the file covers', 'pick a day the file covers')

// How a file's load reaches this case (backend timeseries/files.py, `profile`): zone by zone when its zones name every
// area of the case, else the shape of its system column, else not at all
function loadFit(f: TsFile, net: Network): 'area' | 'system' | null {
  const zones = f.load.filter((z) => z !== 'SYSTEM')
  const norm = (s: string) => s.trim().toUpperCase().replace(/ /g, '_')
  const fits = (a: number) => zones.some((z) => z === String(a) || z === norm(net.areas[String(a)] ?? String(a)))
  if (zones.length && [...new Set(net.buses.area)].every(fits)) return 'area'
  return f.load.includes('SYSTEM') ? 'system' : null
}

// The inputs of each mode: the default provider runs with no `inputs` (as a run always has), another by its name, a
// file by the path the server gave it; a file's days are its own and it has one vintage.
function choose(m: string) {
  const i = inputs.value
  const f = m === 'sample' ? i?.sample : m === 'file' ? file.value : null
  const p = i?.providers.find((x) => x.id === m)
  mode.value = m
  if (f) opts.value = { ...opts.value, inputs: f.inputs, start: f.days[0], days: fitDays(f, f.days[0], opts.value.days), source: 'auto' }
  else if (p) opts.value = { ...opts.value, inputs: p.default ? null : p.id, start: '' }
}

async function loadInputs() {
  try {
    const i = await tsApi.inputs()
    inputs.value = i
    if (!mode.value) choose(i.providers.find((p) => p.default)?.id ?? (i.sample ? 'sample' : i.providers[0]?.id ?? ''))
  } catch { /* the panel says so when a run fails */ }
}

async function pickFile(f: File | undefined) {
  if (!f) return
  uploading.value = true
  startError.value = null
  try {
    file.value = await tsApi.upload(f)
    choose('file')
  } catch (e) {
    startError.value = `${f.name}: ${(e as Error).message}`
  } finally {
    uploading.value = false
  }
}

export async function runTimeseries() {
  const net = S.network.value
  if (!net) return
  const id = ++runId
  stopPlay()
  startError.value = null
  batch(() => { hour.value = null; hourError.value = null; tsHour.value = null; S.branchHighlight.value = null })
  let j: TsJob
  try {
    j = await tsApi.start(net.session, opts.value)
  } catch (e) {
    startError.value = plain((e as Error).message)
    return
  }
  ranAt.value = { session: net.session, version: S.history.value.version }
  job.value = j
  await track(id, j.job.id)
}

// Follow run `jobId` to its end (poll.ts: a failed poll is retried; one that keeps failing leaves `lost` for the panel,
// whose Resume follows it again), then show its peak hour.
async function track(id: number, jobId: string) {
  lost.value = null
  const r = await follow(jobId, (v) => { if (id === runId) job.value = v }, () => id === runId)
  if (!r || id !== runId) return
  if ('lost' in r) { lost.value = lostText(r.lost); return }
  const done = r.view
  if (done.result) {
    sel.value = Math.min(sel.value, done.result.hours.length - 1)
    const peak = done.result.hours.reduce((b, h, i, a) => ((h.load_mw ?? 0) > (a[b].load_mw ?? 0) ? i : b), 0)
    await showHour(sel.value > 0 ? sel.value : peak)
  }
}

async function cancelRun() {
  const j = job.value
  if (!j) return
  const wasLost = !!lost.value
  lost.value = null
  try { job.value = await tsApi.cancel(j.job.id) } catch { /* finished meanwhile */ }
  if (wasLost) track(++runId, j.job.id) // no loop is following it: one picks up what the cancelled run solved
}

function resumeRun() {
  const j = job.value
  if (j) track(++runId, j.job.id)
}

async function showHour(i: number) {
  const j = job.value
  const r = j?.result
  if (!j || !r || !r.hours[i]) return
  sel.value = i
  const h = r.hours[i]
  if (hourError.value?.ts === h.ts) hourError.value = null
  try {
    const d = await tsApi.hour(j.job.id, h.ts)
    if (job.value !== j || sel.value !== i || S.activeTool.value !== 'timeseries') return
    hour.value = d
    batch(() => {
      if (d.error) {
        tsHour.value = null
        S.branchHighlight.value = null
        return
      }
      tsHour.value = { job: j.job.id, ts: h.ts, label: hourLabel(h, true), lmp: d.lmp, p: d.p, loading: d.loading, mu: d.mu }
      S.branchHighlight.value = { tool: 'timeseries', branches: d.pairs.filter((p) => p.branch != null && p.shadow_price > 0).map((p) => p.branch!) }
      S.colorMode.value = 'price'
      if (S.contour.value === 'none' || S.contour.value === 'voltage') S.contour.value = 'lmp'
    })
  } catch (e) {
    if (job.value === j && sel.value === i) hourError.value = { ts: h.ts, message: (e as Error).message } // the hour card says so
  }
}

function step(d: number) {
  const n = job.value?.result?.hours.length ?? 0
  if (!n) return
  showHour((sel.value + d + n) % n)
}

function stopPlay() {
  playing.value = false
  if (timer) clearInterval(timer)
  timer = null
}

function togglePlay() {
  if (playing.value) return stopPlay()
  playing.value = true
  timer = setInterval(() => step(1), 1100)
}

// ---- controls ------------------------------------------------------------------------------------------------
let fileInput: HTMLInputElement | null = null
const NO_DAY = 'Pick an Operating Day first' // why Run is off: the inputs have no day chosen

function Inputs({ o, set }: { o: TsOptions; set: (p: Partial<TsOptions>) => void }) {
  const i = inputs.value
  const m = mode.value
  const f = activeFile()
  const src = timeseriesSources.get(m)
  const net = S.network.value
  // the bundled sample is a Texas2k day: a case whose areas are not its zones follows its system load shape
  const sampleZones = !!i?.sample && !!net && loadFit(i.sample, net) === 'area'
  const options = [
    ...(i?.providers ?? []).map((p) => ({ id: p.id, label: timeseriesSources.get(p.id)?.label ?? p.id, title: timeseriesSources.get(p.id)?.title ?? p.title })),
    ...(i?.sample ? [{ id: 'sample', label: 'Sample day', title: sampleZones ? 'A synthetic Texas2k day' : 'A synthetic Texas2k day: its load shape, scaled to this case' }] : []),
    { id: 'file', label: 'File…', title: 'Your hourly zone load and wind and solar availability, as a CSV or Parquet file' },
  ]
  const pick = (v: string) => (v === 'file' && !file.value ? fileInput?.click() : choose(v))
  const fit = f && net ? loadFit(f, net) : null
  const zones = f ? f.load.filter((z) => z !== 'SYSTEM').length : 0
  const load = fit === 'area' ? `load by ${F.count(zones)} zones`
    : fit === 'system' ? `${m === 'sample' ? 'the Texas2k' : "the file's"} system load shape, scaled to this case`
    : "its zones are not this case's areas, and it has no system load"
  const why = f && o.start && job.value?.result ? blocked() : null // without a result the empty state says it
  return (
    <>
      <div class="row">
        <span class="row-l">Inputs</span>
        <Seg small label="Inputs" value={m} onChange={pick} options={options} />
        <input type="file" accept=".csv,.parquet,.pq,text/csv" hidden aria-label="Inputs file" ref={(el) => { fileInput = el }}
          onChange={(e) => { const t = e.target as HTMLInputElement; pickFile(t.files?.[0]); t.value = '' }} />
      </div>
      {f && <div class="row">
        <span class="row-l">Operating Day</span>
        <label class="date-pick ts-date">
          <input type="date" aria-label="First Operating Day" value={o.start} min={f.days[0]} max={f.days[f.days.length - 1]}
            onChange={(e) => { const v = (e.target as HTMLInputElement).value; set({ start: v, days: fitDays(f, v, o.days) }) }} />
        </label>
        {m === 'file' && <button class="btn sm" disabled={uploading.value} title="Choose another inputs file" onClick={() => fileInput?.click()}>Change…</button>}
      </div>}
      {f && <p class="muted small ts-src">{f.name ?? f.file}: {F.count(f.hours)} hours, {f.first.replace('T', ' HE ')} to {f.last.replace('T', ' HE ')}
        {' '}· {load}</p>}
      {why && <p class="muted small" role="note">{why}.</p>}
      {uploading.value && <p class="muted small" role="status">Reading the file…</p>}
      {!f && src && <src.Section opts={o} set={set} />}
      {!f && !src && m && m !== 'file' && <div class="row">
        <span class="row-l">Operating Day</span>
        <label class="date-pick ts-date">
          <input type="date" aria-label="First Operating Day" value={o.start} onChange={(e) => set({ start: (e.target as HTMLInputElement).value })} />
        </label>
      </div>}
    </>
  )
}

function Controls() {
  const o = opts.value
  const set = (p: Partial<TsOptions>) => (opts.value = { ...opts.value, ...p })
  const j = job.value
  const busy = j && (j.job.state === 'queued' || j.job.state === 'running') && !lost.value
  const pr = j?.job.progress
  const has345 = (S.network.value?.buses.kv ?? []).some((v) => v >= 345)
  const f = activeFile()
  const span = f ? Math.max(1, covered(f, o.start)) : Infinity // a file offers only the days it has from the start
  const why = blocked()
  return (
    <>
      <Inputs o={o} set={set} />
      <div class="row">
        <span class="row-l">Days</span>
        <Seg small label="Days" value={String(o.days)} onChange={(v) => set({ days: Number(v) })}
          options={DAYS.map((d) => ({ id: String(d), label: String(d), disabled: d > span,
            title: d > span ? `The file has ${F.count(span)} day${span === 1 ? '' : 's'} from the Operating Day` : undefined }))} />
      </div>
      <div class="row">
        <span class="row-l">Monitored</span>
        <Seg small label="Monitored" value={o.monitor_min_kv === null ? 'bulk' : 'all'}
          onChange={(v) => set({ monitor_min_kv: v === 'bulk' ? null : 0 })} options={[
            { id: 'bulk', label: has345 ? '≥ 345 kV' : 'All', title: 'The bulk system: 345 kV where the case has it (public models are not N-1 secure below)' },
            { id: 'all', label: 'Every rated', title: 'Every rated branch (penalty-priced pockets below 345 kV set the prices)' }]} />
      </div>
      <div class="row">
        <span class="row-l">Contingencies</span>
        <Seg small label="Contingency set" value={o.contingencies} onChange={(v) => set({ contingencies: v })} options={[
          { id: 'n1', label: 'N-1', title: 'Every in-service branch of that hour (islanding outages skipped)' },
          { id: 'none', label: 'None', title: 'Base-case rows only' }]} />
      </div>
      <div class="row">
        <span class="row-l">Reserves</span>
        <Seg small label="Ancillary services" value={o.reserves} onChange={(v) => set({ reserves: v })} options={[
          { id: 'off', label: 'Off', title: 'Energy only' },
          { id: 'fixed', label: 'Fixed', title: 'Buy a fixed amount of each reserve product, scaled to the case load' },
          { id: 'asdc', label: 'Demand curves', title: 'Price each reserve product on its demand curve' }]} />
      </div>
      <div class="row">
        <span class="row-l">Violation price</span>
        <Seg small label="Violation price" value={o.penalty === null ? 'attp' : 'cap'} onChange={(v) => set({ penalty: v === 'attp' ? null : 5000 })} options={[
          { id: 'attp', label: 'Penalty by kV', title: 'A penalty price by voltage class ($300k–$1.05M/MWh)' },
          { id: 'cap', label: '$5,000', title: 'One $5,000/MWh violation price' }]} />
      </div>
      {(busy || j?.result) && <div class="row">
        {busy
          ? <>
              <span class="muted" role="status">{pr ? `Hour ${F.count(pr.done)} of ${F.count(pr.total)}${pr.eta_s != null && pr.done ? ` · about ${F.duration(pr.eta_s)} left` : ''}` : 'Starting the run…'}</span>
              <button class="btn sm" onClick={cancelRun}>Cancel</button>
            </>
          : <button class="btn primary" disabled={!!why} title={why ?? undefined} onClick={runTimeseries}><Icon.play size={14} /> Run {o.days > 1 ? `${o.days} days` : 'the day'}</button>}
      </div>}
      {busy && pr && <div class="ts-progress" aria-hidden="true"><i style={{ width: `${(pr.done / Math.max(1, pr.total)) * 100}%` }} /></div>}
      {lost.value && <div class="banner warn" role="alert">{lost.value}{' '}
        <button class="btn sm" onClick={resumeRun}>Resume</button>{' '}
        <button class="btn sm" onClick={cancelRun}>Cancel</button></div>}
      {startError.value && <div class="banner warn" role="alert">{startError.value}</div>}
      {j?.job.state === 'failed' && <div class="banner warn" role="alert">The run failed: {plain(j.job.error?.message ?? '')}{j.job.error?.fix ? ` (${plain(j.job.error.fix)})` : ''}</div>}
    </>
  )
}

// ---- results -------------------------------------------------------------------------------------------------
function Charts() {
  const col = useColors()
  const r = job.value!.result!
  const H = r.hours
  const n = H.length
  const xl = H.map((h) => hourLabel(h, true))
  const multi = H.length > 0 && H[0].date !== H[H.length - 1].date
  const xt = H.map((h) => (multi && h.he === 1 ? h.date.slice(5).replace('-', '/') : String(h.he)))
  const zones = r.zones.length <= 4 ? r.zones : []
  // penalty-set hours lift λ and the load-weighted zone prices into the thousands: chart the median LMP instead
  const pen = r.summary.penalty_hours > 0
  const lines = pen ? [{ id: 'med', label: 'Median LMP', color: col.fg, values: H.map((h) => h.lmp_median ?? null), weight: 2.5 }] : [
    { id: 'lam', label: 'λ', color: col.fg, values: H.map((h) => h.lambda ?? null), weight: 2.5 },
    ...zones.map((z, i) => ({ id: z, label: z, color: col.series[i % col.series.length], values: H.map((h) => h[`price_${z}`] ?? null), weight: 1.5,
      dash: i >= col.series.length })), // three theme colours: a fourth zone repeats one, dashed
  ]
  if (!zones.length && !pen) {
    lines.push({ id: 'max', label: 'Highest zone', color: col.series[0], values: H.map((h) => Math.max(...r.zones.map((z) => h[`price_${z}`] ?? -Infinity))), weight: 1.5 })
    lines.push({ id: 'min', label: 'Lowest zone', color: col.series[1], values: H.map((h) => Math.min(...r.zones.map((z) => h[`price_${z}`] ?? Infinity))), weight: 1.5 })
  }
  const gw = (v: number | null | undefined) => (v == null ? null : v / 1000)
  const supply = [
    { id: 'load', label: 'Load', color: col.fg, values: H.map((h) => gw(h.load_mw)), weight: 2 },
    { id: 'wind', label: 'Wind avail.', color: col.series[0], values: H.map((h) => gw(h.wind_mw)) },
    { id: 'solar', label: 'Solar avail.', color: col.series[1 % col.series.length], values: H.map((h) => gw(h.solar_mw)) },
  ]
  const every = n <= 24 ? 3 : n <= 72 ? 6 : 24
  return (
    <>
      <Legend items={lines.map((l) => ({ label: l.label === 'λ' ? 'λ (load reference)' : l.id === 'med' ? 'Median LMP (load buses)' : `${l.label} load-weighted LMP`, color: l.color, dash: (l as { dash?: boolean }).dash }))} />
      <HourChart lines={lines} fmt={F.usd} tickFmt={F.usd0} xLabels={xl} xTicks={xt} tickEvery={every} selected={sel.value} onSelect={showHour}
        height={190} endLabels={false} ariaLabel="λ and zone prices by hour" />
      <Legend items={supply.map((l) => ({ label: `${l.label} (GW)`, color: l.color }))} />
      <HourChart lines={supply} fmt={(v) => `${F.num(v, 1)} GW`} tickFmt={(v) => F.num(v, 0)} xLabels={xl} xTicks={xt} tickEvery={every} selected={sel.value}
        onSelect={showHour} height={150} endLabels={false} zero ariaLabel="Load, wind and solar availability by hour" />
    </>
  )
}

function Scrubber() {
  const r = job.value!.result!
  const n = r.hours.length
  const h = r.hours[sel.value]
  return (
    <div class="ts-scrub" role="group" aria-label="Timeline">
      <button class="btn sm icon" title="Previous hour (←)" aria-label="Previous hour" onClick={() => step(-1)}><Icon.chevron size={14} style={{ transform: 'scaleX(-1)' }} /></button>
      <button class="btn sm icon" title={playing.value ? 'Pause (Space)' : 'Play (Space)'} aria-label={playing.value ? 'Pause' : 'Play'} onClick={togglePlay}>
        {playing.value ? <Icon.pause size={14} /> : <Icon.play size={14} />}
      </button>
      <button class="btn sm icon" title="Next hour (→)" aria-label="Next hour" onClick={() => step(1)}><Icon.chevron size={14} /></button>
      <input type="range" min={0} max={n - 1} step={1} value={sel.value} aria-label="Hour" aria-valuetext={h ? hourLabel(h, true) : ''}
        onInput={(e) => showHour(Number((e.target as HTMLInputElement).value))} />
      <span class="ts-when">{h ? hourLabel(h, true) : ''}</span>
    </div>
  )
}

function HourCard() {
  const r = job.value!.result!
  const h = r.hours[sel.value]
  const d = hour.value
  if (!h) return null
  // the hour's details (its pairs) are on screen only once they came back for this hour: until then they are on their
  // way, or failed to load, and the card says which rather than call the hour unbound
  const loaded = !!d && d.ts === h.ts
  const failed = !loaded && hourError.value?.ts === h.ts ? hourError.value.message : null
  const pairs = loaded ? d.pairs.filter((p) => p.shadow_price > 0 || !p.enforced) : []
  const maxSp = Math.max(1e-6, ...pairs.filter((p) => p.enforced).map((p) => p.shadow_price))
  return (
    <>
      {h.status === 'Failed' && <div class="banner warn" role="note">This hour has no dispatch: {h.error}</div>}
      <div class="stats">
        <Stat label="λ" value={F.usd(h.lambda)} unit="/MWh" />
        <Stat label="Median LMP" value={F.usd(h.lmp_median)} unit="/MWh" tone={h.penalty_load_share ? 'warn' : ''} />
        <Stat label="LMP range" value={`${F.usd0(h.lmp_min)} – ${F.usd0(h.lmp_max)}`} />
        <Stat label="Load" value={F.mw(h.load_mw)} unit="MW" />
        <Stat label="Wind · solar avail." value={`${F.mw(h.wind_mw)} · ${F.mw(h.solar_mw)}`} unit="MW" />
        <Stat label="Binding pairs" value={F.count(h.binding_pairs)} tone={h.binding_pairs ? 'warn' : 'ok'} />
        <Stat label="Solve" value={`${F.ms(h.ms)}${h.seeded ? ' · warm' : ''}`} tone={h.certified ? 'ok' : 'warn'} />
      </div>
      {h.status !== 'Failed' && (failed
        ? <div class="banner warn" role="alert">This hour's binding pairs could not be read: {failed}{' '}
            <button class="btn sm" onClick={() => showHour(sel.value)}>Try again</button></div>
        : !loaded ? <Loading>Reading the hour…</Loading>
        : pairs.length === 0 && <Empty>No limit binds this hour: one price everywhere.</Empty>)}
      <ul class="ctg-list" aria-label="Binding pairs this hour">
        {pairs.slice(0, 12).map((p) => (
          <li class="ctg" key={`${p.element}|${p.contingency_id}`}>
            <button class="ctg-main" title={p.sf ? `Shift factor by zone (load reference): ${Object.entries(p.sf).map(([z, v]) => `${z} ${F.num(v, 3)}`).join(', ')}` : undefined}
              onClick={() => p.branch != null && flyToBranches([p.branch])}>
              <span class="ctg-body">
                <span class="item-t">{p.element}</span>
                <span class="item-s">{p.contingency_id < 0 ? 'base case' : `after ${p.contingency}`}{p.kv ? ` · ${F.kv(p.kv)}` : ''} · {F.mw(Math.abs(p.flow))} / {F.mw(p.limit)} MW
                  {!p.enforced ? <> · <span class="chip warn">over {F.mw1(p.violation)} MW</span></> : ''}</span>
              </span>
              <span class="num">{F.usd(p.shadow_price)}</span>
              {p.enforced && <Bar value={p.shadow_price} max={maxSp} />}
            </button>
          </li>
        ))}
      </ul>
      <p class="muted small ts-src">Load {vintage(h.load_src)} · wind {vintage(h.wind_src)} · solar {vintage(h.solar_src)}
        {h.opened ? ` · ${F.count(h.opened)} branch${h.opened === 1 ? '' : 'es'} out this hour` : ''}
        {h.deenergized_sps ? ` · ${F.count(h.deenergized_sps)} de-energized points published` : ''}</p>
    </>
  )
}

function TopPairs() {
  const r = job.value!.result!
  const top = r.top_pairs.slice(0, 8)
  if (!top.length) return null
  const max = Math.max(1e-6, ...top.map((p) => p.shadow_price_sum))
  return (
    <Section title="Most binding over the run" aside={`${F.count(r.summary.distinct_pairs)} pairs`}>
      <ul class="list dense" aria-label="Most binding pairs over the run">
        {top.map((p) => (
          <li class="item">
            <span class="item-main">
              <span class="item-t">{p.element}</span>
              <span class="item-s">{p.contingency === 'BASE CASE' ? 'base case' : `after ${p.contingency}`} · {F.count(p.hours)} h{p.unenforced_hours ? ` · ${F.count(p.unenforced_hours)} h over` : ''}</span>
            </span>
            <span class="num" title="Σ shadow price over the hours, $/MWh">{F.usd0(p.shadow_price_sum)}</span>
            <Bar value={p.shadow_price_sum} max={max} />
          </li>
        ))}
      </ul>
    </Section>
  )
}

function Results() {
  const j = job.value!
  const r = j.result!
  const s = r.summary
  const actual = r.hours.filter((h) => h.load_src?.startsWith('actual')).length
  const onFile = r.notes.inputs === 'file'
  // the profile is the inputs' own zone kind (a provider may name its own): only the core's two kinds are told apart
  const profile = r.notes.profile === 'system' ? 'System load shape' : r.notes.profile !== 'area' ? "Load follows the inputs' own zones"
    : onFile ? "Areas follow the file's zones" : "Areas follow the inputs' zones"
  const stale = ranAt.value && (ranAt.value.session !== S.network.value?.session || ranAt.value.version !== S.history.value.version)
  return (
    <>
      {stale && <div class="banner warn" role="note">The network has changed since this run: run again to include the edits.</div>}
      {j.job.state === 'cancelled' && <div class="banner warn" role="note">Cancelled: {F.count(s.solved)} of {F.count(s.hours)} hours solved.</div>}
      {s.penalty_hours > 0 && <div class="banner warn" role="note">In {F.count(s.penalty_hours)} hour{s.penalty_hours === 1 ? '' : 's'} some
        (element, contingency) pairs cannot be enforced by any dispatch. They are priced at the violation penalty, which puts
        up to {F.share(s.penalty_load_share_max, 1)} of the load beyond the $5,000 offer cap and pulls λ and the zone prices up with it. The chart
        shows the median LMP instead ({F.usd(s.lmp_median_mean)} on average): it moves less, but can be penalty-set too. λ and the zone
        prices are in the hour's stats.</div>}
      {s.failed > 0 && <div class="banner warn" role="note">{F.count(s.failed)} hour{s.failed === 1 ? '' : 's'} have no dispatch ({s.first_failure?.ts}: {s.first_failure?.error}).</div>}
      <div class="stats">
        <Stat label="λ average" value={F.usd(s.lambda_mean)} unit="/MWh" />
        <Stat label="λ range" value={`${F.usd0(s.lambda_min)} – ${F.usd0(s.lambda_max)}`} />
        <Stat label="Binding pair-hours" value={F.count(s.binding_pair_hours)} />
        <Stat label="Certified" value={`${F.count(s.certified)} / ${F.count(s.hours)}`} tone={s.certified === s.hours ? 'ok' : 'warn'} />
        <Stat label="Topologies" value={F.count(s.topologies)} />
        <Stat label="Run" value={F.duration(s.wall_s)} />
      </div>
      <Section title="Timeline">
        <Scrubber />
        <Charts />
      </Section>
      <Section title={`Hour · ${r.hours[sel.value] ? hourLabel(r.hours[sel.value], true) : ''}`}>
        <HourCard />
      </Section>
      <TopPairs />
      <p class="muted small ts-foot">{profile}
        {' '}({r.notes.load_basis === 'absolute' ? (onFile ? "at the file's MW" : "at the inputs' MW") : 'scaled to the case'}) · monitored{' '}
        {r.notes.monitor_min_kv ? `≥ ${F.kv(r.notes.monitor_min_kv)}` : 'every rated branch'} · {onFile ? `inputs file ${j.job.inputs.inputs === file.value?.inputs ? file.value?.name : r.notes.inputs_file}`
          : `${F.count(actual)} of ${F.count(r.hours.length)} hours on published actuals`}</p>
    </>
  )
}

function TimeseriesPanel() {
  const net = S.network.value
  useEffect(() => { if (!inputs.value) loadInputs() }, [])
  // a run belongs to the case it ran on
  useEffect(() => {
    const j = job.value
    if (j && net && j.job.target && j.job.target.case_id !== net.case.id) {
      runId++
      stopPlay()
      batch(() => { job.value = null; hour.value = null; tsHour.value = null; lost.value = null })
    }
  }, [net?.case.id])
  if (!net) return null
  const r = job.value?.result
  const o = opts.value
  const why = blocked()
  return (
    <div class="panel-body ts-panel">
      <Section title="Hourly security-constrained dispatch">
        <p class="hint">Each hour is its own SCOPF on that hour's topology, with the hour's load, wind and solar from the inputs, shift factors
          solved from that topology. <b>No coupling between hours</b> (no ramps, storage or commitment), as in a time-step simulation.</p>
        <Controls />
      </Section>
      {r && <Results />}
      {!r && !(job.value && ['queued', 'running'].includes(job.value.job.state)) &&
        <EmptyState action={{ label: <><Icon.play size={14} /> Run {o.days > 1 ? `${o.days} days` : 'the day'}</>, disabled: !!why,
          title: why ?? undefined, onClick: runTimeseries }}>{!o.start
            ? 'No hours yet. Pick an Operating Day above, then run it: the scrubber steps the map through its hours.'
            : why ? `No hours yet. ${why}.`
            : `No hours yet: run ${o.days > 1 ? `the ${F.count(o.days)} days from the Operating Day above` : 'the Operating Day above'}, then the scrubber steps the map through them.`}</EmptyState>}
    </div>
  )
}

// Playback belongs to the open tool: leaving it stops the timeline (and with it the hour fetches).
effect(() => { if (S.activeTool.value !== 'timeseries' && playing.value) stopPlay() })

registerTool({
  id: 'timeseries', title: 'Time series', key: 'j', order: 55, icon: Icon.timeseries, Panel: TimeseriesPanel, needs: 'physical cases',
  status: () => {
    const j = job.value
    if (!j) return NOT_RUN
    const p = j.job.progress
    if (lost.value) return { label: 'lost contact', tone: 'warn' }
    if (['queued', 'running'].includes(j.job.state)) return { label: p?.total ? `hour ${p.done} of ${p.total}` : 'starting', tone: 'busy' }
    if (j.job.state === 'failed' || j.job.state === 'lost') return { label: j.job.state, tone: 'hot' }
    return j.result ? { label: `${j.result.hours.length} hours`, tone: j.job.state === 'cancelled' ? 'warn' : 'ok' } : NOT_RUN
  },
  keys: [['← →', 'Previous / next hour'], ['Space', 'Play / pause the timeline']],
  onKey: (e) => {
    if (!job.value?.result) return false
    if (e.key === 'ArrowLeft') { step(-1); return true }
    if (e.key === 'ArrowRight') { step(1); return true }
    if (e.key === ' ') { togglePlay(); return true }
    return false
  },
  onActivate: () => { if (!inputs.value) loadInputs(); if (sel.value != null && job.value?.result) showHour(sel.value) },
})
