// NYISO's sections of the Markets view: what the generic panels cannot say about this market. Each is a
// `registerPanelSection` of the `markets` view with id `nyiso:<panel>:<name>`, so it appears only under NYISO and only
// in that panel; the data comes from the same `markets.*` ops as the generic panels.
//
// Every section shows, above its content, what each result it read says must be read first: its invented-data mark
// (`synthetic`), the adapters' `issues` and NYISO's `market_notes` (`Marks`), as the view's generic panels do. The view
// gives one extension no alias to import another's modules, so `Marks` is this package's copy of chatlmp-markets'
// (`frontend-ext/panels/common.tsx`), on the same class names, so the view's stylesheet draws it. `tests/test_ui_marks.py`
// renders every section on results marked invented and fails on one that drops a mark.
import type { ComponentChildren } from 'preact'
import { Loading } from '@chatlmp/ui/widgets'
import { Card } from '@chatlmp/pages/chart'
import { money, moneyUnit, shown, useOp, type Answer, type Marked, type OpError } from './api'

const FLAG_LABEL = 'set by a transmission shortage step (penalty priced), not by redispatch cost'

/** A refusal: a package with no such member says so; a member that found nothing shows the market's own reason. */
function Refused(props: { error: OpError; what: string }) {
  const { cause, reason } = props.error.details
  const head = !props.error.missing ? `${props.what}: unavailable`
    : cause === 'no_member' ? `${props.what}: not in this market's package yet`
      : cause === 'no_data' ? (reason ?? `${props.what}: no data on file for this market`)
        : `${props.what}: unavailable`
  return (
    <div class="ny-missing" role="status">
      <b>{head}</b>
      {!(cause === 'no_data' && reason) && <span>{props.error.message}</span>}
      {props.error.fix && <small>{props.error.fix}</small>}
    </div>
  )
}

/** What a result says must be read before its numbers: its `synthetic` warning (also when only its provenance carries
 * the mark, or says it cannot tell), the adapters' `issues`, and what NYISO's package says (`market_notes`). */
function marksOf(docs: (Marked | null | undefined)[]): { synthetic: string[]; issues: string[]; notes: string[] } {
  const synthetic: string[] = []
  const issues: string[] = []
  const notes: string[] = []
  for (const d of docs) {
    if (!d) continue
    const prov = d.provenance
    const why = prov?.synthetic_reason ? ` (${prov.synthetic_reason})` : ''
    const s = d.synthetic
      ?? (prov?.synthetic === true ? `SYNTHETIC: what this result read is invented test data${why}. Never present these numbers as real.`
        : prov?.synthetic === null ? `UNKNOWN whether this data is real${why}: do not present these numbers as real without checking.`
          : null)
    if (s) synthetic.push(s)
    issues.push(...(d.issues ?? []))
    notes.push(...(d.market_notes ?? []))
  }
  const once = (xs: string[]) => [...new Set(xs)]
  return { synthetic: once(synthetic), issues: once(issues), notes: once(notes) }
}

/** The marks of the results a section read, above its own content (nothing when there is none). */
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
      {notes.length > 0 && <ul class="mk-notes mk-market-notes" aria-label="What NYISO's package says">{notes.map((x) => <li>{x}</li>)}</ul>}
    </div>
  )
}

/** Loading, refused, or the content, led by the marks of its result and of any other result the section read (`also`). */
function Body<T extends Marked>(props: { a: Answer<T>; what: string; also?: (Marked | null)[]; children: (d: T) => ComponentChildren }) {
  const also = props.also ?? []
  if (props.a.error) return <><Marks docs={also} /><Refused error={props.a.error} what={props.what} /></>
  if (!props.a.data) return <Loading>{`Reading ${props.what.toLowerCase()}…`}</Loading>
  return <><Marks docs={[props.a.data, ...also]} />{props.children(props.a.data)}</>
}

function Note(props: { children: ComponentChildren }) {
  return <p class="hint ny-note">{props.children}</p>
}

interface DecomposeDoc extends Marked {
  currency: string
  components: string[]
  interval: string
  locations: { location: string; lmp: number | null; energy: number | null; loss: number | null; congestion: number | null }[]
}

/** The component map: each priced location at the interval with the widest congestion spread, by component, in
 * canonical signs. The zones and real time are not on `markets.decompose` (it reads one source); `nyiso.proxy` and
 * `python -m chatlmp_nyiso.backcast.run` carry them. */
