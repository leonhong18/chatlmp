// IESO's sections of the Markets view. Each one reads the same op the CLI and MCP answer, so a refusal reaches the page
// with its reason and fix: `markets.*` through /api/markets/op, `ieso.*` through /api/ieso/op. Every card that shows
// IESO content ends with IESO's notice, visible (`Notice`). Not yet checked in a browser: typechecked and rendered
// without one (tests/test_ui_marks.py).
//
// The IESO rule values and wording restated in this file (the price bounds, the reference location, the notes) are
// IESO content, not licensed under the Apache License 2.0 (the package's NOTICE, markets/ieso/NOTICE); they stay under
// IESO's Terms of Use:
// Copyright © 2004-2026 Independent Electricity System Operator, all rights reserved. This information is subject to
// the Terms of Use set out in the IESO’s website (www.ieso.ca)
//
// The market and day come from the page's URL (`market`, `mday`), which the Markets view keeps current. Its state
// module cannot be imported from a separate package: CHATLMP_UI_EXT directories have no fixed relative location and
// the core gives extensions no alias for one another. A section re-renders with its panel when the day changes.
import { useEffect, useState } from 'preact/hooks'
import * as F from '@chatlmp/format'
import { Card } from '@chatlmp/pages/chart'

interface OpError { code: string; message: string; fix: string | null }
interface Answer<T> { data: T | null; error: OpError | null; loading: boolean }

function view(): { market: string | null; day: string | null } {
  const q = new URLSearchParams(location.search)
  return { market: q.get('market'), day: q.get('mday') }
}

async function call<T>(name: string, inputs: Record<string, unknown>): Promise<T> {
  const route = name.startsWith('ieso.') ? 'ieso' : 'markets'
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
  return { data: state.key === key ? state.data : null, error: state.error, loading: !!inputs && state.key !== key && !state.error }
}

function Refused(props: { error: OpError; what: string }) {
  return (
    <div class="mk-missing" role="status">
      <b>{props.what}</b>
      <span>{props.error.message}</span>
      {props.error.fix && <small>{props.error.fix}</small>}
    </div>
  )
}

// What a result says must be read before its numbers, as the Markets view's own panels show it (chatlmp-markets'
// panels/common.tsx `Marks`, which a separate package cannot import): the `synthetic` warning (also when only the
// provenance carries the mark, or says it cannot tell), a failed rung's `reasons`, the files' `issues`, the op's `notes`
// and what IESO's package says (`market_notes`). Several documents (the scoreboard's rungs) show each text once.
interface Marked {
  synthetic?: string | null; reasons?: string[]; issues?: string[]; notes?: string[]; market_notes?: string[]
  provenance?: { synthetic?: boolean | null; synthetic_reason?: string | null }
}

function syntheticOf(d: Marked | null | undefined): string | null {
  const prov = d?.provenance
  const why = prov?.synthetic_reason ? ` (${prov.synthetic_reason})` : ''
  return d?.synthetic
    ?? (prov?.synthetic === true ? `SYNTHETIC: what this result read is invented test data${why}. Never present these numbers as real.`
      : prov?.synthetic === null ? `UNKNOWN whether this data is real${why}: do not present these numbers as real without checking.`
        : null)
}

function Marks(props: { docs: (Marked | null | undefined)[] }) {
  const ds = props.docs.filter((d): d is Marked => !!d)
  const once = (xs: (string | null | undefined)[]) => [...new Set(xs.filter((x): x is string => !!x))]
  const synthetic = once(ds.map(syntheticOf))
  const reasons = once(ds.flatMap((d) => d.reasons ?? []))
  const issues = once(ds.flatMap((d) => d.issues ?? []))
  const notes = once(ds.flatMap((d) => d.notes ?? []))
  const told = once(ds.flatMap((d) => d.market_notes ?? []))
  if (!synthetic.length && !reasons.length && !issues.length && !notes.length && !told.length) return null
  return (
    <div class="mk-marks">
      {synthetic.map((s) => <div class="mk-synthetic" role="alert"><b>Invented data</b><span>{s}</span></div>)}
      {reasons.length > 0 && <ul class="mk-notes" aria-label="Why it failed">{reasons.map((x) => <li class="bad">{x}</li>)}</ul>}
      {issues.length > 0 && (
        <details class="mk-issues"><summary>{issues.length === 1 ? '1 issue' : `${issues.length} issues`} in the files read</summary>
          <ul class="mk-notes">{issues.map((x) => <li class="bad">{x}</li>)}</ul></details>
      )}
      {notes.length > 0 && <ul class="mk-notes">{notes.map((x) => <li>{x}</li>)}</ul>}
      {told.length > 0 && (
        <details class="mk-issues"><summary>What IESO's package says ({told.length})</summary>
          <ul class="mk-notes mk-market-notes">{told.map((x) => <li>{x}</li>)}</ul></details>
      )}
    </div>
  )
}

