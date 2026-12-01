// MISO's sections of the Markets view's panels. Each reads an op through api.ts, so it shows what an agent gets from
// the CLI and MCP, refusals included. No new view or key.
import type { ComponentChildren } from 'preact'
import { useEffect, useState } from 'preact/hooks'
import * as F from '@chatlmp/format'
import { Card } from '@chatlmp/pages/chart'
import { ErrorState, Loading } from '@chatlmp/ui/widgets'
import { registerPanelSection } from '@chatlmp/ext/providers'
import { activeDay, op, OpError, type BackcastDoc, type Doc, type ElmpDoc, type ListDoc, type ParamsDoc, type RdtDoc } from './api'

const TOOL = 'markets'

function useOp<T>(route: 'markets' | 'miso', name: string, inputs: Record<string, unknown>): { data: T | null; error: OpError | null } {
  const key = JSON.stringify([route, name, inputs])
  const [state, setState] = useState<{ key: string; data: T | null; error: OpError | null }>({ key: '', data: null, error: null })
  useEffect(() => {
    let live = true
    op<T>(route, name, inputs)
      .then((data) => { if (live) setState({ key, data, error: null }) })
      .catch((e) => { if (live) setState({ key, data: null, error: e instanceof OpError ? e : new OpError('internal', String(e), null) }) })
    return () => { live = false }
  }, [key])
  return { data: state.key === key ? state.data : null, error: state.key === key ? state.error : null }
}

function Refused(props: { error: OpError; what: string }) {
  const e = props.error
  if (e.missing) return <div class="mk-missing" role="status"><b>{props.what}: not filed yet</b><span>{e.message}</span>{e.fix && <small>{e.fix}</small>}</div>
  return <ErrorState title={`${props.what} unavailable`} message={e.message} hint={e.fix} />
}

/** What a result says must be read before its numbers: its `synthetic` warning (also when only the provenance carries
 * the mark, or says it cannot tell), the adapter's `issues` and the market's notes. The Markets view's own `Marks` does
 * this for its panels; an extension cannot import it, so a section that runs an op shows its result's marks here. */
function marksOf(doc: Doc | null | undefined): { synthetic: string | null; issues: string[]; notes: string[] } {
  const prov = doc?.provenance
  const synthetic = doc?.synthetic
    ?? (prov?.synthetic === true ? `SYNTHETIC: what this result read is invented test data${prov.synthetic_reason ? ` (${prov.synthetic_reason})` : ''}. Never present these numbers as real.`
      : prov?.synthetic === null ? `UNKNOWN whether this data is real${prov.synthetic_reason ? ` (${prov.synthetic_reason})` : ''}: do not present these numbers as real without checking.`
        : null)
  return { synthetic, issues: doc?.issues ?? [], notes: doc?.market_notes ?? [] }
}

/** The marks of the results a section read, above its own content (each warning, issue and note once). */
function Marks(props: { docs: (Doc | null | undefined)[] }) {
  const all = props.docs.map(marksOf)
  const synthetic = [...new Set(all.map((m) => m.synthetic).filter((s): s is string => !!s))]
  const issues = [...new Set(all.flatMap((m) => m.issues))]
  const notes = [...new Set(all.flatMap((m) => m.notes))]
  if (!synthetic.length && !issues.length && !notes.length) return null
  return (
    <div class="mk-marks">
      {synthetic.map((s) => <div class="mk-synthetic" role="alert"><b>Invented data</b><span>{s}</span></div>)}
      {issues.length > 0 && (
        <details class="mk-issues"><summary>{issues.length === 1 ? '1 issue' : `${issues.length} issues`} in the files read</summary>
          <ul class="mk-notes">{issues.map((x) => <li class="bad">{x}</li>)}</ul></details>
      )}
      {notes.length > 0 && <ul class="mk-notes mk-market-notes" aria-label="What MISO's package says">{notes.map((x) => <li>{x}</li>)}</ul>}
    </div>
  )
}

