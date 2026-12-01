// Runs: agent jobs, time series and saved snapshots (agent/runs.py through api/runs.py, the same index as
// `chatlmp runs …`; N-1, transfer, hosting and SCOPF started in the UI's tools are not jobs there, so they are not listed).
// A filterable table with live progress, and a detail panel: a kind-specific view (a sweep's summary and its top metric
// against each parameter, a tune's trace, N-1's worst outages), "Copy command" for the command that runs it again, and
// "Open in Network view", which stores the run's network as a snapshot and opens it through the studio's ?snapshot= path
// with the edits in the undo history (docs/runs.md). Ids, paths and command lines stay off screen.
import { signal } from '@preact/signals'
import { useEffect } from 'preact/hooks'
import * as A from '../actions'
import * as F from '../format'
import * as S from '../store'
import { Icon } from '../ui/icons'
import { ErrorState, Loading, Seg } from '../ui/widgets'
import { Card, HourChart, Legend, useColors } from './chart'
import { registerPage, view } from './registry'
import { type RunDetail, type RunIndex, type RunRow, runsApi } from './runs-api'
import '../styles/runs.css'

const qs = new URLSearchParams(location.search)
const index = signal<RunIndex | null>(null)
const error = signal<string | null>(null)
// the filters and the selected run are in the URL (?view=runs&runkind=sweep&runstate=done&runcase=texas2k&run=<id>)
const URL_KEYS = { kind: 'runkind', state: 'runstate', case: 'runcase' } as const
const filters = signal<{ kind: string | null; state: string | null; case: string | null }>({
  kind: qs.get(URL_KEYS.kind), state: qs.get(URL_KEYS.state), case: qs.get(URL_KEYS.case) })
const selected = signal<string | null>(qs.get('run'))
const detail = signal<RunDetail | null>(null)
const detailError = signal<string | null>(null)
const scenario = signal<number | null>(null) // the sweep scenario "Open" uses
const param = signal<string | null>(null) // the sweep parameter on the chart's x axis
let timer: ReturnType<typeof setTimeout> | null = null
let seq = 0
let fails = 0 // polls failed in a row (the next one waits longer)
let loading: string | null = null // the run whose detail is being read (a poll does not read it twice)

const ACTIVE = ['queued', 'running']
const STATE_ORDER = ['running', 'queued', 'done', 'cancelled', 'failed', 'lost', 'saved']

function setUrl(k: string, v: string | null) {
  const u = new URL(location.href)
  if (v) u.searchParams.set(k, v)
  else u.searchParams.delete(k)
  history.replaceState(null, '', u)
}

async function refresh() {
  if (timer) clearTimeout(timer)
  timer = null
  const n = ++seq
  try {
    const f = filters.value
    const ix = await runsApi.list(f)
    if (n !== seq) return
    index.value = ix
    error.value = null
    if (!selected.value && ix.runs.length) select(ix.runs[0].id, true)
    else if (selected.value) {
      const row = ix.runs.find((r) => r.id === selected.value)
      if (!detail.value || detail.value.id !== selected.value || (row && (ACTIVE.includes(row.state) || row.state !== detail.value.state))) loadDetail()
    }
    fails = 0
    // while the page is open: every 2 s while a job runs, else every 10 s so an agent's new runs appear
    if (view.value === 'runs') timer = setTimeout(refresh, ix.active > 0 ? 2000 : 10000)
  } catch (e) {
    if (n !== seq) return
    error.value = (e as Error).message
    // a live page keeps polling (an API restart is the usual cause): in 5 s, then 10, 20, at most 30. A first read
    // that fails (a stale filter link) waits for Retry or Clear filters instead.
    fails++
    if (view.value === 'runs' && index.value) timer = setTimeout(refresh, Math.min(30000, 2500 * 2 ** fails))
  }
}

