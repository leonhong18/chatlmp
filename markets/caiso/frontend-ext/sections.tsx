// CAISO's sections of the Markets view (index.ts): each is one panel section (`caiso:<panel>:<name>`), reads the same ops
// agents run through /api/{markets,caiso}/op, and shows a refusal with its reason. No view, no key. Every result a
// section reads shows its own invented-data mark (`synthetic`) above its content and its findings (flags, reasons,
// issues, notes, the market's notes) under it: an extension cannot import the view's `Marks`, so `Mark` and `Findings`
// below do it here (tests/test_ui_marks.py holds this with the shared marks check).
import { useEffect, useState } from 'preact/hooks'
import * as F from '@chatlmp/format'
import { registerPanelSection } from '@chatlmp/ext/providers'
import { Card } from '@chatlmp/pages/chart'
import { ErrorState, Loading } from '@chatlmp/ui/widgets'
import { call, currentDay, OpError } from './api'

interface Answer<T> { data: T | null; error: OpError | null }

/** The credit CAISO's terms require wherever its content is shown: visible on every card that shows OASIS figures. */
const CREDIT = 'Source: California ISO (OASIS)'

function Credit() {
  return <p class="hint mk-credit">{CREDIT}. Credit the California ISO wherever you show these figures.</p>
}

/** Runs the op whenever its inputs change; `null` inputs wait (an on-demand or dependent call). */
function useOp<T>(route: 'markets' | 'caiso', name: string, inputs: Record<string, unknown> | null): Answer<T> {
  const key = inputs === null ? '' : JSON.stringify(inputs)
  const [state, setState] = useState<Answer<T>>({ data: null, error: null })
  useEffect(() => {
    if (inputs === null) { setState({ data: null, error: null }); return }
    let live = true
    setState({ data: null, error: null })
    call<T>(route, name, inputs)
      .then((data) => { if (live) setState({ data, error: null }) })
      .catch((e) => { if (live) setState({ data: null, error: e instanceof OpError ? e : new OpError('internal', String(e?.message || e), null) }) })
    return () => { live = false }
  }, [route, name, key])
  return state
}

function Refusal(props: { error: OpError; what: string }) {
  const e = props.error
  if (e.missing || e.code === 'not_found') {
    return (
      <div class="mk-missing" role="status">
        <b>{props.what}: not available for this day</b>
        <span>{e.message}</span>
        {e.fix && <small>{e.fix}</small>}
      </div>
    )
  }
  return <ErrorState title={`${props.what} unavailable`} message={e.message} hint={e.fix} />
}

/** What an op's document carries beside its content (the shared `MarketOp` lead): the invented-data mark, why it did not
 * pass, what reading found, what it says, the market's own notes, and (caiso.ghg) values that break a dated rule. */
interface Marked { synthetic?: string | null; reasons?: string[]; issues?: string[]; notes?: string[]; market_notes?: string[]; flags?: string[] }

/** Above a result's content: its `synthetic` text when what it read is marked invented. Never present those numbers as real. */
function Mark(props: { d: Marked | null | undefined; of?: string }) {
  const s = props.d?.synthetic
  if (!s) return null
  return <div class="mk-synthetic" role="alert"><b>Invented data{props.of ? ` (${props.of})` : ''}</b><span>{s}</span></div>
}

/** Under a result's content: values that break a rule, why it did not pass, what reading found and what it says; the
 * market's notes folded. A file with missing intervals or a broken rule is never shown as a clean table. */
function Findings(props: { d: Marked | null | undefined; of?: string }) {
  const d = props.d
  if (!d) return null
  const of = props.of ? ` (${props.of})` : ''
  const shown = ([['Flags', d.flags], ['Why it did not pass', d.reasons], ['Issues', d.issues], ['Notes', d.notes]] as const)
    .filter(([, v]) => v && v.length)
  const market = d.market_notes ?? []
  if (!shown.length && !market.length) return null
  return (
    <div class="mk-findings">
      {shown.map(([title, v]) => <div><b>{title}{of}</b><ul>{v!.map((x) => <li>{x}</li>)}</ul></div>)}
      {market.length > 0 && <details><summary>What to know about CAISO{of}</summary><ul>{market.map((x) => <li>{x}</li>)}</ul></details>}
    </div>
  )
}

