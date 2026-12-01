// SPP's sections of the Markets view: they render after the generic panels', one registered id
// `spp:<panel>:<name>` per section, so they show only while SPP is the market on screen (chatlmp-markets frontend-ext
// README, "Market sections"). The view's market and day come from the URL the view keeps (`?market=&mday=`): the
// section is remounted when either changes, because the parent panel is keyed on them. Importing chatlmp-markets'
// state.ts by a relative path would tie this extension to where that checkout sits.
import type { ComponentChildren } from 'preact'
import { useEffect, useState } from 'preact/hooks'
import * as F from '@chatlmp/format'
import { registerPanelSection } from '@chatlmp/ext/providers'
import { Card } from '@chatlmp/pages/chart'
import { ErrorState, Loading } from '@chatlmp/ui/widgets'
import { op, OpError, type AreasDoc, type BackcastDoc, type ConstraintsDoc, type CurvesDoc, type DcTiesDoc, type ListMarket, type ParamsDoc } from './api'
import { rungVerdict } from './verdict'

const day = () => new URLSearchParams(location.search).get('mday')
// The citation SPP's terms ask for (chatlmp_spp/files.py `CREDIT`): shown on every card, never collapsed.
const CREDIT = 'Source: Southwest Power Pool (SPP), Integrated Marketplace portal (portal.spp.org)'
const Credit = () => <p class="mk-muted mk-credit" role="note">{CREDIT}</p>
const COMPONENTS = [
  { id: 'MEC', what: 'energy, one price per balancing area', sign: '+' },
  { id: 'MLC', what: 'marginal loss, published', sign: '+' },
  { id: 'MCC', what: 'marginal congestion, published', sign: '+' },
]
const RUNGS = ['E0', 'E1', 'E2', 'E3'] as const

interface Answer<T> { data: T | null; error: OpError | null }

function useOp<T>(name: string, inputs: Record<string, unknown>): Answer<T> {
  const key = JSON.stringify(inputs)
  const [state, setState] = useState<{ key: string; data: T | null; error: OpError | null }>({ key: '', data: null, error: null })
  useEffect(() => {
    let live = true
    op<T>(name, inputs)
      .then((data) => { if (live) setState({ key, data, error: null }) })
      .catch((e) => { if (live) setState({ key, data: null, error: e instanceof OpError ? e : new OpError('internal', String(e?.message || e), null) }) })
    return () => { live = false }
  }, [name, key])
  return state.key === key ? state : { data: null, error: null }
}

// ---- what a result says must be read before its numbers ------------------------------------------------------------
// As the Markets view's own panels show it (chatlmp-markets panels/common.tsx `Marks`, which an extension of another
// package cannot import): the result's `synthetic` warning (also when only its provenance carries the mark, or says it
// cannot tell), the files' `issues`, and the market's notes. SPP's own `spp.*` ops put what the files said in `notes`, so
// those are shown too. Several results' marks are shown once each.
interface Marked { command?: string; synthetic?: string; issues?: string[]; notes?: string[]; market_notes?: string[]; provenance?: { synthetic?: boolean | null; synthetic_reason?: string } }

function marksOf(docs: (Marked | null | undefined)[]): { synthetic: string[]; issues: string[]; notes: string[] } {
  const synthetic: string[] = [], issues: string[] = [], notes: string[] = []
  const add = (into: string[], xs: (string | null | undefined)[]) => { for (const x of xs) if (x && !into.includes(x)) into.push(x) }
  for (const d of docs) {
    if (!d) continue
    const prov = d.provenance
    const why = prov?.synthetic_reason ? ` (${prov.synthetic_reason})` : ''
    add(synthetic, [d.synthetic ?? (prov?.synthetic === true ? `SYNTHETIC: what this result read is invented test data${why}. Never present these numbers as real.`
      : prov?.synthetic === null ? `UNKNOWN whether this data is real${why}: do not present these numbers as real without checking.` : null)])
    add(issues, d.issues ?? [])
    add(notes, [...(d.market_notes ?? []), ...(d.command?.startsWith('spp.') ? d.notes ?? [] : [])])
  }
  return { synthetic, issues, notes }
}