async function loadDetail() {
  const id = selected.value
  if (!id || loading === id) return
  loading = id
  try {
    const d = await runsApi.show(id, 20)
    if (selected.value !== id) return
    if (detail.value?.id !== id) {
      scenario.value = (d.sweep?.scenarios?.[0]?.scenario as number | undefined) ?? null
      param.value = d.sweep?.chart?.by[0]?.param ?? null
    }
    detail.value = d
    detailError.value = null
  } catch (e) {
    if (selected.value === id) detailError.value = (e as Error).message
  } finally {
    if (loading === id) loading = null
  }
}

function select(id: string, quiet = false) {
  if (selected.value === id && detail.value?.id === id) return
  selected.value = id
  detail.value = null
  detailError.value = null
  if (!quiet) setUrl('run', id)
  loadDetail()
}

function setFilter(k: 'kind' | 'state' | 'case', v: string | null) {
  filters.value = { ...filters.value, [k]: v }
  setUrl(URL_KEYS[k], v)
  refresh()
}

function clearFilters() {
  filters.value = { kind: null, state: null, case: null }
  Object.values(URL_KEYS).forEach((k) => setUrl(k, null))
  refresh()
}
const filtered = () => Object.values(filters.value).some(Boolean)

// ---- formatting --------------------------------------------------------------------------------------------
function ago(t: number | null | undefined): string {
  if (!t) return '—'
  const s = Date.now() / 1000 - t
  if (s < 45) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return stamp(t).slice(0, 10)
}
function stamp(t: number | null | undefined): string {
  if (!t) return '—'
  const d = new Date(t * 1000)
  const p = (x: number) => String(x).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const pad = (x: number | string) => String(x).padStart(2, '0')
/** "Oct 26, 22:14" (a run's time, local). */
function when(t: number | null | undefined): string {
  if (!t) return '—'
  const d = new Date(t * 1000)
  return `${MONTHS[d.getMonth()]} ${d.getDate()}, ${pad(d.getHours())}:${pad(d.getMinutes())}`
}
// an hour stamp as the time series writes it (`2026-10-10T01`), shown as "Oct 10, 01:00"
const HOUR = /^(\d{4})-(\d{2})-(\d{2})T(\d{2})(?::(\d{2}))?/
function hour(v: string): string {
  const m = HOUR.exec(v)
  return m ? `${MONTHS[Number(m[2]) - 1]} ${Number(m[3])}, ${m[4]}:${m[5] ?? '00'}` : v
}
/** A number with as many digits as it needs (sweep values span MW, $/MWh, ratios). */
function sig(v: unknown): string {
  if (typeof v !== 'number' || !isFinite(v)) return v == null ? '—' : String(v)
  const a = Math.abs(v)
  if (Number.isInteger(v) || a >= 1000) return F.num(v, 0)
  if (a >= 100) return F.num(v, 1)
  if (a >= 1) return F.num(v, 2)
  if (a === 0) return '0'
  return a >= 0.01 ? F.num(v, 3) : v.toExponential(2)
}
// a table row is a control: Enter or Space picks it, as a click does
function onRowKey(e: KeyboardEvent, pick: () => void) {
  if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); pick() }
}
const kindTitle = (k: string) => index.value?.kinds[k] ?? k
// command lines arrive as `<command> …` (the CLI's name from /api/agent, never spelled out here)
function bare(line: string): string | null {
  const a = S.agentInfo.value
  return a && line.startsWith(`${a.command} `) ? line.slice(a.command.length + 1) : null
}
/** A case's title (the case list's), its id only when the list does not know it. */
const caseTitle = (id: string | null | undefined) => (id ? S.cases.value.find((c) => c.id === id)?.title ?? id : null)
// a run's case's notice (its provider's own text, from the case list; the open case's when the run is on it), else null
const caseNotice = (id: string | null | undefined): string | null => {
  if (!id) return null
  const net = S.network.value
  return S.cases.value.find((c) => c.id === id)?.notice ?? (net?.case.id === id ? net.case.notice ?? null : null)
}
// an id or a hash (`ts-3421069034f1`, `d35d8baeae2d`): stored labels such as "the network of <id>" carry one
const ID_LIKE = /\b(?:[a-z]+-)?[0-9a-f]{8,}\b/i
const human = (s: string | null | undefined): s is string => !!s && !ID_LIKE.test(s)
const plural = (n: number, w: string) => `${n} ${w}${n === 1 ? '' : 's'}`
// a transfer's ends as the server labels them, `kind:id → kind:id` ("bus:12 → area:3"; a system end has no id)
const ENDS = /^([a-z_]+):([^→]*?) → ([a-z_]+):([^→]*)$/
const end = (kind: string, id: string) => {
  const k = kind.charAt(0).toUpperCase() + kind.slice(1).replace(/_/g, ' ')
  return id && !/^(None|null)$/.test(id) ? `${k} ${id}` : k
}
/** A run's title: a snapshot by its case and what it holds, a job by its label or its kind and case. */
function title(r: RunRow): string {
  const c = caseTitle(r.case) ?? 'No case'
  if (r.kind === 'snapshot') return `${c} · ${r.edit_count ? plural(r.edit_count, 'edit') : 'no edits'}`
  const m = r.label ? ENDS.exec(r.label) : null
  if (m) return `${end(m[1], m[2])} → ${end(m[3], m[4])}`
  return human(r.label) ? r.label : `${kindTitle(r.kind)} · ${c}`
}
/** The line under a row's title: its error, or a snapshot's own label (else when it was saved). */
function subtitle(r: RunRow): string | null {
  if (r.error) return F.plain(r.error)
  if (r.kind === 'snapshot') return human(r.label) ? r.label : `Saved ${when(r.created)}`
  return null
}
/** The command as it runs from any directory (`uv run --directory <repo> …`), for the clipboard. */
function runnable(line: string): string {
  const b = bare(line)
  return b != null ? `${S.agentInfo.value!.cli} ${b}` : line
}