// IESO's notice, word for word (chatlmp_ieso.reports.ATTRIBUTION): shown, never collapsed, under every card that shows
// IESO content.
const ATTRIBUTION = 'Copyright © 2004-2026 Independent Electricity System Operator, all rights reserved. This information is subject to the Terms of Use set out in the IESO’s website (www.ieso.ca)'

function Notice() {
  return <small class="mk-muted mk-notice">{ATTRIBUTION}</small>
}

function Answered<T extends Marked>(props: { a: Answer<T>; what: string; children: (d: T) => any }) {
  if (props.a.error) return <Refused error={props.a.error} what={props.what} />
  if (!props.a.data) return <div class="mk-muted">Reading {props.what.toLowerCase()}…</div>
  return <><Marks docs={[props.a.data]} />{props.children(props.a.data)}<Notice /></>
}

// Money is labelled from the `currency` of the result it belongs to, as the Markets view's own panels do; nothing is
// converted. Those panels' helpers cannot be imported from a separate package (see above).
const SYMBOLS: Record<string, string> = { USD: '$', CAD: 'C$' }
const symbol = (currency: string) => SYMBOLS[currency] ?? `${currency} `
const money = (v: number | null | undefined, currency: string, digits = 2) => F.usd(v, digits).replace('$', () => symbol(currency))
const perMwh = (currency: string) => `${symbol(currency).trim()}/MWh`
const clipRange = (currency: string) => `[${money(-100, currency, 0)}, ${money(2000, currency, 0)}]`
const spelled = (currency: string) => (currency === 'CAD' ? 'Canadian dollars (CAD)' : currency)

// ---- prices ---------------------------------------------------------------------------------------------------------
interface Decompose extends Marked { components: string[]; day: string; currency: string; day_range: Record<string, { min: number | null; mean: number | null; max: number | null }> }