function Answered<T extends Marked>(props: { a: Answer<T>; what: string; loading: string; children: (d: T) => any }) {
  if (props.a.error) return <Refusal error={props.a.error} what={props.what} />
  if (!props.a.data) return <Loading>{props.loading}</Loading>
  return <><Mark d={props.a.data} />{props.children(props.a.data)}<Findings d={props.a.data} /></>
}

// ---- the ops' documents (fields these sections read) -------------------------------------------------------------
interface Location { location: string; area: string; lmp: number | null; energy: number | null; congestion: number | null; loss: number | null; ghg: number | null }
interface DecomposeDoc extends Marked { currency: string; day: string; interval: string; locations: Location[]; energy_series: { area: string; energy: (number | null)[] }[]; ok: boolean | null; provenance?: { terms: string[] } }
interface FootprintDoc extends Marked { areas: { baa: string; role: string; processes: string[] }[]; total: number }
interface GhgDoc extends Marked { currency: string; days: string[]; areas: { area: string; n: number; nonzero: number; min: number | null; mean: number | null; max: number | null }[]; regulation_areas: Record<string, string[]>; allowance: { day: string; item: string; value: number | null }[] }
interface IrDoc extends Marked { currency: string; days: string[]; days_without_data: { day: string; reason: string }[]; products: { area: string; product: string; nodes: number; n: number; mean: number | null; min: number | null; max: number | null }[]; requirements: { region: string; product: string; item: string; mean: number | null }[]; parameters: { deployment_factor: number; procurement_cap: number; ir_in_as_cascade: boolean; as_cascade: string[] } }
interface ConstraintsDoc extends Marked { currency: string; binding_rows: number; penalty_priced_rows: number; constraints: { constraint: string; intervals: number; mass: number | null; max_mu: number | null; penalty_priced: number; penalty_class: string | null }[] }
interface BackcastDoc extends Marked { rung: string; days: string[]; days_without_data: { day: string; reason: string }[]; ok: boolean | null; bars: { metric: string; stat: string; value: number | null; le: number; ok: boolean | null }[] }
interface ListDoc extends Marked { markets: { ladder: { id: string; metric: string; bar: string }[] }[] }
interface FilesDoc extends Marked {
  folder: string; env: string; exists: boolean; unrecognised: number
  products: { product: string; title: string; report: string; files: number; days: number; first: string | null; last: string | null }[]
  terms: { url: string; quote: string; read_on: string; credit: string; download_page: string }
}

const LOCATIONS = 5000
const SYMBOLS: Record<string, string> = { USD: '$', CAD: 'C$' }
/** A money figure in the currency its result names, written as the core writes dollars: nothing is ever converted. */
const money = (v: number | null | undefined, currency: string) => F.usd(v, 2).replace('$', () => SYMBOLS[currency] ?? `${currency} `)
const COMPONENTS: readonly (keyof Pick<Location, 'energy' | 'congestion' | 'loss' | 'ghg'>)[] = ['energy', 'congestion', 'loss', 'ghg']
const COMPONENT_NAME: Record<string, string> = { energy: 'MCE (energy)', congestion: 'MCC (congestion)', loss: 'MCL (loss)', ghg: 'MGHG (GHG)' }

function mean(rows: Location[], k: keyof Location) {
  const v = rows.map((r) => r[k]).filter((x): x is number => typeof x === 'number')
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null
}