function StateChip(props: { r: Pick<RunRow, 'state' | 'progress'> }) {
  const { state, progress } = props.r
  const pc = progress?.total ? Math.round(((progress.done ?? 0) / progress.total) * 100) : null
  return (
    <span class={`run-state s-${state}`} data-state={state}>
      {state === 'running' && pc != null ? `running ${pc}%` : state}
      {state === 'running' && pc != null && <i class="run-bar"><b style={{ width: `${pc}%` }} /></i>}
    </span>
  )
}

// ---- the table ---------------------------------------------------------------------------------------------
function Filters() {
  const ix = index.value!
  const f = filters.value
  const kinds = Object.keys(ix.kinds).filter((k) => ix.counts.kind[k])
  const states = STATE_ORDER.filter((s) => ix.counts.state[s])
  return (
    <div class="runs-filters">
      <div class="pchips" role="group" aria-label="Kind">
        <button class={`pchip ${!f.kind ? 'on' : ''}`} aria-pressed={!f.kind} onClick={() => setFilter('kind', null)}>All {ix.total}</button>
        {kinds.map((k) => (
          <button class={`pchip ${f.kind === k ? 'on' : ''}`} aria-pressed={f.kind === k} data-kind={k}
            onClick={() => setFilter('kind', f.kind === k ? null : k)}>{kindTitle(k)} {ix.counts.kind[k]}</button>
        ))}
      </div>
      <div class="runs-filter-r">
        <Seg small label="State" value={(f.state ?? 'all') as string} onChange={(v) => setFilter('state', v === 'all' ? null : v)}
          options={[{ id: 'all', label: 'Any state' }, ...states.map((s) => ({ id: s, label: `${s} ${ix.counts.state[s]}` }))]} />
        {ix.cases.length > 1 && (
          <select aria-label="Case" class="runs-case" value={f.case ?? ''} onChange={(e) => setFilter('case', (e.target as HTMLSelectElement).value || null)}>
            <option value="">Every case</option>
            {ix.cases.map((c) => <option value={c}>{caseTitle(c)}</option>)}
          </select>
        )}
      </div>
    </div>
  )
}

