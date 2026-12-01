// PJM's sections of the Markets view (README.md): each reads the op an agent reads, and a refusal shows its reason and
// fix. The market and day come from the URL, which the view keeps current (README.md says why).
import type { ComponentChildren } from 'preact'
import { useEffect, useState } from 'preact/hooks'
import { registerPanelSection } from '@chatlmp/ext/providers'
import * as F from '@chatlmp/format'
import { Card } from '@chatlmp/pages/chart'
import { Loading } from '@chatlmp/ui/widgets'

interface OpError { code: string; message: string; fix: string | null }
interface Answer<T> { data: T | null; error: OpError | null }
// What every op result says must be read before its numbers (chatlmp-markets `READ_FIRST`): its invented-data mark, the
// adapter's issues and what this market's package says.
interface Doc {
  synthetic?: string | null; issues?: string[]; market_notes?: string[]
  provenance?: { synthetic?: boolean | null; synthetic_reason?: string | null }
}

const here = () => {
  const q = new URLSearchParams(location.search)
  return { market: q.get('market'), day: q.get('mday') }
}

async function call<T>(name: string, inputs: Record<string, unknown>): Promise<T> {
  const route = name.startsWith('pjm.') ? 'pjm' : 'markets'
  const body = Object.fromEntries(Object.entries(inputs).filter(([, v]) => v !== undefined && v !== null && v !== ''))
  const res = await fetch(`/api/${route}/op/${encodeURIComponent(name)}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  const doc = await res.json().catch(() => null)
  if (!res.ok || doc?.error) {
    const e = doc?.error
    throw { code: e?.code ?? 'internal', message: e?.message ?? `${res.status} ${res.statusText}`, fix: e?.fix ?? null } as OpError
  }
  return doc as T
}

function useOp<T>(name: string, inputs: Record<string, unknown> | null): Answer<T> {
  const key = inputs ? JSON.stringify(inputs) : ''
  const [state, setState] = useState<{ key: string; data: T | null; error: OpError | null }>({ key: '', data: null, error: null })
  useEffect(() => {
    if (!inputs) return
    let live = true
    setState({ key: '', data: null, error: null })
    call<T>(name, inputs).then(
      (data) => { if (live) setState({ key, data, error: null }) },
      (e: OpError) => { if (live) setState({ key, data: null, error: e }) },
    )
    return () => { live = false }
  }, [name, key])
  return { data: state.key === key ? state.data : null, error: state.error }
}

// The rule of the Markets view's own `marksOf` and `Marks` (chatlmp-markets frontend-ext/panels/common.tsx), which the core
// gives one extension no alias to import from another: a result's `synthetic` warning (also when only its provenance
// carries the mark, or says it cannot tell), its issues and the market's notes, above the section's own content.
function marksOf(doc: Doc | null | undefined): { synthetic: string | null; issues: string[]; notes: string[] } {
  const prov = doc?.provenance
  const synthetic = doc?.synthetic
    ?? (prov?.synthetic === true ? `SYNTHETIC: what this result read is invented test data${prov.synthetic_reason ? ` (${prov.synthetic_reason})` : ''}. Never present these numbers as real.`
      : prov?.synthetic === null ? `UNKNOWN whether this data is real${prov.synthetic_reason ? ` (${prov.synthetic_reason})` : ''}: do not present these numbers as real without checking.`
        : null)
  return { synthetic, issues: doc?.issues ?? [], notes: doc?.market_notes ?? [] }
}

function Marks(props: { doc: Doc | null | undefined }) {
  const { synthetic, issues, notes } = marksOf(props.doc)
  if (!synthetic && !issues.length && !notes.length) return null
  return (
    <div class="mk-marks">
      {synthetic && <div class="mk-synthetic" role="alert"><b>Invented data</b><span>{synthetic}</span></div>}
      {issues.length > 0 && (
        <details class="mk-issues"><summary>{issues.length === 1 ? '1 issue' : `${issues.length} issues`} in the files read</summary>
          <ul class="mk-notes">{issues.map((x) => <li class="bad">{x}</li>)}</ul></details>
      )}
      {notes.length > 0 && <ul class="mk-notes mk-market-notes" aria-label="What PJM's package says">{notes.map((x) => <li>{x}</li>)}</ul>}
    </div>
  )
}

/** Loading, refused, or the content, led by the result's marks (`Marks`). */
function Answered<T extends Doc>(props: { a: Answer<T>; what: string; children: (d: T) => ComponentChildren }) {
  const e = props.a.error
  if (e) {
    return (
      <div class="mk-missing" role="status">
        <b>{props.what}: {e.code === 'unavailable' ? 'not recorded yet' : 'unavailable'}</b>
        <span>{e.message}</span>
        {e.fix && <small>{e.fix}</small>}
      </div>
    )
  }
  if (!props.a.data) return <Loading>Reading {props.what.toLowerCase()}…</Loading>
  return <><Marks doc={props.a.data} />{props.children(props.a.data)}</>
}

/** A result's own notes (the op's `notes`: what it could not read, how to take its counts). */
function Notes(props: { notes: string[] | undefined }) {
  return props.notes?.length ? <ul class="mk-notes">{props.notes.map((x) => <li>{x}</li>)}</ul> : null
}

// Money is labelled from the `currency` of the result it belongs to and never converted: the rule of the Markets view's
// own `money` (panels/common.tsx), which the core gives one extension no alias to import from another.
const SYMBOLS: Record<string, string> = { USD: '$', CAD: 'C$' }
const money = (v: number | null | undefined, currency: string, digits = 2) =>
  F.usd(v, digits).replace('$', () => SYMBOLS[currency] ?? `${currency} `)
const mw = (v: number | null | undefined) => (v == null ? '—' : `${Math.round(v).toLocaleString()} MW`)

// ---- Prices: the component map ----------------------------------------------------------------------------------
interface Component { id: string; sources: Record<string, string>; sign: Record<string, number> }
interface ListDoc extends Doc { markets: { id: string; currency: string; components: Component[]; areas: { energy_name: string }[] }[] }
interface DecomposeDoc extends Doc { day: string; currency: string; day_range: Record<string, { min: number | null; mean: number | null; max: number | null }> }
const MEANING: Record<string, string> = {
  energy: 'the system energy price: the load-weighted reference price, not a hub',
  congestion: 'the published congestion price at each pnode',
  loss: 'the published marginal loss price; strip it before comparing to an ERCOT lambda',
}

function Components() {
  const { market, day } = here()
  const list = useOp<ListDoc>('markets.list', market === 'pjm' ? { market: 'pjm' } : null)
  const dec = useOp<DecomposeDoc>('markets.decompose', market === 'pjm' ? { market: 'pjm', day, limit: 1 } : null)
  if (market !== 'pjm') return null
  const comps = list.data?.markets[0]?.components ?? []
  const currency = list.data?.markets[0]?.currency
  const inDay = (v: number | null | undefined) => (dec.data ? money(v, dec.data.currency) : '—')
  return (
    <Card title="PJM components" aside="LMP = system energy price + congestion price + marginal loss price (all sign +1)">
      <Marks doc={dec.data} />
      <Answered a={list} what="The components">{() => (
        <table class="ptbl mk-tbl">
          <thead><tr><th>Component</th><th>Sign</th><th>Day-ahead column</th><th>Meaning</th><th>Day min</th><th>Mean</th><th>Max</th></tr></thead>
          <tbody>{comps.map((c) => {
            const r = dec.data?.day_range[c.id]
            return (
              <tr><td><b>{c.id}</b></td><td>{c.sign.da_hrl_lmps > 0 ? '+1' : '−1'}</td><td><code>{c.sources.da_hrl_lmps}</code></td>
                <td>{MEANING[c.id] ?? ''}</td><td>{inDay(r?.min)}</td><td>{inDay(r?.mean)}</td><td>{inDay(r?.max)}</td></tr>
            )
          })}</tbody>
        </table>
      )}</Answered>
      {dec.error && <Answered a={dec} what="The day's prices">{() => null}</Answered>}
      {currency && <small>A shortage interval's energy component can reach {money(3700, currency, 0)}: it includes the reserve penalty factors.</small>}
    </Card>
  )
}

// ---- Constraints: penalty-priced flags -------------------------------------------------------------------------
interface ConstraintsDoc extends Doc {
  currency: string; binding_rows: number; penalty_priced_rows: number; penalty_prices: { class: string; prices: (number | null)[] }[]
  constraints: { constraint: string; intervals: number; mass: number | null; max_mu: number | null; penalty_priced: number; penalty_class: string | null }[]
}

function Penalties() {
  const { market, day } = here()
  const a = useOp<ConstraintsDoc>('markets.constraints', market === 'pjm' ? { market: 'pjm', day, limit: 200 } : null)
  if (market !== 'pjm') return null
  return (
    <Card title="Penalty-priced constraints" aside={a.data ? `by default, day-ahead dispatch run ${money(30000, a.data.currency, 0)}, pricing run ${money(2000, a.data.currency, 0)}` : undefined}>
      <Answered a={a} what="Binding constraints">{(d) => {
        const hit = d.constraints.filter((c) => c.penalty_priced > 0)
        return (
          <>
            <p class="hint">{d.penalty_priced_rows} of {d.binding_rows} binding rows sit at a penalty value: the penalty
              set that shadow price, not redispatch. Classes: {d.penalty_prices.map((p) => `${p.class} ${p.prices.map((x) => money(x, d.currency)).join('/')}`).join(' · ')}.</p>
            {hit.length > 0 && (
              <table class="ptbl mk-tbl">
                <thead><tr><th>Constraint</th><th>Penalty-priced</th><th>Class</th><th>Max μ</th></tr></thead>
                <tbody>{hit.map((c) => <tr><td>{c.constraint}</td><td>{c.penalty_priced}/{c.intervals}</td><td>{c.penalty_class}</td><td>{money(c.max_mu, d.currency)}</td></tr>)}</tbody>
              </table>
            )}
          </>
        )
      }}</Answered>
    </Card>
  )
}

interface GraphDoc extends Doc { as_of: string | null; notes: string[]; contingencies: { total: number; active: number }; graph: { stations: number; edges: number; by_kv: Record<string, number> }; top_stations: { station: string; degree: number }[] }

function Contingencies() {
  const { market } = here()
  const a = useOp<GraphDoc>('pjm.contingency-graph', market === 'pjm' ? { limit: 10 } : null)
  if (market !== 'pjm') return null
  return (
    <Card title="Contingency list" aside="public; edges inferred from single-line contingencies, no impedances or coordinates">
      <Answered a={a} what="The contingency list">{(d) => (
        <p class="hint">As of {d.as_of ?? 'unknown'}: {d.contingencies.active} active of {d.contingencies.total} contingencies give
          {' '}{d.graph.stations} stations and {d.graph.edges} edges ({Object.entries(d.graph.by_kv).map(([k, n]) => `${n} at ${k} kV`).join(', ')}).
          {' '}Most connected: {d.top_stations.map((s) => `${s.station} (${s.degree})`).join(', ')}.</p>
      )}</Answered>
      {a.data && <Notes notes={a.data.notes} />}
    </Card>
  )
}

// ---- Reserves: by requirement set -------------------------------------------------------------------------------
interface Stats { n: number; min: number | null; mean: number | null; max: number | null }
interface ReservesDoc extends Doc {
  currency: string; feed: string; days: string[]; notes: string[]; cascade: { violations: number; examples: string[] }
  implied_mssc: (Stats & { inferred: boolean }) | null
  requirement_sets: {
    set: string; locale: string; requirements: { id: string; products: string[] }[]
    products: { product: string; intervals: number; mcp: Stats; requirement_mw: Stats; cleared_mw: Stats; shortage_intervals: number | null; price_at_or_above_step1_intervals: number; cap: number | null }[]
  }[]
}
// Requirement and cleared MW side by side, statistic for statistic (a mean requirement beside the most cleared in any
// interval would read as covered every hour); whether an interval was short is the shortage column.
const meanMax = (s: Stats | undefined) => (s && s.n ? `${mw(s.mean)} · ${mw(s.max)}` : '—')

function Reserves() {
  const { market, day } = here()
  const a = useOp<ReservesDoc>('pjm.reserves', market === 'pjm' ? { day } : null)
  if (market !== 'pjm') return null
  return (
    <Card title="Reserve clearing by requirement set" aside="a shortage interval's price includes the reserve penalty factor">
      <Answered a={a} what="Reserve results">{(d) => (
        <>
          {d.requirement_sets.map((s) => (
            <>
              <h4>{s.set === 'rto' ? 'RTO' : 'Sub-zone'} ({s.locale})</h4>
              <table class="ptbl mk-tbl">
                <thead><tr><th>Product</th><th>Mean price</th><th>Max price</th><th title="over the intervals read">Requirement (mean · max)</th><th title="over the intervals read">Cleared (mean · max)</th><th title="intervals whose published cleared MW is below that interval's published requirement">Short of requirement</th><th title="price only: a summed price can reach a step with no requirement short">Price ≥ step 1</th><th>Cap</th></tr></thead>
                <tbody>{s.products.map((p) => (
                  <tr><td>{p.product}</td><td>{money(p.mcp.mean, d.currency)}</td><td>{money(p.mcp.max, d.currency)}</td><td>{meanMax(p.requirement_mw)}</td><td>{meanMax(p.cleared_mw)}</td>
                    <td>{p.shortage_intervals == null ? '—' : `${p.shortage_intervals}/${p.intervals}`}</td><td>{p.price_at_or_above_step1_intervals}/{p.intervals}</td><td>{money(p.cap, d.currency)}</td></tr>
                ))}</tbody>
              </table>
            </>
          ))}
          <p class="hint">
            Cascade check: {d.cascade.violations === 0 ? 'no violations' : `${d.cascade.violations} interval(s) break SR ≥ PR ≥ secondary`}.
            {d.implied_mssc ? ` Implied most severe contingency (inferred, not published): ${mw(d.implied_mssc.mean)}.` : ''}
          </p>
          <Notes notes={d.notes} />
        </>
      )}</Answered>
    </Card>
  )
}

// ---- Scoreboard: by rung ----------------------------------------------------------------------------------------
const RUNGS = ['E0', 'E1', 'E2'] as const
// `ok` is three-valued (chatlmp-markets interface v3): null is "not checked" (no check had anything to test and no bar
// applies, as for PJM's E2), never a pass and never a fail.
interface BackcastDoc extends Doc { rung: string; ok: boolean | null; reasons: string[]; days: string[]; bars: { metric: string; ok: boolean | null }[]; notes: string[] }

function verdict(ok: boolean | null | undefined): string {
  return ok === true ? 'pass' : ok === false ? 'fail' : 'not checked'
}

function Rung(props: { rung: string }) {
  const a = useOp<BackcastDoc>('markets.backcast', { market: 'pjm', rung: props.rung, stored: true, days: 7 })
  return (
    <tr>
      <td><b>{props.rung}</b></td>
      <td colSpan={3}><Answered a={a} what={`Rung ${props.rung}`}>{(d) => (
        <>{verdict(d.ok)} on {d.days.length} day(s); {d.bars.length ? `${d.bars.filter((b) => b.ok === true).length}/${d.bars.length} bars met` : 'no hard bars yet (report-only targets)'}
          {d.reasons?.length > 0 && <ul class="mk-notes" aria-label={`Why rung ${props.rung} is not a pass`}>{d.reasons.map((x) => <li class="bad">{x}</li>)}</ul>}</>
      )}</Answered></td>
    </tr>
  )
}

function Scoreboard() {
  if (here().market !== 'pjm') return null
  return (
    <Card title="PJM back-cast ladder" aside="stored rows; the view never starts a re-clear">
      <table class="ptbl mk-tbl"><thead><tr><th>Rung</th><th colSpan={3}>Result</th></tr></thead><tbody>{RUNGS.map((r) => <Rung rung={r} />)}</tbody></table>
    </Card>
  )
}

registerPanelSection({ id: 'pjm:prices:components', tool: 'markets', order: 10, Component: Components })
registerPanelSection({ id: 'pjm:constraints:penalties', tool: 'markets', order: 10, Component: Penalties })
registerPanelSection({ id: 'pjm:constraints:contingencies', tool: 'markets', order: 20, Component: Contingencies })
registerPanelSection({ id: 'pjm:reserves:requirement-sets', tool: 'markets', order: 10, Component: Reserves })
registerPanelSection({ id: 'pjm:scoreboard:rungs', tool: 'markets', order: 10, Component: Scoreboard })