export function ComponentMap() {
  const { market, day } = shown()
  const a = useOp<DecomposeDoc>('markets.decompose', market === 'nyiso' ? { market: 'nyiso', day, limit: 40 } : null)
  return (
    <Card title="NYISO component map" aside="energy + loss + congestion, against Marcy">
      <Note>LBMP = reference-bus energy (Marcy 345 kV) + marginal loss + congestion, with the congestion shown as γC. NYISO
        posts the negative of it, and of the constraint shadow prices: the posted column is −γC and the posted cost −μ.</Note>
      <Body a={a} what="Component map">
        {(d) => (
          <table class="ptbl mk-tbl">
            <thead><tr><th>Location</th><th>LBMP</th><th>Energy</th><th>Loss</th><th>Congestion (γC)</th></tr></thead>
            <tbody>{d.locations.map((r) => (
              <tr><td>{r.location}</td><td><b>{money(r.lmp, d.currency)}</b></td><td>{money(r.energy, d.currency)}</td><td>{money(r.loss, d.currency)}</td>
                <td class={r.congestion && r.congestion !== 0 ? 'ny-cong' : ''}>{money(r.congestion, d.currency)}</td></tr>
            ))}</tbody>
          </table>
        )}
      </Body>
      {a.data && <small class="hint">At the interval ending {a.data.interval} (UTC). Generator-bus source; proxy buses are in it.</small>}
    </Card>
  )
}

interface ConstraintsDoc extends Marked {
  currency: string
  shadow_sign: number
  penalty_priced_rows: number
  penalty_prices: { class: string; basis: string; prices: (number | null)[] }[]
  constraints: { constraint: string; intervals: number; max_mu: number | null; mass: number | null; penalty_priced: number; penalty_class: string | null }[]
}

/** The constraints with penalty-priced flags: which shortage class set them, and the graduated steps. */
export function PenaltyConstraints() {
  const { market, day } = shown()
  const a = useOp<ConstraintsDoc>('markets.constraints', market === 'nyiso' ? { market: 'nyiso', day, limit: 200 } : null)
  return (
    <Card title="NYISO penalty-priced constraints" aside="the graduated transmission shortage curve">
      <Note>Posted "Constraint Cost" is the negative of the shadow price (shadow_sign −1); μ below is ≥ 0. A flagged row was
        {' '}{FLAG_LABEL}, so it is never a redispatch cost. Steps apply collectively per facility.</Note>
      <Body a={a} what="Penalty-priced constraints">
        {(d) => {
          const flagged = d.constraints.filter((c) => c.penalty_priced > 0)
          return (
            <>
              <p class="hint">{flagged.length ? `${d.penalty_priced_rows} penalty-priced binding rows on ${flagged.length} constraints.` : 'No penalty-priced binding row on this day.'}</p>
              {flagged.length > 0 && (
                <table class="ptbl mk-tbl">
                  <thead><tr><th>Constraint</th><th>Penalty-priced intervals</th><th>of intervals</th><th>Max μ</th><th>Class</th></tr></thead>
                  <tbody>{flagged.map((c) => (
                    <tr><td>{c.constraint}</td><td><b>{c.penalty_priced}</b></td><td>{c.intervals}</td><td>{money(c.max_mu, d.currency)}</td><td>{c.penalty_class ?? '—'}</td></tr>
                  ))}</tbody>
                </table>
              )}
              <table class="ptbl mk-tbl">
                <thead><tr><th>Penalty class</th><th>Basis</th><th>Step prices ({moneyUnit(d.currency)}/MWh)</th></tr></thead>
                <tbody>{d.penalty_prices.map((p) => (
                  <tr><td>{p.class}</td><td>{p.basis}</td><td>{p.prices.map((x) => x ?? '—').join(' · ')}</td></tr>
                ))}</tbody>
              </table>
            </>
          )
        }}
      </Body>
    </Card>
  )
}

interface ParamsDoc extends Marked {
  requirements: { id: string; locations: string; products: string[]; sense: string; quantity: unknown; unit: string | null; source: string }[]
}

const NESTING: [string, string][] = [
  ['NYCA', 'all of New York'], ['EAST', 'zones F to K, inside NYCA'], ['SENY', 'zones G to K, inside EAST'],
  ['NYC', 'zone J, inside SENY'], ['LI', 'zone K, inside SENY'],
]
const region = (r: { locations: string; id: string }) => NESTING.find(([n]) => r.locations.toUpperCase().includes(n) || r.id.toUpperCase().includes(n))?.[0] ?? r.locations

