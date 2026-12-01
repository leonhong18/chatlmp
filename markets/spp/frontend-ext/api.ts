// How SPP's sections read their data: POST /api/spp/op/<name> runs a `spp.*` op, POST /api/markets/op/<name> a generic
// `markets.*` op. Each answers with the op's own document, the one the CLI prints and the MCP tool returns, so a section
// shows what agents get, refusals included. A refusal comes back as {error: {code, message, fix}}.

export class OpError extends Error {
  code: string
  fix: string | null
  constructor(code: string, message: string, fix: string | null) {
    super(message)
    this.name = 'OpError'
    this.code = code
    this.fix = fix
  }
  /** An `unavailable` answer is an expected state (no archive on disk), not a failure. */
  get missing(): boolean { return this.code === 'unavailable' || this.code === 'not_found' }
}

export async function op<T>(name: string, inputs: Record<string, unknown> = {}): Promise<T> {
  const body = Object.fromEntries(Object.entries(inputs).filter(([, v]) => v !== undefined && v !== null && v !== ''))
  const route = name.startsWith('spp.') ? 'spp' : 'markets'
  let res: Response
  try {
    res = await fetch(`/api/${route}/op/${encodeURIComponent(name)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
  } catch (e: any) {
    throw new OpError('internal', `the API did not answer (${String(e?.message || e)})`, 'start it with scripts/dev')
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

// ---- the op documents (chatlmp_spp/commands/spp.py and the generic ops, the fields read here) ---------------------
export interface AreasDoc {
  currency: string; day: string; source: string | null; transfer_limit_mw: number | null; ties: string[]; notes: string[]; must_know: string[]
  areas: { id: string; file_code: string | null; interconnection: string; energy_name: string; reference: { kind: string; weights: string | null } }[]
  mec: { area: string; intervals: number; min: number | null; mean: number | null; max: number | null }[] | null
  mec_spread: { east_minus_west_mean: number | null; abs_max: number | null } | null
}

export interface DcTiesDoc {
  currency: string; day: string; transfer_limit_mw: number | null; loss_curve: string; days: string[]; notes: string[]
  catalogue: { tie: string; in_market: boolean; nominal_mw: number | null; limit_mw: number | null; status: string }[]
  flows: { tie: string; day: string; intervals: number; net_ew_mw: { mean: number | null; min: number | null; max: number | null }; ew_intervals: number; we_intervals: number; at_limit_intervals: number | null; shadow_price: { nonzero_intervals: number; max_abs: number | null } }[] | null
}

export interface CurvesDoc {
  currency: string; day: string; interval: string; notes: string[]
  curves: { product: string; area: string; end: string; requirement_mw: number | null; points: { mw: number | null; price: number | null }[]; shapes_in_day: number; rule: { checked: boolean; matches?: boolean; note?: string } }[]
  missing: { product: string; area?: string; reason: string }[]
}

export interface ConstraintsDoc {
  currency: string; day: string; shadow_sign: number; binding_rows: number; penalty_priced_rows: number; m2m_rows: number | null; total: number
  constraints: { constraint: string; intervals: number; penalty_priced: number; penalty_class: string | null; max_mu: number | null; mass: number | null }[]
}

export interface ListMarket {
  id: string; areas: { id: string }[]
  requirements: { id: string; products: string[]; locations: string; sense: string; curve: string | null; kind: string }[]
  ladder: { id: string; metric: string; bar: string }[]
}

export interface BackcastDoc {
  rung: string; ok: boolean | null; reasons: string[]; days: string[]; days_without_data: { day: string; reason: string }[]; notes: string[]
  bars: { metric: string; stat: string; le: number; value: number | null; ok: boolean }[]
}

/** `markets.params --prefix data.terms.`: SPP's terms as dated, cited rows. */
export interface ParamsDoc {
  params: { key: string; value: string | number | boolean | null; note?: string | null; cite?: { doc?: string; url?: string } | null }[]
}