function Marks(props: { docs: (Marked | null | undefined)[] }) {
  const { synthetic, issues, notes } = marksOf(props.docs)
  if (!synthetic.length && !issues.length && !notes.length) return null
  return (
    <div class="mk-marks">
      {synthetic.map((s) => <div class="mk-synthetic" role="alert"><b>Invented data</b><span>{s}</span></div>)}
      {issues.length > 0 && (
        <details class="mk-issues"><summary>{issues.length === 1 ? '1 issue' : `${issues.length} issues`} in the files read</summary>
          <ul class="mk-notes">{issues.map((x) => <li class="bad">{x}</li>)}</ul></details>
      )}
      {notes.length > 0 && <ul class="mk-notes mk-market-notes" aria-label="What SPP's package says">{notes.map((x) => <li>{x}</li>)}</ul>}
    </div>
  )
}

/** Loading, refused, or the content, led by the result's marks (`Marks`). */
function Answered<T>(props: { a: Answer<T>; what: string; children: (d: T) => ComponentChildren }) {
  const e = props.a.error
  if (e) {
    return e.missing
      ? <div class="mk-missing" role="status"><b>{props.what}: not on disk</b><span>{e.message}</span>{e.fix && <small>{e.fix}</small>}</div>
      : <ErrorState title={`${props.what} unavailable`} message={e.message} hint={e.fix} />
  }
  if (!props.a.data) return <Loading>Loading {props.what.toLowerCase()}…</Loading>
  return <><Marks docs={[props.a.data as Marked]} />{props.children(props.a.data)}</>
}

// As the Markets view writes money (chatlmp-markets panels/common.tsx, which an extension of another package cannot import):
// the core's dollar format with the result's own currency in place of the sign. Nothing is converted.
const SYMBOLS: Record<string, string> = { USD: '$', CAD: 'C$' }
const symbol = (currency: string) => SYMBOLS[currency] ?? `${currency} `
const money = (v: number | null | undefined, currency: string, digits = 2) => F.usd(v, digits).replace('$', () => symbol(currency))
const mw = (v: number | null | undefined) => (v == null ? '—' : F.mw(v))
const Flag = (props: { tone: 'ok' | 'bad' | ''; children: ComponentChildren }) => <span class={`mk-flag ${props.tone}`}>{props.children}</span>

// ---- component map ----------------------------------------------------------------------------------------------
function ComponentMap() {
  const a = useOp<AreasDoc>('spp.areas', { day: day() })
  const t = useOp<DcTiesDoc>('spp.dc-ties', { catalogue: true, day: day() })
  return (
    <Card title="SPP: two balancing areas, two energy prices" aside="LMP = MEC + MLC + MCC, all added as published">
      <Credit />
      <Answered a={a} what="Balancing areas">{(d) => (
        <>
          <table class="ptbl mk-tbl" aria-label="SPP balancing areas">
            <thead><tr><th>Area</th><th>In files</th><th>Interconnection</th><th>Reference</th><th>MEC intervals</th><th>MEC min</th><th>MEC mean</th><th>MEC max</th></tr></thead>
            <tbody>{d.areas.map((x) => {
              const m = d.mec?.find((r) => r.area === x.id || r.area === x.file_code)
              // how many intervals the statistics cover, so one hour read is never taken for the day
              return <tr><td><b>{x.id}</b></td><td>{x.file_code ?? '—'}</td><td>{x.interconnection}</td>
                <td title={x.reference.weights ?? ''}>{x.reference.kind === 'weights' ? 'distributed load' : x.reference.kind}</td>
                <td>{m ? m.intervals : '—'}</td><td>{money(m?.min, d.currency)}</td><td>{money(m?.mean, d.currency)}</td><td>{money(m?.max, d.currency)}</td></tr>
            })}</tbody>
          </table>
          <p class="hint">{d.mec_spread
            ? <>East minus West MEC on {d.day}: mean {money(d.mec_spread.east_minus_west_mean, d.currency)}, largest gap {money(d.mec_spread.abs_max, d.currency)}. Quote a price with its area, never as "the SPP price".</>
            : <>Never quote "the SPP price" without the area.</>}</p>
        </>
      )}</Answered>
      <table class="ptbl mk-tbl" aria-label="SPP price components">
        <thead><tr><th>Component</th><th>What it is</th><th>Sign in LMP</th></tr></thead>
        <tbody>{COMPONENTS.map((c) => <tr><td><b>{c.id}</b></td><td>{c.what}</td><td>{c.sign}</td></tr>)}</tbody>
      </table>
      <Answered a={t} what="West DC Ties">{(d) => (
        <table class="ptbl mk-tbl" aria-label="West DC Ties">
          <thead><tr><th>West DC Tie</th><th>Limit (MW)</th><th>Nominal (MW)</th><th>Status</th></tr></thead>
          <tbody>{d.catalogue.map((c) => <tr><td><b>{c.tie}</b></td><td>{mw(c.limit_mw)}</td><td>{mw(c.nominal_mw)}</td>
            <td>{c.in_market ? <Flag tone="ok">in market</Flag> : <Flag tone="">{c.status}</Flag>}</td></tr>)}</tbody>
        </table>
      )}</Answered>
    </Card>
  )
}