function ComponentMap() {
  const day = currentDay()
  const a = useOp<DecomposeDoc>('markets', 'markets.decompose', { market: 'caiso', day, limit: LOCATIONS })
  // the day the prices were read for (the view's URL has none until a day is picked)
  const f = useOp<FootprintDoc>('caiso', 'caiso.footprint', a.data ? { on: a.data.day, limit: 1000 } : null)
  const areas = [...new Set((a.data?.locations ?? []).map((l) => l.area))].sort()
  const role = (id: string) => f.data?.areas.find((x) => x.baa === id)?.role ?? '—'
  return (
    <Card title="CAISO component map" aside="energy, congestion, loss and GHG by BAA">
      <p class="hint">A CAISO LMP has four components, all with sign +1: LMP = MCE + MCC + MCL + MGHG. MCE is per balancing authority area,
        so quote an energy price only with its BAA. WEIM-only nodes show $0 in day-ahead files. The geographic layer needs the node registry; this is the by-BAA view.</p>
      <Answered a={a} what="The component map" loading="Reading the components…">
        {(d) => (<>
          <Mark d={f.data} of="the BAA roles, caiso.footprint" />
          <p class="hint">At the interval ending {d.interval} (the widest congestion spread of {d.day}): means over {F.count(d.locations.length)}
            {d.locations.length >= LOCATIONS ? ' locations, the largest by |congestion| only' : ' locations'}.</p>
          <table class="ptbl mk-tbl">
            <thead><tr><th>BAA</th><th>Role</th><th>Locations</th>{COMPONENTS.map((c) => <th>{COMPONENT_NAME[c]}</th>)}<th>LMP</th></tr></thead>
            <tbody>{areas.map((id) => {
              const rows = d.locations.filter((l) => l.area === id)
              return (
                <tr>
                  <td>{id}</td><td>{role(id)}</td><td>{F.count(rows.length)}</td>
                  {COMPONENTS.map((c) => <td>{money(mean(rows, c), d.currency)}</td>)}
                  <td><b>{money(mean(rows, 'lmp'), d.currency)}</b></td>
                </tr>
              )
            })}</tbody>
          </table>
        </>)}
      </Answered>
      <Credit />
    </Card>
  )
}

function PenaltyConstraints() {
  const day = currentDay()
  const a = useOp<ConstraintsDoc>('markets', 'markets.constraints', { market: 'caiso', day, limit: 1000 })
  return (
    <Card title="CAISO constraints with penalty-priced flags" aside="constraint | cause">
      <p class="hint">A row flagged penalty-priced was set by a penalty band, so it is not a redispatch cost. Prices come from the
        pricing run's parameters (scaled to the $1,000 soft cap, or $2,000 under the hard-cap regime), not the scheduling-run penalties.</p>
      <Answered a={a} what="Constraints" loading="Reading the constraints…">
        {(d) => {
          const flagged = d.constraints.filter((c) => c.penalty_priced > 0)
          return (
            <>
              <p class="hint">{F.count(d.penalty_priced_rows)} of {F.count(d.binding_rows)} binding rows are penalty-priced.</p>
              {flagged.length === 0 ? <p class="hint">No constraint was penalty-priced on this day.</p> : (
                <table class="ptbl mk-tbl">
                  <thead><tr><th>Constraint</th><th>Cause</th><th>Intervals</th><th>Max μ</th><th>Penalty class</th></tr></thead>
                  <tbody>{flagged.map((c) => {
                    const [id, cause] = c.constraint.split('|')
                    return <tr><td>{id}</td><td>{cause ?? '—'}</td><td>{F.count(c.penalty_priced)}</td><td>{money(c.max_mu, d.currency)}</td><td>{c.penalty_class ?? 'published'}</td></tr>
                  })}</tbody>
                </table>
              )}
            </>
          )
        }}
      </Answered>
      <Credit />
    </Card>
  )
}

