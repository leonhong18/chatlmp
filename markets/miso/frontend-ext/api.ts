// What the sections call: the core's Markets route for the generic ops (POST /api/markets/op/<name>) and this package's
// for the MISO ops (POST /api/miso/op/<name>, src/chatlmp_miso/api.py). A refusal comes back as {error: {code, message,
// fix}} and is shown with its reason and fix, never as an empty table.
export class OpError extends Error {
  code: string
  fix: string | null
  constructor(code: string, message: string, fix: string | null) {
    super(message)
    this.name = 'OpError'
    this.code = code
    this.fix = fix
  }
  get missing(): boolean { return this.code === 'unavailable' }
}

export async function op<T>(route: 'markets' | 'miso', name: string, inputs: Record<string, unknown> = {}): Promise<T> {
  const body = Object.fromEntries(Object.entries(inputs).filter(([, v]) => v !== undefined && v !== null && v !== ''))
  let res: Response
  try {
    res = await fetch(`/api/${route}/op/${encodeURIComponent(name)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
  } catch (e: unknown) {
    throw new OpError('internal', `the API did not answer (${String(e)})`, 'start it with scripts/dev')
  }
  let doc: any = null
  try { doc = await res.json() } catch { /* not JSON */ }
  if (!res.ok || doc?.error) {
    const err = doc?.error
    if (err && typeof err.message === 'string') throw new OpError(err.code ?? 'internal', err.message, err.fix ?? null)
    throw new OpError('internal', `${res.status} ${res.statusText}`, null)
  }
  return doc as T
}

// The day the Markets view is on (its own URL state, `?mday=`; the view re-renders its panels when it changes).
export const activeDay = (): string | null => new URLSearchParams(location.search).get('mday')

// ---- the op documents (src/chatlmp_miso/commands, the output models) ----------------------------------------------
/** What every result may carry ahead of its numbers: `synthetic` (the warning, present only when what the op read is
 * invented test data), the adapter's `issues`, the market's own statements (`market_notes`, on the generic ops) and its
 * provenance, whose `inferred` names each input that is not published. */
export interface Provenance { synthetic?: boolean | null; synthetic_reason?: string; basis?: string; inferred?: string[] }
export interface Doc { synthetic?: string | null; issues?: string[]; market_notes?: string[]; provenance?: Provenance }
export interface RdtRow {
  day: string; interval_end: string; constraint: string; direction: string; posted: number; mu: number; penalty_priced: boolean
  hour_ending?: number; mec?: number | null; north_central?: number | null; south?: number | null
  rdt_in_mcc?: { north_central: number; south: number } | null; flow_mw?: number | null
}
export interface RdtDoc extends Doc {
  currency: string; days: string[]; run: string; limits: { north_to_south_mw: number; south_to_north_mw: number; names: Record<string, string> }
  penalty: { class: string; basis: string; bands: [number, number][] }
  binding: RdtRow[]; total: number; notes: string[]
  summary: { binding_intervals: number; by_direction: Record<string, number>; penalty_priced: number; max_mu: number | null; mean_mu: number | null; mean_side_spread: number | null }
}
export interface ElmpRow { interval_end: string; hour_ending: number; ex_ante_mec: number; ex_post_mec: number; delta_mec: number; max_abs_delta_lmp: number; flagged: boolean }
export interface ElmpDoc extends Doc {
  currency: string; days: string[]; settles: string; flag_usd: number; intervals: ElmpRow[]; notes: string[]
  summary: { intervals: number; flagged_intervals: number; mean_delta_mec: number | null; mean_abs_delta_mec: number | null; max_abs_delta_mec: number | null }
}
export interface Component { id: string; sources: Record<string, string>; sign: Record<string, number> }
export interface MarketRow { id: string; display_tz: string; components: Component[]; ladder: { id: string; metric: string; bar: string }[] }
export interface ListDoc extends Doc { markets: MarketRow[] }
export interface ParamsDoc extends Doc {
  at: string
  params: { key: string; value: unknown; unit: string; effective_from: string; note: string }[]
  requirements: { id: string; products: string[]; locations: string; kind: string; curve: string | null }[]
}
/** `ok` is three-valued: true passed, false failed (`reasons` says why), null NOT CHECKED (nothing gated the rung). */
export interface BackcastDoc extends Doc {
  rung: string; ok: boolean | null; reasons: string[]; days: string[]; days_without_data: { day: string; reason: string }[]; notes: string[]
  bars: { metric: string; stat: string; value: number | null; le: number; ok: boolean }[]
}