/** Loading, refused, or the content, led by the result's marks. */
function Answered<T extends Doc>(props: { a: { data: T | null; error: OpError | null }; what: string; children: (d: T) => ComponentChildren }) {
  if (props.a.error) return <Refused error={props.a.error} what={props.what} />
  const d = props.a.data
  if (!d) return <Loading>Reading {props.what.toLowerCase()}…</Loading>
  return <><Marks docs={[d]} />{props.children(d)}</>
}

/** The inputs a result names as inferred, not published (`provenance.inferred`): shown beside the numbers they move. */
function Inferred(props: { doc: Doc }) {
  const xs = props.doc.provenance?.inferred ?? []
  if (!xs.length) return null
  return <div class="mk-inferred"><b>Inferred, not published:</b><ul class="mk-notes">{xs.map((x) => <li>{x}</li>)}</ul></div>
}

const Notes = (props: { notes: string[] | undefined }) =>
  props.notes?.length ? <ul class="mk-notes">{props.notes.map((n) => <li>{n}</li>)}</ul> : null

const Note = (props: { children: ComponentChildren }) => <p class="hint">{props.children}</p>
const Flag = (props: { on: boolean; children: ComponentChildren }) => (props.on ? <span class="mk-flag warn">{props.children}</span> : <span class="mk-muted">—</span>)

// Money in the currency its result names, written as the core writes dollars (the Markets view's own `money`, whose
// module an extension cannot import). Nothing is ever converted.
const SYMBOLS: Record<string, string> = { USD: '$', CAD: 'C$' }
const money = (v: number | null | undefined, currency: string) => F.usd(v).replace('$', () => SYMBOLS[currency] ?? `${currency} `)

function MisoComponents() {
  const a = useOp<ListDoc>('markets', 'markets.list', { market: 'miso' })
  return (
    <Card title="MISO: the components of the price" aside="LMP = MEC + MLC + MCC">
      <Answered a={a} what="MISO's components">
        {(d) => {
          const m = d.markets[0]
          return (
            <>
              <table class="ptbl mk-tbl">
                <thead><tr><th>Component</th><th>Published column</th><th>Sign</th></tr></thead>
                <tbody>{m.components.map((c) => {
                  const k = Object.keys(c.sources)[0]
                  return <tr><td>{c.id === 'energy' ? 'MEC (energy)' : c.id === 'loss' ? 'MLC (losses)' : c.id === 'congestion' ? 'MCC (congestion)' : c.id}</td><td><code>{c.sources[k] ?? '—'}</code>{c.sources[k] === 'MEC' ? ' (derived: LMP − MLC − MCC)' : ''}</td><td>{c.sign[k] > 0 ? '+1' : '−1'}</td></tr>
                })}</tbody>
              </table>
              <Note>Hours are hour-ending EST all year, with no daylight saving. MEC is the price at a load-weighted reference: it is not a system lambda and not a hub. MCC contains every constraint dual, the reserve-deployment duals and the RDT dual. MLC = −MLSF × MEC.</Note>
            </>
          )
        }}
      </Answered>
    </Card>
  )
}

// An hour is listed when ELMP moved anything in it: its MEC, or the price at any CPNode (an ex-post congestion change
// with no energy change moves only the nodes). Prices are published to the cent, so half a cent is "moved".
const MOVED = 0.005
const moved = (x: { flagged: boolean; delta_mec: number; max_abs_delta_lmp: number }) =>
  x.flagged || Math.abs(x.delta_mec) >= MOVED || Math.abs(x.max_abs_delta_lmp) >= MOVED