// ---- constraints: what set the shadow price ---------------------------------------------------------------------
function ConstraintFlags() {
  const a = useOp<ConstraintsDoc>('markets.constraints', { market: 'spp', day: day(), limit: 200 })
  return (
    <Card title="SPP: what set each shadow price" aside={a.data ? `a breached real-time constraint is priced at the ${money(1500, a.data.currency, 0)} VRL` : undefined}>
      <Credit />
      <Answered a={a} what="Binding constraints">{(d) => {
        const vrl = d.constraints.filter((c) => c.penalty_priced > 0)
        return (
          <>
            <div class="tiles mk-tiles">
              <div class="tile"><span class="tile-l">VRL-priced</span><span class="tile-v">{d.penalty_priced_rows}</span><span class="tile-s">of {d.binding_rows} binding rows: an administrative price, not a redispatch cost</span></div>
              <div class="tile"><span class="tile-l">Market-to-market</span><span class="tile-v">{d.m2m_rows ?? 'not marked'}</span><span class="tile-s">of {d.binding_rows} binding rows on a market-to-market flowgate, priced at MISO's shadow price, an external price</span></div>
            </div>
            {vrl.length > 0 && <table class="ptbl mk-tbl" aria-label="VRL-priced constraints">
              <thead><tr><th>Constraint</th><th>Intervals at VRL</th><th>Intervals bound</th><th>Largest shadow price</th></tr></thead>
              <tbody>{vrl.map((c) => <tr><td>{c.constraint}</td><td><Flag tone="bad">{c.penalty_priced}</Flag></td><td>{c.intervals}</td><td>{money(c.max_mu, d.currency)}</td></tr>)}</tbody>
            </table>}
          </>
        )
      }}</Answered>
    </Card>
  )
}

// ---- reserves: requirement sets and the posted curves --------------------------------------------------------------
function ReserveSets() {
  const list = useOp<{ markets: ListMarket[] }>('markets.list', { market: 'spp' })
  const curves = useOp<CurvesDoc>('spp.curves', { day: day(), interval: '0' })
  return (
    <Card title="SPP: requirement sets by balancing area" aside="the same reserve can meet several families (cascading)">
      <Credit />
      <Answered a={list} what="Requirement sets">{(d) => {
        const m = d.markets[0]
        const sets = [...new Set(m.requirements.map((r) => r.locations))]
        return (
          <table class="ptbl mk-tbl" aria-label="SPP requirement sets">
            <thead><tr><th>Set</th><th>Requirement</th><th>Products</th><th>Sense</th><th>Curve</th></tr></thead>
            <tbody>{sets.flatMap((s) => m.requirements.filter((r) => r.locations === s).map((r) =>
              <tr><td>{s}</td><td>{r.id}</td><td>{r.products.join(', ')}</td><td>{r.sense === 'min' ? '≥' : '≤'}</td><td>{r.curve ?? '—'}</td></tr>))}</tbody>
          </table>
        )
      }}</Answered>
      <Answered a={curves} what="Posted scarcity curves">{(d) => (
        <>
          <table class="ptbl mk-tbl" aria-label="Posted scarcity curves">
            <thead><tr><th>Product</th><th>Area</th><th>Hour end (UTC)</th><th>Requirement (MW)</th><th>Curve ({symbol(d.currency).trim()}/MW at MW short)</th><th>Rule</th></tr></thead>
            <tbody>{d.curves.map((c) => <tr><td>{c.product}</td><td>{c.area}</td><td>{c.end.slice(11, 16)}</td><td>{mw(c.requirement_mw)}</td>
              <td>{c.points.map((p) => `${money(p.price, d.currency)} at ${mw(p.mw)}`).join(', ')}</td>
              <td>{c.rule.checked ? <Flag tone={c.rule.matches ? 'ok' : 'bad'}>{c.rule.matches ? 'matches' : 'differs'}</Flag> : <span title={c.rule.note} class="mk-muted">not checked</span>}</td></tr>)}</tbody>
          </table>
          {d.missing.length > 0 && <p class="hint">Not on disk for this hour: {d.missing.map((x) => x.product).join(', ')}.</p>}
        </>
      )}</Answered>
    </Card>
  )
}