export function ComponentMap() {
  const { market, day } = view()
  const a = useOp<Decompose>('markets.decompose', market === 'ieso' ? { market, day, limit: 1 } : null)
  return (
    <Card title="IESO price components" aside="LMP = reference + loss + congestion, all added; EST hour-ending">
      <Answered a={a} what="Published components">
        {(d) => (
          <>
            <table class="ptbl mk-tbl">
              <thead><tr><th>Component</th><th>Meaning here</th><th>Day min, {perMwh(d.currency)}</th><th>Day mean, {perMwh(d.currency)}</th><th>Day max, {perMwh(d.currency)}</th></tr></thead>
              <tbody>
                {['lmp', ...d.components].map((c) => (
                  <tr>
                    <td>{c}</td><td>{meaning(c, d.currency)}</td>
                    <td>{money(d.day_range[c]?.min, d.currency)}</td><td>{money(d.day_range[c]?.mean, d.currency)}</td><td>{money(d.day_range[c]?.max, d.currency)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p class="mk-muted">All prices are in {spelled(d.currency)}. Reference is one bus, Richview Transformer Station. Loss components are a large share of the price. Prices are clipped to {clipRange(d.currency)}.</p>
          </>
        )}
      </Answered>
    </Card>
  )
}
const MEANING: Record<string, string> = {
  energy: 'reference price at Richview Transformer Station',
  loss: 'marginal loss factor × reference',
  congestion: 'congestion, Σ shift factor × shadow price',
}
const meaning = (c: string, currency: string) => (c === 'lmp' ? `published price, clipped to ${clipRange(currency)}` : MEANING[c] ?? '–')

interface Interties extends Marked {
  currency: string; days: string[]; attribution: string
  zones: { zone: string; locations: string[]; hours: number; icp_min: number | null; icp_mean: number | null; icp_max: number | null; hours_external_congestion: number; hours_nisl: number }[]
}

export function Interties() {
  const { market, day } = view()
  const a = useOp<Interties>('ieso.interties', market === 'ieso' ? { start: day, days: 1, limit: 1 } : null)
  return (
    <Card title="Intertie zones" aside="radial zones, not network; ICP = external congestion + NISL">
      <Answered a={a} what="Intertie prices">
        {(d) => (
          <>
            <table class="ptbl mk-tbl">
              <thead><tr><th>Zone</th><th>Locations</th><th>ICP min, {perMwh(d.currency)}</th><th>ICP mean, {perMwh(d.currency)}</th><th>ICP max, {perMwh(d.currency)}</th><th>Hours external congestion</th><th>Hours NISL</th></tr></thead>
              <tbody>{d.zones.map((z) => (
                <tr><td>{z.zone}</td><td>{z.locations.length}</td><td>{money(z.icp_min, d.currency)}</td><td>{money(z.icp_mean, d.currency)}</td><td>{money(z.icp_max, d.currency)}</td><td>{z.hours_external_congestion}</td><td>{z.hours_nisl}</td></tr>
              ))}</tbody>
            </table>
            <small class="mk-muted">{d.attribution}</small>
          </>
        )}
      </Answered>
    </Card>
  )
}

interface Oemp extends Marked {
  currency: string; days: string[]; attribution: string
  daily: { day: string; ozp_mean: number | null; oemp_mean: number | null; all_in: { oemp: number; global_adjustment: number; other: number; total: number } | null }[]
  global_adjustment: { month: string; rates: Record<string, number>; used: string | null; label: string }[]
  lfda: { status: string; reason?: string; fix?: string }
}

export function Oemp() {
  const { market, day } = view()
  const a = useOp<Oemp>('ieso.oemp', market === 'ieso' ? { start: day, days: 1, limit: 1 } : null)
  return (
    <Card title="Ontario load price" aside="DA Ontario Zonal Price; OEMP adds the LFDA">
      <Answered a={a} what="Ontario Zonal Price">
        {(d) => (
          <>
            <table class="ptbl mk-tbl">
              <thead><tr><th>Day</th><th>DA OZP mean, {perMwh(d.currency)}</th><th>OEMP mean, {perMwh(d.currency)}</th><th>Global Adjustment (out of market), {perMwh(d.currency)}</th></tr></thead>
              <tbody>{d.daily.map((r) => {
                const ga = d.global_adjustment.find((g) => g.month === r.day.slice(0, 7))
                return <tr><td>{r.day}</td><td>{money(r.ozp_mean, d.currency)}</td><td>{money(r.oemp_mean, d.currency)}</td><td>{ga?.used ? `${money(ga.rates[ga.used], d.currency)} (${ga.used})` : '–'}</td></tr>
              })}</tbody>
            </table>
            {d.lfda.status !== 'given' && <p class="mk-muted">OEMP not computed: {d.lfda.reason} {d.lfda.fix}</p>}
            <p class="mk-muted">The Global Adjustment is outside the market and outside every LMP.</p>
            <small class="mk-muted">{d.attribution}</small>
          </>
        )}
      </Answered>
    </Card>
  )
}

// ---- constraints ----------------------------------------------------------------------------------------------------
interface Constraints extends Marked {
  day: string; currency: string; penalty_priced_rows: number; binding_rows: number
  penalty_prices: { class: string; prices: (number | null)[] }[]
  constraints: { constraint: string; penalty_priced: number; penalty_class: string | null; max_mu: number | null }[]
}

export function ConstraintFlags() {
  const { market, day } = view()
  const a = useOp<Constraints>('markets.constraints', market === 'ieso' ? { market, day, limit: 500 } : null)
  return (
    <Card title="IESO penalty-priced constraints" aside="a penalty band set these shadow prices, not redispatch">
      <Answered a={a} what="Binding constraints">
        {(d) => {
          const flagged = d.constraints.filter((c) => c.penalty_priced > 0)
          return (
            <>
              <p class="mk-muted">{d.penalty_priced_rows} of {d.binding_rows} binding rows on {d.day} are penalty-priced. Scheduling-run and pricing-run penalties differ; LMPs come from the pricing run.</p>
              {flagged.length > 0 && (
                <table class="ptbl mk-tbl">
                  <thead><tr><th>Constraint</th><th>Intervals penalty-priced</th><th>Class</th><th>Max μ, {perMwh(d.currency)}</th></tr></thead>
                  <tbody>{flagged.map((c) => <tr><td>{c.constraint}</td><td>{c.penalty_priced}</td><td>{c.penalty_class ?? '–'}</td><td>{money(c.max_mu, d.currency)}</td></tr>)}</tbody>
                </table>
              )}
            </>
          )
        }}
      </Answered>
      <p class="mk-muted">Shadow prices are published at least 5 days after the trading day: a recent day has none yet.</p>
    </Card>
  )
}

// ---- reserves --------------------------------------------------------------------------------------------------------
interface Params extends Marked { at: string; requirements: { id: string; products: string[]; locations: string; sense: string; kind: string; quantity: unknown; unit: string | null; source: string }[] }

// A requirement written as rule text (unit `text`: "most_severe_single_contingency", "TOT10R+TOT30R") is a rule, not a
// quantity, so it never reads as a number with the unit "text"
const quantity = (r: Params['requirements'][number]) =>
  r.quantity === null ? '–' : r.unit === 'text' ? `rule: ${String(r.quantity)}` : `${String(r.quantity)} ${r.unit ?? ''}`.trim()

export function ReservesBySet() {
  const { market, day } = view()
  const a = useOp<Params>('markets.params', market === 'ieso' ? { market, at: day, limit: 1 } : null)
  return (
    <Card title="IESO reserves by requirement set" aside="cascaded 10S, 10N and 30R; regional minimum and maximum rows">
      <Answered a={a} what="Reserve requirements">
        {(d) => {
          const groups = new Map<string, Params['requirements']>()
          for (const r of d.requirements) groups.set(r.locations, [...(groups.get(r.locations) ?? []), r])
          return (
            <table class="ptbl mk-tbl">
              <thead><tr><th>Location set</th><th>Requirement</th><th>Products</th><th>Sense</th><th>Quantity on {d.at}</th><th>Source</th></tr></thead>
              <tbody>{[...groups.entries()].flatMap(([set, rows]) => rows.map((r) => (
                <tr><td>{set}</td><td>{r.id}</td><td>{r.products.join(', ')}</td><td>{r.sense}</td><td>{quantity(r)}</td><td>{r.source}</td></tr>
              )))}</tbody>
            </table>
          )
        }}
      </Answered>
    </Card>
  )
}

// ---- the scoreboard --------------------------------------------------------------------------------------------------
// `ok` is three-valued since chatlmp-markets interface version 3: null is "not checked" (nothing to test, or no bar),
// never a pass and never a fail
interface Backcast extends Marked { currency: string; days: string[]; ok: boolean | null; bars: { metric: string; stat: string; value: number | null; le: number; ok: boolean; n: number }[] }

const RUNGS = ['E0', 'E1', 'E2'] as const

function Rung(props: { rung: string; a: Answer<Backcast> }) {
  const { a } = props
  const bars = (d: Backcast) => d.bars.map((b) => `${b.metric} ${b.stat} ${money(b.value, d.currency, 4)} ≤ ${money(b.le, d.currency, 4)}`).join('; ')
  return (
    <tr>
      <td>{props.rung}</td>
      {a.error ? <td colSpan={3}>{a.error.message}</td> : !a.data ? <td colSpan={3}>…</td> : (
        <>
          <td class={a.data.ok === true ? 'mk-flag ok' : a.data.ok === false ? 'mk-flag bad' : 'mk-flag'}>{a.data.ok === true ? 'pass' : a.data.ok === false ? 'fail' : props.rung === 'E2' ? 'report-only: not checked' : 'not checked'}</td>
          <td>{a.data.days.length}</td>
          <td>{[bars(a.data) || (props.rung === 'E2' ? 'a fundamental model, inferred: no bar until measured' : 'no bar'), ...(a.data.reasons ?? [])].join('; ')}</td>
        </>
      )}
    </tr>
  )
}

export function Scoreboard() {
  const { market } = view()
  const on = market === 'ieso'
  // the hooks in a fixed order, one per rung; each rung's marks go above the table, each distinct text once
  const answers = RUNGS.map((rung) => useOp<Backcast>('markets.backcast', on ? { market, rung, days: 7, stored: true, limit: 1 } : null))
  return (
    <Card title="IESO scoreboard by rung" aside="offers are never public, so the day-ahead market cannot be replayed: E2 is a model">
      <Marks docs={answers.map((a) => a.data)} />
      <table class="ptbl mk-tbl">
        <thead><tr><th>Rung</th><th>Result</th><th>Days</th><th>Bars, or why it refuses</th></tr></thead>
        <tbody>{RUNGS.map((rung, i) => <Rung rung={rung} a={answers[i]} />)}</tbody>
      </table>
      <Notice />
    </Card>
  )
}

// ---- your files and IESO's terms --------------------------------------------------------------------------------------
// No downloader ships with this package, so this section says how files get in; IESO's notice ends it, as every card
// (`Answered`); the data-access rules in force come from the parameter table.
interface DataTerms extends Marked { at: string }

export function FilesTerms() {
  const { market, day } = view()
  const on = market === 'ieso'
  const p = useOp<DataTerms>('markets.params', on ? { market, at: day, limit: 1 } : null)
  return (
    <Card title="IESO files and terms" aside="IESO keeps each report online only for a limited time">
      <Answered a={p} what="Data terms">
        {(d) => (
          <p>Your files: download IESO's public reports yourself from reports-public.ieso.ca (no key, no login) and copy them
            in with <code>chatlmp ieso import --files PATH</code>; nothing here downloads. The data-access rules in force on {d.at}:
            <code>chatlmp markets params --market ieso --prefix data_terms.</code></p>
        )}
      </Answered>
    </Card>
  )
}