function ReservesIr() {
  const day = currentDay()
  const [read, setRead] = useState(false)  // an all-node day is about a million rows: read when asked, never on open
  const a = useOp<IrDoc>('caiso', 'caiso.ir', read ? { start: day, days: 1, limit: 500 } : null)
  const g = useOp<GhgDoc>('caiso', 'caiso.ghg', read ? { start: day, days: 1, limit: 25 } : null)
  return (
    <Card title="CAISO reserves by requirement set" aside="imbalance reserve and reliability capacity, per EDAM BAA">
      <p class="hint">IR (IRU, IRD) and RC (RCU, RCD) exist only from 2026-05-01. IR is outside the AS cascade (regulation → spinning →
        non-spinning). The GHG figures below are per BAA; masked offers are never attributed to a unit or location.</p>
      {!read && <button class="btn small" onClick={() => setRead(true)}>Read this day's IR, RC and GHG</button>}
      {read && <Answered a={a} what="Imbalance reserves" loading="Reading the capacity prices…">
        {(d) => (
          <>
            <p class="hint">Day read: {d.days.join(', ') || 'none'}.{d.days_without_data.map((x) => ` ${x.day}: ${x.reason}.`).join('')}</p>
            <p class="hint">Deployment factor {d.parameters.deployment_factor}, procurement cap {money(d.parameters.procurement_cap, d.currency)}, IR in the AS cascade: {d.parameters.ir_in_as_cascade ? 'yes' : 'no'}.</p>
            <table class="ptbl mk-tbl">
              <thead><tr><th>BAA</th><th>Product</th><th>Nodes</th><th>Node-hours</th><th>Mean price</th><th>Min</th><th>Max</th></tr></thead>
              <tbody>{d.products.map((r) => <tr><td>{r.area}</td><td>{r.product}</td><td>{F.count(r.nodes)}</td><td>{F.count(r.n)}</td><td>{money(r.mean, d.currency)}</td><td>{money(r.min, d.currency)}</td><td>{money(r.max, d.currency)}</td></tr>)}</tbody>
            </table>
          </>
        )}
      </Answered>}
      {read && <Answered a={g} what="GHG" loading="Reading the GHG component…">
        {(d) => (
          <table class="ptbl mk-tbl">
            <thead><tr><th>BAA</th><th>Intervals</th><th>Nonzero</th><th>Min GHG</th><th>Mean</th><th>Max</th></tr></thead>
            <tbody>{d.areas.map((r) => <tr><td>{r.area}</td><td>{F.count(r.n)}</td><td>{F.count(r.nonzero)}</td><td>{money(r.min, d.currency)}</td><td>{money(r.mean, d.currency)}</td><td>{money(r.max, d.currency)}</td></tr>)}</tbody>
          </table>
        )}
      </Answered>}
      <Credit />
    </Card>
  )
}

function ScoreboardRungs() {
  const list = useOp<ListDoc>('markets', 'markets.list', { market: 'caiso' })
  const [score, setScore] = useState(false)  // E0 and E1 score published prices afresh: only when asked
  const e0 = useOp<BackcastDoc>('markets', 'markets.backcast', score ? { market: 'caiso', rung: 'E0', days: 7 } : null)
  const e1 = useOp<BackcastDoc>('markets', 'markets.backcast', score ? { market: 'caiso', rung: 'E1', days: 7 } : null)
  const e2 = useOp<BackcastDoc>('markets', 'markets.backcast', { market: 'caiso', rung: 'E2', days: 7, stored: true })
  const rungs: [string, Answer<BackcastDoc>][] = [['E0', e0], ['E1', e1], ['E2', e2]]
  // `ok` is three-valued (markets.backcast): true passes, false fails, null was not checked (report-only scores)
  const verdict = (d: BackcastDoc) => (!d.days.length ? 'no data' : d.ok === true ? 'pass' : d.ok === false ? 'fail' : 'not checked (report-only)')
  const rung = (id: string, a: Answer<BackcastDoc>) => (
    <tr>
      <td>{id}</td>
      <td>{list.data?.markets[0]?.ladder.find((x) => x.id === id)?.bar ?? '—'}</td>
      {a.error ? <td colSpan={3}>{a.error.message}</td>
        : a.data ? <><td>{verdict(a.data)}</td><td>{F.count(a.data.days.length)}</td><td>{F.count(a.data.days_without_data.length)}</td></>
          : <td colSpan={3}>{id === 'E2' || score ? '…' : 'not scored yet'}</td>}
    </tr>
  )
  const scored = rungs.filter(([, a]) => a.data)
  return (
    <Card title="CAISO scoreboard by rung" aside="E0, E1 and E2 over the last 7 days">
      <p class="hint">Only E0's identity bar gates: the others are report-only until measured on real days. E2 here reads stored rows and never starts a re-clear.
        Provenance names what was read; the network is reconstructed from OpenStreetMap and the real model is CEII and must never be requested.</p>
      <Mark d={list.data} of="the ladder, markets.list" />
      {scored.map(([id, a]) => <Mark d={a.data} of={id} />)}
      <table class="ptbl mk-tbl">
        <thead><tr><th>Rung</th><th>Bar</th><th>Result</th><th>Days scored</th><th>Days without data</th></tr></thead>
        <tbody>{rungs.map(([id, a]) => rung(id, a))}</tbody>
      </table>
      {scored.map(([id, a], i) => <Findings d={i === 0 ? a.data : { ...a.data, market_notes: [] }} of={id} />)}
      {!score && <button class="btn small" onClick={() => setScore(true)}>Score E0 and E1</button>}
      <Credit />
    </Card>
  )
}

function FilesTerms() {
  const a = useOp<FilesDoc>('caiso', 'caiso.files', {})
  return (
    <Card title="CAISO files and terms" aside="Source: California ISO (OASIS)">
      <p class="hint">Nothing here fetches from OASIS or any CAISO API: download OASIS files yourself and add them with
        <code> chatlmp caiso import --files PATH</code>. Credit the California ISO in any output that shows OASIS content; no benchmarking, monitoring or competitive use of the API.</p>
      <Answered a={a} what="Your OASIS files" loading="Reading your files folder…">
        {(d) => (
          <>
            <p class="hint">Folder <code>{d.folder}</code> (${d.env}){d.exists ? '' : ': not created yet'}; {F.count(d.products.filter((p) => p.files > 0).length)} of {F.count(d.products.length)} products have files{d.unrecognised ? `, ${F.count(d.unrecognised)} files not recognised` : ''}.</p>
            <table class="ptbl mk-tbl">
              <thead><tr><th>Product</th><th>Report</th><th>Files</th><th>Days</th><th>First</th><th>Last</th></tr></thead>
              <tbody>{d.products.filter((p) => p.files > 0).map((p) => <tr title={p.title}><td>{p.product}</td><td>{p.report}</td><td>{F.count(p.files)}</td><td>{F.count(p.days)}</td><td>{p.first ?? '—'}</td><td>{p.last ?? '—'}</td></tr>)}</tbody>
            </table>
            <p class="hint">CAISO's terms (read {d.terms.read_on}): “{d.terms.quote}” <a href={d.terms.url} target="_blank" rel="noreferrer">terms of use</a>; download by hand from <a href={d.terms.download_page} target="_blank" rel="noreferrer">OASIS</a>.</p>
            <p class="hint"><b>{d.terms.credit}</b></p>
          </>
        )}
      </Answered>
    </Card>
  )
}

registerPanelSection({ id: 'caiso:prices:components', tool: 'markets', order: 10, Component: ComponentMap })
registerPanelSection({ id: 'caiso:constraints:penalty', tool: 'markets', order: 10, Component: PenaltyConstraints })
registerPanelSection({ id: 'caiso:reserves:ir', tool: 'markets', order: 10, Component: ReservesIr })
registerPanelSection({ id: 'caiso:scoreboard:rungs', tool: 'markets', order: 10, Component: ScoreboardRungs })
registerPanelSection({ id: 'caiso:prices:files', tool: 'markets', order: 20, Component: FilesTerms })