// ---- the scoreboard by rung ---------------------------------------------------------------------------------------------
// The verdict is the op's `ok` for every rung (`verdict.ts`): a failed or empty run never reads as report-only. E0 and E1
// score the day on screen (`mday`) when the view names one, else the newest day; E2 and E3 read the stored week. The board
// runs the four reads, so their marks are shown once above the table rather than in every row.
function useRung(rung: (typeof RUNGS)[number]): Answer<BackcastDoc> {
  const stored = rung === 'E2' || rung === 'E3'
  const on = stored ? null : day()
  return useOp<BackcastDoc>('markets.backcast', { market: 'spp', rung, days: stored ? 7 : 1, start: on ?? undefined, stored: stored || undefined })
}

function RungRow(props: { rung: (typeof RUNGS)[number]; bar: string; a: Answer<BackcastDoc> }) {
  const a = props.a
  const v = a.data ? rungVerdict(a.data) : null
  const cell = a.error
    ? <span class="mk-muted" title={a.error.fix ?? ''}>{a.error.message}</span>
    : !a.data || !v ? <Loading>…</Loading>
      : <>{v.tone ? <Flag tone={v.tone}><span title={v.title}>{v.label}</span></Flag> : <span class="mk-muted" title={v.title}>{v.label}</span>}{' '}
        <span class="mk-muted">{a.data.days.length ? a.data.days.join(', ') : 'no day scored'}</span></>
  return <tr><td><b>{props.rung}</b></td><td>{props.bar}</td><td>{cell}</td></tr>
}

function RungBoard() {
  const list = useOp<{ markets: ListMarket[] }>('markets.list', { market: 'spp' })
  const rungs = RUNGS.map((r) => useRung(r))  // a fixed list, so the hooks run in the same order every render
  return (
    <Card title="SPP: the ladder by rung" aside="E0 bars are hard; E1 and E2 are report-only until measured">
      <Credit />
      <Answered a={list} what="The ladder">{(d) => (
        <>
          <Marks docs={rungs.map((a) => a.data as Marked | null)} />
          <table class="ptbl mk-tbl" aria-label="SPP ladder">
            <thead><tr><th>Rung</th><th>Bar</th><th>Last result</th></tr></thead>
            <tbody>{RUNGS.map((r, i) => <RungRow rung={r} a={rungs[i]} bar={d.markets[0].ladder.find((x) => x.id === r)?.bar ?? 'not defined'} />)}</tbody>
          </table>
        </>
      )}</Answered>
    </Card>
  )
}

// ---- your files and the terms ------------------------------------------------------------------------------------------
// The package ships no downloader: you download SPP's files yourself and `chatlmp spp import` copies them in. SPP's terms
// are dated, cited parameter rows (`markets.params --prefix data.terms.`), shown under the prices they govern.
function TermsStatus() {
  const a = useOp<ParamsDoc>('markets.params', { market: 'spp', prefix: 'data.terms.' })
  return (
    <Card title="SPP: your files and the terms" aside="non-commercial use with citation; commercial use needs SPP's written permission">
      <Credit />
      <div class="tiles mk-tiles">
        <div class="tile"><span class="tile-l">Downloader</span><span class="tile-v">none</span>
          <span class="tile-s">download SPP's files yourself; chatlmp spp import --files copies them in</span></div>
      </div>
      <Answered a={a} what="Terms">{(d) => (
        <table class="ptbl mk-tbl" aria-label="SPP's terms">
          <thead><tr><th>Term</th><th>Value</th><th>Source</th></tr></thead>
          <tbody>{d.params.map((p) => <tr><td title={p.note ?? ''}>{p.key.replace('data.terms.', '')}</td><td>{String(p.value)}</td>
            <td>{p.cite?.doc ?? '—'}</td></tr>)}</tbody>
        </table>
      )}</Answered>
    </Card>
  )
}

registerPanelSection({ id: 'spp:prices:components', tool: 'markets', order: 10, Component: ComponentMap })
registerPanelSection({ id: 'spp:prices:terms', tool: 'markets', order: 20, Component: TermsStatus })
registerPanelSection({ id: 'spp:constraints:flags', tool: 'markets', order: 10, Component: ConstraintFlags })
registerPanelSection({ id: 'spp:reserves:sets', tool: 'markets', order: 10, Component: ReserveSets })
registerPanelSection({ id: 'spp:scoreboard:rungs', tool: 'markets', order: 10, Component: RungBoard })