function MisoElmpEffect() {
  const a = useOp<ElmpDoc>('miso', 'miso.elmp-effect', { day: activeDay(), limit: 10 })
  return (
    <Card title="MISO: ex-post minus ex-ante (the ELMP effect)" aside="ex-post settles">
      <Answered a={a} what="The ELMP effect">
        {(d) => {
          const rows = d.intervals.filter(moved)
          return (
            <>
              <p class="hint">{d.summary.intervals} intervals on {d.days.join(', ')}: {d.summary.flagged_intervals} flagged (|ΔMEC| &gt; {money(d.flag_usd, d.currency)}), largest |ΔMEC| {money(d.summary.max_abs_delta_mec, d.currency)}. Listed: the {rows.length} where ELMP moved MEC or any node's price{rows.length > 24 ? ' (the first 24)' : ''}.</p>
              <table class="ptbl mk-tbl">
                <thead><tr><th>HE (EST)</th><th>Ex-ante MEC</th><th>Ex-post MEC</th><th>ΔMEC</th><th>Max |ΔLMP|</th><th>Flagged</th></tr></thead>
                <tbody>{rows.slice(0, 24).map((x) => (
                  <tr class={x.flagged ? 'mk-pen' : ''}><td>{x.hour_ending}</td><td>{money(x.ex_ante_mec, d.currency)}</td><td>{money(x.ex_post_mec, d.currency)}</td><td>{money(x.delta_mec, d.currency)}</td><td>{money(x.max_abs_delta_lmp, d.currency)}</td><td><Flag on={x.flagged}>ELMP</Flag></td></tr>
                ))}</tbody>
              </table>
              <Note>Ex-post (ELMP) prices are the ones that settle; ex-ante prices are the dispatch run. Never score an ex-ante back-cast against ex-post prices.</Note>
              <Inferred doc={d} />
              <Notes notes={d.notes} />
            </>
          )
        }}
      </Answered>
    </Card>
  )
}

function MisoRdt() {
  const a = useOp<RdtDoc>('miso', 'miso.rdt', { day: activeDay(), limit: 24 })
  return (
    <Card title="MISO: the Regional Directional Transfer (RDT)" aside="its dual sits inside every node's MCC">
      <Answered a={a} what="RDT shadow prices">
        {(d) => (
          <>
            <p class="hint">Limits {F.mw(d.limits.north_to_south_mw)} MW north-to-south and {F.mw(d.limits.south_to_north_mw)} MW south-to-north. Bound in {d.summary.binding_intervals} intervals on {d.days.join(', ')}; {d.summary.penalty_priced} set by a penalty step (Schedule 28B), max μ {money(d.summary.max_mu, d.currency)}.</p>
            {d.binding.length ? (
              <table class="ptbl mk-tbl">
                <thead><tr><th>HE (EST)</th><th>Direction</th><th>μ</th><th>MEC</th><th>North/Central</th><th>South</th><th>Penalty</th></tr></thead>
                <tbody>{d.binding.map((r) => (
                  <tr class={r.penalty_priced ? 'mk-pen' : ''}><td>{r.hour_ending ?? r.interval_end}</td><td>{r.direction.replaceAll('_', ' ')}</td><td>{money(r.mu, d.currency)}</td><td>{money(r.mec ?? null, d.currency)}</td><td>{money(r.north_central ?? null, d.currency)}</td><td>{money(r.south ?? null, d.currency)}</td><td><Flag on={r.penalty_priced}>Schedule 28B</Flag></td></tr>
                ))}</tbody>
              </table>
            ) : <Note>The RDT did not bind on this day.</Note>}
            <Inferred doc={d} />
            <Notes notes={d.notes} />
          </>
        )}
      </Answered>
    </Card>
  )
}

function MisoReserves() {
  const a = useOp<ParamsDoc>('markets', 'markets.params', { market: 'miso', at: activeDay(), prefix: 'voll.', limit: 20 })
  return (
    <Card title="MISO: reserves are cascaded" aside="Reg ⊂ Reg+Spin ⊂ Operating Reserve">
      <p class="hint">A reserve MCP is the sum of the duals of every requirement it counts toward, so Reg MCP includes the Spin and Operating Reserve scarcity duals. Up/Down Ramp and Short-Term Reserve sit outside the cascade. Shortage parameters changed on 2025-09-30 (VOLL, ORDC, circuit breakers).</p>
      <Answered a={a} what="Shortage parameters">
        {(d) => (
          <table class="ptbl mk-tbl">
            <thead><tr><th>Key</th><th>Value on {d.at}</th><th>In force from</th></tr></thead>
            <tbody>{d.params.map((p) => <tr title={p.note}><td>{p.key}</td><td>{String(p.value)} {p.unit}</td><td>{p.effective_from}</td></tr>)}</tbody>
          </table>
        )}
      </Answered>
    </Card>
  )
}