function RunTable() {
  const ix = index.value!
  if (!ix.runs.length) {
    return (
      <div class="empty-state">
        <p>No run matches these filters.</p>
        <button class="btn sm" onClick={clearFilters}>Clear filters</button>
      </div>
    )
  }
  return (
    <div class="runs-scroll">
      <table class="tbl ptbl runs-tbl" aria-label="Runs">
        <thead><tr><th>Kind</th><th>State</th><th class="run-case">Case</th><th>Run</th><th class="run-created">Created</th><th class="num">Took</th></tr></thead>
        <tbody>
          {ix.runs.map((r) => {
            const sub = subtitle(r)
            return (
              <tr class={selected.value === r.id ? 'on' : ''} data-id={r.id} data-kind={r.kind} tabIndex={0} aria-current={selected.value === r.id || undefined}
                onClick={() => select(r.id)} onKeyDown={(e) => onRowKey(e, () => select(r.id))}>
                <td><span class={`run-kind k-${r.kind}`}>{kindTitle(r.kind)}</span></td>
                <td><StateChip r={r} /></td>
                <td class="run-case">{caseTitle(r.case) ?? '—'}</td>
                <td class="run-name" title={r.id}><b>{title(r)}</b>{sub && <small>{sub}</small>}</td>
                <td class="run-created" title={stamp(r.created)}>{ago(r.created)}</td>
                <td class="num">{r.elapsed_s != null ? F.duration(r.elapsed_s) : '—'}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {ix.matched > ix.runs.length && <p class="hint small runs-root">The newest {ix.runs.length} of {ix.matched}.</p>}
    </div>
  )
}

// ---- the detail panel ---------------------------------------------------------------------------------------
function OpenButton(props: { d: RunDetail }) {
  const d = props.d
  const sc = d.kind === 'sweep' ? scenario.value : null
  const busy = S.openingRun.value === d.id
  if (!d.open.available) return <p class="hint small run-noopen">{d.open.how ?? 'This run has no network to open.'}</p>
  return (
    <button class="btn primary" disabled={busy || (d.kind === 'sweep' && sc == null)} onClick={() => A.openRun(d.id, sc)}
      title={d.open.how}>
      <Icon.network size={14} />{busy ? 'Opening…' : d.kind === 'sweep' ? `Open scenario ${sc ?? '—'} in Network view` : d.kind === 'tune' ? 'Open the best point in Network view' : 'Open in Network view'}
    </button>
  )
}

function SweepView(props: { d: RunDetail }) {
  const sw = props.d.sweep!
  const c = useColors()
  const ch = sw.chart
  const by = ch?.by.find((b) => b.param === param.value) ?? ch?.by[0]
  const metrics = sw.summary?.metrics ?? []
  const params = sw.design?.parameters.map((p) => p.name) ?? []
  const col = ch?.column
  return (
    <>
      {sw.note && <p class="hint small">{sw.note}</p>}
      {ch && by && (
        <Card title={`${ch.metric} by ${by.param}`} class="run-chart"
          aside={ch.by.length > 1 ? <Seg small label="Parameter" value={by.param} options={ch.by.map((b) => ({ id: b.param, label: b.param }))} onChange={(v) => (param.value = v)} /> : `${sw.scenarios_done ?? 0} scenarios`}>
          <HourChart height={190} ariaLabel={`${ch.metric} against ${by.param}`} endLabels={false}
            lines={[{ id: 'mean', label: 'Mean', color: c.series[0], values: by.mean, dots: true }]}
            band={{ lo: by.lo, hi: by.hi, color: c.series[0], label: 'Min – max' }}
            xLabels={by.x.map((x) => `${by.param} = ${sig(x)}`)} xTicks={by.x.map((x) => sig(x))}
            tickEvery={by.x.length > 12 ? Math.ceil(by.x.length / 10) : undefined} fmt={sig} />
          <Legend items={[{ label: 'mean over the other parameters', color: c.series[0] }, { label: 'min – max', color: c.series[0], band: true }]} />
        </Card>
      )}
      {metrics.length > 0 && by && (
        <table class="tbl ptbl run-metrics" aria-label="Metric summary">
          <thead><tr><th>Metric</th><th class="num">Min</th><th class="num">Max</th><th class="num">Mean</th><th class="num">Slope vs {by.param}</th><th class="num">R²</th></tr></thead>
          <tbody>{metrics.map((m) => (
            <tr><td>{m.metric}</td><td class="num">{sig(m.min)}</td><td class="num">{sig(m.max)}</td><td class="num">{sig(m.mean)}</td>
              <td class="num">{sig(m.vs[by.param]?.slope)}</td><td class="num">{sig(m.vs[by.param]?.r2)}</td></tr>
          ))}</tbody>
        </table>
      )}
      {!!sw.scenarios?.length && (
        <>
          <h4 class="sub-h">Scenarios <small>{sw.scenario_order ?? ''} · pick one to open</small></h4>
          <table class="tbl ptbl run-scen" aria-label="Scenarios">
            <thead><tr><th>#</th>{params.map((p) => <th class="num">{p}</th>)}{col && <th class="num">{ch!.metric}</th>}<th class="l">Status</th></tr></thead>
            <tbody>{sw.scenarios.map((r) => (
              <tr class={scenario.value === r.scenario ? 'on' : ''} tabIndex={0} aria-current={scenario.value === r.scenario || undefined}
                onClick={() => (scenario.value = r.scenario as number)} onKeyDown={(e) => onRowKey(e, () => (scenario.value = r.scenario as number))}>
                <td>{r.scenario}</td>{params.map((p) => <td class="num">{sig(r[p])}</td>)}{col && <td class="num">{sig(r[col])}</td>}<td class="l" title={(r.status_label as string | null) ?? undefined}>{r.status}</td>
              </tr>
            ))}</tbody>
          </table>
        </>
      )}
    </>
  )
}

function TuneView(props: { d: RunDetail }) {
  const t = props.d.tune!
  const c = useColors()
  const tr = t.trace ?? []
  return (
    <>
      <div class="stats">
        <div class="stat"><span class="stat-l">Status</span><span class="stat-v">{t.status ?? props.d.state}</span></div>
        <div class="stat"><span class="stat-l">Method</span><span class="stat-v">{t.method ?? '—'}</span></div>
        <div class="stat"><span class="stat-l">Evaluations</span><span class="stat-v">{F.count(t.evaluations)}<small>{[t.cache_hits ? `${t.cache_hits} cached` : '', t.relaxed ? `${t.relaxed} relaxed` : ''].filter(Boolean).join(' · ')}</small></span></div>
        <div class="stat"><span class="stat-l">Best objective</span><span class="stat-v">{sig(t.best?.objective)}</span></div>
      </div>
      {t.best?.status === 'relaxed' && (
        <p class="hint small run-relaxed" role="note">{`The best point is ${t.best.status_label ?? 'an optimum with limits relaxed at penalty'}: its prices carry that penalty, not only offer prices.`}</p>
      )}
      {t.best && (
        <dl class="kv run-kv">
          {Object.entries(t.best.params).map(([k, v]) => <><dt>{label(k)}</dt><dd>{sig(v)}</dd></>)}
          {Object.entries(t.best.metrics).map(([k, v]) => <><dt>{label(k)}</dt><dd>{sig(v)}</dd></>)}
        </dl>
      )}
      {tr.length > 1 && (
        <Card title="Objective by evaluation" class="run-chart" aside={t.message ?? ''}>
          <HourChart height={170} ariaLabel="Objective by evaluation" endLabels={false} fmt={sig}
            lines={[{ id: 'obj', label: 'Objective', color: c.series[0], values: tr.map((x) => (typeof x.objective === 'number' ? x.objective : null)), dots: tr.length <= 40 }]}
            xLabels={tr.map((x) => `evaluation ${x.eval}`)} xTicks={tr.map((x) => String(x.eval))}
            tickEvery={tr.length > 12 ? Math.ceil(tr.length / 10) : undefined} />
        </Card>
      )}
    </>
  )
}

function N1View(props: { d: RunDetail }) {
  const n = props.d.n1!
  const s = n.summary
  return (
    <>
      <div class="stats">
        {(['screened', 'ac_confirmed', 'with_violations', 'with_new_violations', 'diverged'] as const).filter((k) => k in s).map((k) => (
          <div class={`stat ${k === 'with_new_violations' && Number(s[k]) > 0 ? 'warn' : ''}`}>
            <span class="stat-l">{({ screened: 'Outages', ac_confirmed: 'AC solved', with_violations: 'With violations', with_new_violations: 'New violations', diverged: 'Unsolvable' } as Record<string, string>)[k]}</span>
            <span class="stat-v">{F.count(s[k] as number)}</span></div>
        ))}
      </div>
      {!!n.worst.length && (
        <table class="tbl ptbl" aria-label="Worst outages">
          <thead><tr><th>#</th><th class="l">Outage</th><th class="num">kV</th><th class="num">Max loading</th><th class="num">Overloads</th><th class="num">Voltage</th></tr></thead>
          <tbody>{n.worst.map((w) => (
            <tr><td>{w.rank}</td><td class="run-out l" title={String(w.label)}>{w.label}{w.new ? <small class="warn"> new</small> : ''}</td>
              <td class="num">{w.kv ?? '—'}</td><td class="num">{F.pct((w.ac_max_loading ?? w.dc_max_loading) as number)}</td>
              <td class="num">{w.overloads}</td><td class="num">{w.voltage_violations}</td></tr>
          ))}</tbody>
        </table>
      )}
    </>
  )
}

// a job's own results: storage paths and ids stay off screen, and the known columns read as people name them
const HIDDEN = new Set(['dir', 'path', 'root', 'run', 'job', 'snapshot', 'fingerprint', 'topology', 'files'])
const LABELS: Record<string, string> = {
  ts: 'Hour', lambda: 'λ ($/MWh)', lmp_median: 'Median LMP', penalty_load_share: 'Load on penalty',
  lmp_load_weighted: 'Load-weighted LMP', lmp_min: 'Lowest LMP', lmp_max: 'Highest LMP', cost_per_h: 'Cost ($/h)',
  load_mw: 'Load (MW)', wind_mw: 'Wind (MW)', solar_mw: 'Solar (MW)', binding_pairs: 'Binding pairs', ms: 'Solve (ms)',
}
const label = (k: string) => LABELS[k] ?? (k.charAt(0).toUpperCase() + k.slice(1)).replace(/_/g, ' ')
const shown = (k: string, v: unknown) => !HIDDEN.has(k) && !(typeof v === 'string' && (v.startsWith('/') || /^[A-Za-z]:\\/.test(v) || /^(?:[a-z]+-)?[0-9a-f]{8,}$/i.test(v)))
function cell(k: string, v: unknown): string {
  if (typeof v === 'boolean') return v ? 'yes' : 'no'
  if (typeof v === 'number') return k.endsWith('_share') ? F.share(v, 1) : sig(v)
  if (typeof v === 'string') return hour(v)
  return v == null ? '—' : String(v)
}

function GenericView(props: { d: RunDetail }) {
  const { summary, table } = props.d
  const rows = table?.rows ?? []
  const cols = rows.length ? Object.keys(rows[0]).filter((c) => !HIDDEN.has(c)).slice(0, 7) : []
  const kv = summary ? Object.entries(summary).filter(([k, v]) => shown(k, v)).slice(0, 14) : []
  return (
    <>
      {kv.length > 0 && <dl class="kv run-kv">{kv.map(([k, v]) => <><dt>{label(k)}</dt><dd>{cell(k, v)}</dd></>)}</dl>}
      {table && (
        <>
          <h4 class="sub-h">{label(table.name)} <small>{rows.length} of {table.total}</small></h4>
          <div class="runs-scroll x"><table class="tbl ptbl" aria-label={label(table.name)}>
            <thead><tr>{cols.map((c) => <th class={typeof rows[0][c] === 'number' ? 'num' : 'l'}>{label(c)}</th>)}</tr></thead>
            <tbody>{rows.map((r) => <tr>{cols.map((c) => <td class={typeof r[c] === 'number' ? 'num' : 'l'}>{cell(c, r[c])}</td>)}</tr>)}</tbody>
          </table></div>
        </>
      )}
    </>
  )
}

// what made the run, in words: hashes, fingerprints and ids stay with the copied command
function Provenance(props: { p: Record<string, any> }) {
  const p = props.p
  const rows: [string, string][] = []
  if (p.tool) rows.push(['Version', `${p.tool.version} · ${p.tool.engine} engine`])
  if (p.case?.id) rows.push(['Case', caseTitle(p.case.id)!])
  if (p.seed != null) rows.push(['Seed', String(p.seed)])
  if (p.cached != null) rows.push(['From the cache', p.cached ? 'yes' : 'no'])
  if (!rows.length) return null
  return <details class="run-more"><summary>Provenance</summary><dl class="kv run-kv">{rows.map(([k, v]) => <><dt>{k}</dt><dd>{v}</dd></>)}</dl></details>
}

function Detail() {
  const id = selected.value
  const d = detail.value
  if (!id) return <p class="hint">Pick a run for its results, to copy the command that runs it again, or to open it on the map.</p>
  if (detailError.value) return <ErrorState title="This run could not be read" message={detailError.value} onRetry={loadDetail} />
  if (!d || d.id !== id) return <Loading>Reading the run…</Loading>
  const edits = d.edit_lines ?? []
  const notice = caseNotice(d.case)
  const again = d.same_run == null ? '' : d.same_run ? ' (a finished run answers from its stored result)'
    : d.per_request ? '' : ' (a new run: the engine or the case has changed since)'
  return (
    <div class="run-detail-body" data-id={d.id} data-kind={d.kind}>
      <header class="run-h">
        <span class={`run-kind k-${d.kind}`}>{kindTitle(d.kind)}</span>
        <StateChip r={d} />
        <span class="muted small">{caseTitle(d.case) ?? 'No case'} · {when(d.created)}{d.elapsed_s != null ? ` · took ${F.duration(d.elapsed_s)}` : ''}</span>
      </header>
      <h3 class="run-title" title={d.id}>{title(d)}</h3>
      {/* the notice its case carries, whole: the run's results are that case's */}
      {notice && <p class="banner run-notice" role="note">{notice}</p>}
      <div class="run-actions"><OpenButton d={d} />
        {d.reproduce && <button class="btn" title={`Copy the command that runs this again${again}`}
          onClick={() => A.copy(runnable(d.reproduce!), 'Command')}>Copy command</button>}
        {d.mcp && <button class="btn" title="Copy the matching MCP tool call (name and arguments)"
          onClick={() => A.copy(JSON.stringify({ name: d.mcp!.tool, arguments: d.mcp!.arguments }, null, 1), 'MCP call')}>Copy as MCP call</button>}</div>
      {/* the error's code and any fix that is a command line stay with the copied command */}
      {d.error_detail && <ErrorState title="The run failed" message={F.plain(d.error_detail.message)}
        hint={d.error_detail.fix && !/`|--\w/.test(d.error_detail.fix) ? F.plain(d.error_detail.fix) : undefined} />}
      {d.detail_note && <p class="hint small">{d.detail_note}</p>}
      {d.progress && ACTIVE.includes(d.state) && (
        <p class="progress">{F.count(d.progress.done)} / {F.count(d.progress.total)}{d.progress.eta_s != null ? ` · about ${F.duration(d.progress.eta_s)} left` : ''}</p>
      )}
      {d.sweep && <SweepView d={d} />}
      {d.tune && <TuneView d={d} />}
      {d.n1 && <N1View d={d} />}
      {(d.summary || d.table) && <GenericView d={d} />}
      {edits.length > 0 && (
        <p class="hint small run-edits" title={edits.join('\n')}>{plural(edits.length, 'edit')} on {caseTitle(d.case)}
          {d.open.available ? '; Open in Network view lists them.' : '.'}</p>
      )}
      {d.provenance && <Provenance p={d.provenance} />}
    </div>
  )
}

// ---- the page ------------------------------------------------------------------------------------------------
function EmptyRuns() {
  const ix = index.value!
  const net = S.network.value
  return (
    <div class="empty-state runs-empty">
      <p>No runs yet. Jobs that agents start, time series and saved snapshots appear here, live.</p>
      <div class="runs-empty-actions">
        <button class="btn primary" onClick={() => A.connectAgent()}>Copy the MCP connect line</button>
        {ix.examples.length > 0 && <button class="btn" title="Example commands an agent (or you) can run from any directory"
          onClick={() => A.copy(ix.examples.map(runnable).join('\n'), 'Example commands')}>Copy example commands</button>}
        {net && S.editable.value && <button class="btn" onClick={() => A.handOff()}>Hand this session to an agent</button>}
      </div>
    </div>
  )
}

function RunsPage() {
  useEffect(() => {
    A.loadAgentInfo(true)
    refresh()
    return () => { if (timer) clearTimeout(timer); timer = null }
  }, [])
  const ix = index.value
  if (error.value && !ix) {
    return (
      <div class="page">
        <ErrorState title="The run index could not be read" message={error.value} onRetry={refresh}>
          {filtered() && <button class="btn" onClick={clearFilters}>Clear filters</button>}
        </ErrorState>
      </div>
    )
  }
  if (!ix) return <div class="page"><Loading>Reading the run index…</Loading></div>
  return (
    <div class="page runs" aria-label="Runs">
      <header class="page-h">
        <div>
          <span class="page-kicker">Agent jobs, time series and saved snapshots</span>
          <h2>Runs</h2>
        </div>
        <div class="page-ctl">
          {ix.active > 0 && !error.value && <span class="runs-live" aria-live="polite"><span class="spin" />{ix.active} running · refreshing</span>}
          <button class="btn" onClick={() => refresh()}>Refresh</button>
        </div>
      </header>
      {error.value && (
        <p class="runs-stale" role="alert">Could not refresh: {error.value}. Showing the last index; trying again.
          <button class="btn sm" onClick={() => refresh()}>Retry now</button></p>
      )}
      {ix.total === 0 ? <EmptyRuns /> : (
        <>
          <Filters />
          <div class="runs-grid">
            <section class="pcard runs-list"><RunTable /></section>
            <section class="pcard run-detail" aria-label="Run detail"><Detail /></section>
          </div>
        </>
      )}
    </div>
  )
}

function RunsSummary() {
  const ix = index.value
  if (!ix) return <div class="summary" />
  const newest = ix.runs[0]?.created
  return (
    <div class="summary" aria-label="Runs summary">
      <div class="ro" data-p="1"><span class="ro-l">Runs</span><span class="ro-v">{F.count(ix.total)}</span></div>
      <div class={`ro ${ix.active ? 'warn' : ''}`} data-p="1"><span class="ro-l">Running</span><span class="ro-v">{F.count(ix.active)}</span></div>
      <div class="ro" data-p="2"><span class="ro-l">Failed</span><span class="ro-v">{F.count((ix.counts.state.failed ?? 0) + (ix.counts.state.lost ?? 0))}</span></div>
      <div class="ro" data-p="3"><span class="ro-l">Newest</span><span class="ro-v">{ago(newest)}</span></div>
    </div>
  )
}

registerPage({ id: 'runs', title: 'Runs', description: 'Agent jobs, time series and saved snapshots, opened back on the map',
  key: 'r', order: 40, icon: Icon.runs, Page: RunsPage, Summary: RunsSummary })