/** The reserves by requirement set, in NYISO's nesting: higher-quality reserves count toward lower requirements. */
export function NestedReserves() {
  const { market, day } = shown()
  const a = useOp<ParamsDoc>('markets.params', market === 'nyiso' ? { market: 'nyiso', at: day, prefix: 'reserves.', limit: 500 } : null)
  return (
    <Card title="NYISO nested reserve regions" aside="NYCA ⊃ EAST ⊃ SENY ⊃ NYC, LI">
      <Note>A region's requirement is met from inside it. Reserves cascade, so prices are monotone: spinning ≥ 10-minute ≥
        30-minute. The uncertainty-reserve curves start 9/16/2026 (version every back-cast by date).</Note>
      <Body a={a} what="Nested reserves">
        {(d) => (
          <table class="ptbl mk-tbl">
            <thead><tr><th>Region</th><th>Requirement</th><th>Products</th><th>Quantity</th><th>Source</th></tr></thead>
            <tbody>{[...d.requirements].sort((x, y) => NESTING.findIndex(([n]) => n === region(x)) - NESTING.findIndex(([n]) => n === region(y))).map((r) => (
              <tr><td>{region(r)}</td><td>{r.id}</td><td>{r.products.join(', ')}</td>
                <td>{r.quantity == null ? '—' : `${String(r.quantity)} ${r.unit ?? ''}`}</td><td>{r.source}</td></tr>
            ))}</tbody>
          </table>
        )}
      </Body>
    </Card>
  )
}

interface BackcastDoc extends Marked {
  rung: string
  /** three-valued: true passed, false failed, null not checked (no hard bar applied), never a pass */
  ok: boolean | null
  reasons?: string[]
  bars: { metric: string; statistic: string; value: number | null; bar: number | null; pass: boolean | null }[]
  days: string[]
  notes: string[]
}

const RUNGS: [string, string][] = [
  ['E0', 'the decomposition identity on day-ahead generator buses within $0.01 (hard); real time within $0.02 is scored by backcast.run'],
  ['E1', 'the single-constraint read-off (hard) is scored by backcast.run; this op reports the held-out residuals'],
  ['E2', 'the copper-plate re-clear of masked bids, commitment inferred: report only until measured'],
]

/** One rung's stored verdict, in the result's three values: a pass, a fail (its first reason), or not checked. */
function Verdict(props: { a: Answer<BackcastDoc> }) {
  const { error, data } = props.a
  if (error) return <span class="hint">{error.message}</span>
  if (!data) return <>…</>
  if (data.days.length === 0) return <span class="hint">no days scored</span>
  if (data.ok === true) return <span class="ny-ok">pass ({data.days.length} days)</span>
  if (data.ok === false) return <span class="ny-warn" title={(data.reasons ?? []).join('\n')}>fails{data.reasons?.length ? `: ${data.reasons[0]}` : ''}</span>
  return <span class="hint">{data.days.length} days scored; not checked: no hard bar applies on this op</span>
}

const ladderInputs = (market: string | null, rung: string) =>
  market === 'nyiso' ? { market: 'nyiso', rung, stored: true, days: 7, limit: 40 } : null

/** The scoreboard by rung: which bars are hard (enforced) and which report only, never starting a re-clear. */
export function RungLadder() {
  const { market } = shown()
  const answers = RUNGS.map(([r]) => useOp<BackcastDoc>('markets.backcast', ladderInputs(market, r)))  // fixed order
  return (
    <Card title="NYISO ladder" aside="what is hard and what is report-only">
      <Note>Hard bars are this package's tolerances, enforced on your own filed days; report-only targets are reasoned and never gate. Hour classes: uncongested,
        normal, peak, scarcity, flagged (the uncertainty-reserve go-live window).</Note>
      <Marks docs={answers.map((a) => a.data)} />
      <table class="ptbl mk-tbl">
        <thead><tr><th>Rung</th><th>What it proves</th><th>Stored scores</th></tr></thead>
        <tbody>{RUNGS.map(([r, w], i) => (
          <tr><td><b>{r}</b></td><td>{w}</td><td><Verdict a={answers[i]} /></td></tr>
        ))}</tbody>
      </table>
    </Card>
  )
}