const RUNGS = ['E0', 'E1', 'E2']

// `ok` is three-valued (BackcastDoc): null is "not checked", never a pass and never a failure.
const verdict = (d: BackcastDoc) =>
  d.days.length === 0 ? 'no days scored' : d.ok === true ? 'pass' : d.ok === false ? 'fail' : 'not checked'

function RungRow(props: { rung: string; a: { data: BackcastDoc | null; error: OpError | null } }) {
  const a = props.a
  if (a.error) return <tr><td>{props.rung}</td><td colSpan={3}>{a.error.message}{a.error.fix && <small> {a.error.fix}</small>}</td></tr>
  if (!a.data) return <tr><td>{props.rung}</td><td colSpan={3}>…</td></tr>
  const d = a.data
  return (
    <tr class={d.ok === false ? 'mk-pen' : ''}>
      <td>{props.rung}</td><td>{verdict(d)}</td><td>{d.days.length} ({d.days_without_data.length} without data)</td>
      <td>{d.bars.length ? d.bars.map((b) => `${b.metric}: ${F.num(b.value, 3)} ≤ ${b.le}`).join(' · ') : 'report-only (no hard bar)'}</td>
    </tr>
  )
}

/** Why a rung is what it is: its reasons (each a failure, with its day) and its notes (what it did not check). */
function RungWhy(props: { rung: string; d: BackcastDoc | null }) {
  const d = props.d
  if (!d || (!d.reasons?.length && !d.notes?.length)) return null
  return (
    <details class="mk-why" open={d.ok === false}>
      <summary>{props.rung}: {d.reasons?.length ? `${d.reasons.length === 1 ? '1 reason' : `${d.reasons.length} reasons`}` : 'notes'}</summary>
      {d.reasons?.length > 0 && <ul class="mk-notes">{d.reasons.map((x) => <li class="bad">{x}</li>)}</ul>}
      <Notes notes={d.notes} />
    </details>
  )
}

function MisoScoreboard() {
  // one call per rung, made here so the card can show each result's marks above the table
  const answers = RUNGS.map((r) => useOp<BackcastDoc>('markets', 'markets.backcast', { market: 'miso', rung: r, days: 30, stored: true }))
  return (
    <Card title="MISO: the scoreboard by rung" aside="stored rows only: opening this never starts a re-clear">
      <Marks docs={answers.map((a) => a.data)} />
      <table class="ptbl mk-tbl">
        <thead><tr><th>Rung</th><th>Verdict</th><th>Days (last 30)</th><th>Bars</th></tr></thead>
        <tbody>{RUNGS.map((r, i) => <RungRow rung={r} a={answers[i]} />)}</tbody>
      </table>
      {RUNGS.map((r, i) => <RungWhy rung={r} d={answers[i].data} />)}
      <Note>E0's one MEC per interval is its hard bar (the identity holds by construction and is only reported). E1 and E2 are report-only until measured on recorded days, so they read “not checked” unless a check of their own finds a fault. E2 is scored against the ex-ante MEC only, and hours with an ELMP effect are flagged, never scored.</Note>
    </Card>
  )
}

const SECTIONS = [
  { id: 'miso:prices:components', order: 10, Component: MisoComponents },
  { id: 'miso:prices:elmp-effect', order: 20, Component: MisoElmpEffect },
  { id: 'miso:constraints:rdt', order: 10, Component: MisoRdt },
  { id: 'miso:reserves:cascade', order: 10, Component: MisoReserves },
  { id: 'miso:scoreboard:rungs', order: 10, Component: MisoScoreboard },
]

for (const s of SECTIONS) registerPanelSection({ ...s, tool: TOOL })
