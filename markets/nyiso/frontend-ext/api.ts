// The Markets view's endpoint, as NYISO's sections use it. The pinned core gives one UI extension no alias to import
// another's modules (chatlmp-markets' `frontend-ext/api.ts` and `state.ts`), so this keeps its own small copy of the
// call, and reads the shown market and day from the URL, which the Markets view keeps current (`?market=&mday=`).
import { useEffect, useState } from 'preact/hooks'
import * as F from '@chatlmp/format'

/** `cause`: `no_member` (the package has no such member) or `no_data` (it has, and found nothing); `reason`: the market's own words. */
export interface RefusalDetails { cause?: 'no_member' | 'no_data'; reason?: string; [k: string]: unknown }

export class OpError extends Error {
  code: string
  fix: string | null
  details: RefusalDetails
  constructor(code: string, message: string, fix: string | null, details: RefusalDetails = {}) {
    super(message)
    this.code = code
    this.fix = fix
    this.details = details
  }
  get missing(): boolean { return this.code === 'unavailable' }
}

export async function op<T>(name: string, inputs: Record<string, unknown>): Promise<T> {
  const body = Object.fromEntries(Object.entries(inputs).filter(([, v]) => v !== undefined && v !== null && v !== ''))
  const res = await fetch(`/api/markets/op/${encodeURIComponent(name)}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  let doc: any = null
  try { doc = await res.json() } catch { /* not JSON */ }
  // an expected refusal answers 200 with the error document, so the document decides and not the status
  if (!res.ok || doc?.error) throw new OpError(doc?.error?.code ?? 'internal', doc?.error?.message ?? res.statusText, doc?.error?.fix ?? null, doc?.error?.details ?? {})
  return doc as T
}

/** The market and day the Markets view shows (the URL it keeps; read on each render, which a change of either causes). */
export function shown(): { market: string | null; day: string | null } {
  const q = new URLSearchParams(location.search)
  return { market: q.get('market'), day: q.get('mday') }
}

export interface Answer<T> { data: T | null; error: OpError | null; loading: boolean }

/** What every `markets.*` result may lead with (chatlmp-markets `commands/common.py` READ_FIRST): `synthetic`, the
 * warning when what the op read is invented test data (or `provenance.synthetic` true, or null when the market's own
 * check could not tell), the adapters' `issues`, and what NYISO's package says about the op (`market_notes`). */
export interface Marked {
  synthetic?: string | null
  issues?: string[]
  market_notes?: string[]
  provenance?: { synthetic?: boolean | null; synthetic_reason?: string; basis?: string }
}

/** Run `name` with `inputs` when they change; a stale answer is dropped. `inputs: null` waits (no market or day yet). */
export function useOp<T>(name: string, inputs: Record<string, unknown> | null): Answer<T> {
  const key = inputs ? JSON.stringify(inputs) : ''
  const [state, setState] = useState<{ key: string; data: T | null; error: OpError | null }>({ key: '', data: null, error: null })
  useEffect(() => {
    if (!inputs) return
    let live = true
    setState({ key: '', data: null, error: null })
    op<T>(name, inputs)
      .then((data) => { if (live) setState({ key, data, error: null }) })
      .catch((e) => { if (live) setState({ key, data: null, error: e instanceof OpError ? e : new OpError('internal', String(e?.message ?? e), null) }) })
    return () => { live = false }
  }, [name, key])
  return { data: state.key === key ? state.data : null, error: state.error, loading: !!inputs && state.key !== key && !state.error }
}

const SYMBOLS: Record<string, string> = { USD: '$', CAD: 'C$' }
const symbol = (currency: string) => SYMBOLS[currency] ?? `${currency} `

/** A money figure in its result's currency, written as the core writes dollars: nothing is ever converted. */
export const money = (v: number | null | undefined, currency: string, digits = 2) => F.usd(v, digits).replace('$', () => symbol(currency))

/** The currency's sign alone, for a unit such as `$/MWh`. */
export const moneyUnit = (currency: string) => symbol(currency).trim()
