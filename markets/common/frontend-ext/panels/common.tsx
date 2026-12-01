// What the panels share: one op call per (market, day, inputs) with stale answers dropped, the refusal shown with its
// reason and fix, the market packages' sections for a panel, and small tables.
import type { ComponentChildren } from 'preact'
import { useEffect, useState } from 'preact/hooks'
import * as F from '@chatlmp/format'
import { ErrorState, Loading } from '@chatlmp/ui/widgets'
import { op, OpError, type Doc } from '../api'
import { marketSections, type PanelId } from '../state'

export interface Answer<T> { data: T | null; error: OpError | null; loading: boolean; reload: () => void }

/** Run `name` with `inputs` whenever they change; an answer to an earlier request is dropped. */
export function useOp<T>(name: string, inputs: Record<string, unknown> | null): Answer<T> {
  const key = inputs ? JSON.stringify(inputs) : ''
  const [state, setState] = useState<{ key: string; data: T | null; error: OpError | null }>({ key: '', data: null, error: null })
  const [tick, setTick] = useState(0)
  useEffect(() => {
    if (!inputs) return
    let live = true
    setState({ key: '', data: null, error: null })
    op<T>(name, inputs)
      .then((data) => { if (live) setState({ key, data, error: null }) })
      .catch((e) => { if (live) setState({ key, data: null, error: e instanceof OpError ? e : new OpError('internal', String(e?.message || e), null) }) })
    return () => { live = false }
  }, [name, key, tick])
  return { data: state.key === key ? state.data : null, error: state.error, loading: !!inputs && state.key !== key && !state.error,
    reload: () => setTick((t) => t + 1) }
}

/** A refusal. "Unavailable" reads as a state, anything else as an error: a package with no such member says so with the
 * developer's hint; a member that found nothing shows the market's own reason. */
export function Refusal(props: { error: OpError; what: string; onRetry?: () => void }) {
  const e = props.error
  if (e.missing) {
    const { cause, reason } = e.details
    const head = cause === 'no_member' ? `${props.what}: not in this market's package yet`
      : cause === 'no_data' ? (reason ?? `${props.what}: no data on file for this market`)
        : `${props.what}: unavailable`
    return (
      <div class="mk-missing" role="status">
        <b>{head}</b>
        {!(cause === 'no_data' && reason) && <span>{e.message}</span>}
        {e.fix && <small>{e.fix}</small>}
      </div>
    )
  }
  return <ErrorState title={`${props.what} unavailable`} message={e.message} hint={e.fix} onRetry={props.onRetry} />
}

/** What a result says must be read before its numbers, as the view shows it: its `synthetic` warning (also when only the
 * provenance carries the mark, or says it cannot tell), the adapter's `issues`, what the market's package says, and the
 * credit the market's terms require (the result's `credit`, else its provenance's), unless a note already says it. */
export function marksOf(doc: Doc | null | undefined): { synthetic: string | null; issues: string[]; notes: string[]; credit: string | null } {
  const prov = doc?.provenance
  const synthetic = doc?.synthetic
    ?? (prov?.synthetic === true ? `SYNTHETIC: what this result read is invented test data${prov.synthetic_reason ? ` (${prov.synthetic_reason})` : ''}. Never present these numbers as real.`
      : prov?.synthetic === null ? `UNKNOWN whether this data is real${prov.synthetic_reason ? ` (${prov.synthetic_reason})` : ''}: do not present these numbers as real without checking.`
        : null)
  const notes = doc?.market_notes ?? []
  const said = (doc?.credit ?? prov?.credit ?? '').trim()
  const credit = said && !notes.some((n) => n.includes(said)) ? said : null
  return { synthetic, issues: doc?.issues ?? [], notes, credit }
}

/** The marks of one result, above the panel's own content (nothing when there is none). */
export function Marks(props: { doc: Doc | null | undefined }) {
  const { synthetic, issues, notes, credit } = marksOf(props.doc)
  if (!synthetic && !issues.length && !notes.length && !credit) return null
  return (
    <div class="mk-marks">
      {synthetic && <div class="mk-synthetic" role="alert"><b>Invented data</b><span>{synthetic}</span></div>}
      {issues.length > 0 && (
        <details class="mk-issues"><summary>{issues.length === 1 ? '1 issue' : `${issues.length} issues`} in the files read</summary>
          <ul class="mk-notes">{issues.map((x) => <li class="bad">{x}</li>)}</ul></details>
      )}
      {notes.length > 0 && <ul class="mk-notes mk-market-notes" aria-label="What this market's package says">{notes.map((x) => <li>{x}</li>)}</ul>}
      {credit && <p class="mk-notes mk-credit" aria-label="Source">{credit}</p>}
    </div>
  )
}

/** Loading, refused, or the content, led by the result's marks (`Marks`). */
export function Answered<T extends Doc>(props: { a: Answer<T>; what: string; loading: string; children: (d: T) => ComponentChildren }) {
  if (props.a.error) return <Refusal error={props.a.error} what={props.what} onRetry={props.a.reload} />
  if (!props.a.data) return <Loading>{props.loading}</Loading>
  return <><Marks doc={props.a.data} />{props.children(props.a.data)}</>
}

/** The sections a market package registered for this panel, after the generic content. */
export function Sections(props: { panel: PanelId }) {
  const xs = marketSections(props.panel)
  if (!xs.length) return null
  return <div class="mk-sections">{xs.map((x) => <x.Component key={x.id} />)}</div>
}

const SYMBOLS: Record<string, string> = { USD: '$', CAD: 'C$' }
const symbol = (currency: string) => SYMBOLS[currency] ?? `${currency} `

/** A money figure in its market's currency, written as the core writes dollars: nothing is ever converted. */
export const money = (v: number | null | undefined, currency: string, digits = 2) => F.usd(v, digits).replace('$', () => symbol(currency))

/** The unit of a price in that currency: `$/MWh`, `C$/MWh`. */
export const perMwh = (currency: string) => `${symbol(currency).trim()}/MWh`

export function Tile(props: { label: string; value: ComponentChildren; sub?: ComponentChildren; tone?: 'ok' | 'warn' | '' }) {
  return (
    <div class={`tile ${props.tone ?? ''}`}>
      <span class="tile-l">{props.label}</span>
      <span class="tile-v">{props.value}</span>
      {props.sub && <span class="tile-s">{props.sub}</span>}
    </div>
  )
}

export function Notes(props: { reasons?: string[]; notes?: string[] }) {
  const r = props.reasons ?? [], n = props.notes ?? []
  if (!r.length && !n.length) return null
  return (
    <ul class="mk-notes">
      {r.map((x) => <li class="bad">{x}</li>)}
      {n.map((x) => <li>{x}</li>)}
    </ul>
  )
}

/** A short UTC interval end as the market's local clock (hour:minute), for chart labels. */
export function clock(iso: string, tz: string): string {
  try {
    return new Intl.DateTimeFormat('en-US', { timeZone: tz, hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(iso))
  } catch { return iso.slice(11, 16) }
}

// `ok: null` is a check that enforced nothing (markets.backcast, markets.sf): "not checked", never a pass or a fail.
export const Ok = (props: { ok: boolean | null; yes?: string; no?: string }) =>
  props.ok === null
    ? <span class="mk-flag none" title="nothing was enforced: the scores are report-only">not checked</span>
    : <span class={`mk-flag ${props.ok ? 'ok' : 'bad'}`}>{props.ok ? (props.yes ?? 'pass') : (props.no ?? 'fail')}</span>
