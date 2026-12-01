// The Markets view's one endpoint: POST /api/markets/op/<name> runs a `markets.*` op (chatlmp_markets/api.py) and
// answers with the op's own document, the one the CLI prints and the MCP tool returns. A refusal comes back as
// {error: {code, message, fix}} and is thrown as an OpError, so a panel shows the reason and what would fix it.

/** `cause`: `no_member` (the package has no such member) or `no_data` (it has, and found nothing); `reason`: the market's own words. */
export interface RefusalDetails { cause?: 'no_member' | 'no_data'; reason?: string; [k: string]: unknown }

export class OpError extends Error {
  code: string
  fix: string | null
  details: RefusalDetails
  constructor(code: string, message: string, fix: string | null, details: RefusalDetails = {}) {
    super(message)
    this.name = 'OpError'
    this.code = code
    this.fix = fix
    this.details = details
  }
  /** The market lacks this data: an expected state (no data filed, or a package not finished), not a failure. */
  get missing(): boolean { return this.code === 'unavailable' }
}

export async function op<T>(name: string, inputs: Record<string, unknown> = {}): Promise<T> {
  const body = Object.fromEntries(Object.entries(inputs).filter(([, v]) => v !== undefined && v !== null && v !== ''))
  let res: Response
  try {
    res = await fetch(`/api/markets/op/${encodeURIComponent(name)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
  } catch (e: any) {
    throw new OpError('internal', `the API did not answer (${String(e?.message || e)})`, 'start it with scripts/dev')
  }
  let doc: any = null
  try { doc = await res.json() } catch { /* not JSON */ }
  if (!res.ok || doc?.error) {
    const err = doc?.error
    if (err && typeof err.message === 'string') throw new OpError(err.code ?? 'internal', err.message, err.fix ?? null, err.details ?? {})
    if (res.status === 404) throw new OpError('not_found', 'the markets route is not mounted', 'load the markets plug-in (chatlmp-markets) in the API')
    throw new OpError('internal', `${res.status} ${res.statusText}`, null)
  }
  return doc as T
}

// ---- the op documents (chatlmp_markets/commands/markets.py, the output models) ------------------------------------
/** `synthetic`: true when what the op read is invented test data, null when the market's own check could not say. */
export interface Provenance {
  run: string | null; market?: { id: string; plugin: string; title: string }; terms: string[]; read: Record<string, unknown>
  synthetic?: boolean | null; synthetic_reason?: string; basis?: string
}
/** What every result may lead with (commands/common.py READ_FIRST): `synthetic` (the warning, present only when the data
 * read is invented or cannot be told real), the adapter's `issues`, `market_notes`, what the market's package says, and
 * `credit`, the citation the market's terms require wherever its figures show (absent when they require none). */
export interface Doc {
  command: string; provenance?: Provenance & { credit?: string | null }; synthetic?: string | null; issues?: string[]
  market_notes?: string[]; credit?: string | null
}

export interface Has { params: boolean; prices: boolean; constraints: boolean; nodes: boolean; archive: boolean; backcast: boolean }
export interface MarketInfo {
  id: string; title: string; plugin: string; display_tz: string; display_tz_label: string
  /** ISO 4217: what every money figure of this market is in. Nothing is converted. */
  currency: string
  areas: { id: string; interconnection: string; energy_name: string; reference_da: { kind: string; bus: string | null; weights: string | null } }[]
  links: { id: string; kind: string; a: string; b: string }[]
  components: { id: string; sources: Record<string, string>; sign: Record<string, number> }[]
  products: { id: string; direction: string; response_min: number | null }[]
  requirements: { id: string; products: string[]; locations: string; sense: string; quantity: string; curve: string | null; kind: string }[]
  penalty_classes: { id: string; basis: string; bands: [number, number][]; band_keys: [number, string][]; external: string | null }[]
  ladder: { id: string; metric: string; bar: string }[]
  price_sources: string[]; sources: string[]; docs: string[]
  has: Has
  gives: Has
  price_days: { n: number; first: string | null; last: string | null }
  /** Why this market's archive is invented test data, or null when it is not marked. */
  synthetic?: string | null
}
export interface ListDoc extends Doc { markets: MarketInfo[] }

export interface LocationRow { location: string; area: string; lmp: number | null; [component: string]: number | string | null }
export interface DecomposeDoc extends Doc {
  market: string; day: string; source: string; currency: string; ok: boolean; reasons: string[]; notes: string[]; rows: number
  components: string[]
  identity: { rows: number; failures: number; max_abs: number | null; tolerance: number | null; skipped: number } | null
  energy: { groups: number; failures: number; max_spread: number | null; allowed: number | null }
  aggregates: { id: string; members: number; intervals: number; status: string; max_abs: number | null; reason: string }[]
  intervals: string[]; energy_series: { area: string; energy: (number | null)[] }[]
  interval: string; locations: LocationRow[]
  day_range: Record<string, { min: number | null; mean: number | null; max: number | null }>
}

export interface ConstraintRow {
  constraint: string; intervals: number; mass: number | null; max_mu: number | null; mean_mu: number | null
  penalty_priced: number; penalty_class: string | null; limit_min: number | null; limit_max: number | null
}
export interface ConstraintsDoc extends Doc {
  market: string; day: string; currency: string; shadow_sign: number; intervals: number; binding_rows: number; penalty_priced_rows: number
  penalty_prices: { class: string; basis: string; prices: (number | null)[]; external: string | null }[]
  constraints: ConstraintRow[]; total: number
}

export interface LossRow { location: string; area: string | null; ell: number | null; iqr: number | null; n: number; lon: number | null; lat: number | null }
export interface Stats { n: number; median: number | null; p99: number | null; max: number | null }
export interface LossesDoc extends Doc {
  market: string; day: string; source: string; currency: string
  references: { area: string; kind: string; bus: string | null; weights: string | null }[]
  locations: LossRow[]; total: number; placed: number; heldout: Stats; notes: string[]
}

export interface ParamRow {
  key: string; value: unknown; unit: string; effective_from: string; effective_to: string | null
  cite: { doc: string; version: string; section: string; url: string | null }; confidence: string; note: string
}
export interface RequirementRow {
  id: string; products: string[]; locations: string; sense: string; kind: string; curve: string | null
  quantity_key: string; quantity: unknown; unit: string | null; source: string; cite: ParamRow['cite'] | null
}
export interface ParamsDoc extends Doc { market: string; at: string; currency: string | null; keys: number; params: ParamRow[]; requirements: RequirementRow[]; warnings: string[] }

export interface BarRow { rung: string; metric: string; stat: string; le: number; min_n: number; value: number | null; n: number; ok: boolean; reason: string }
export interface ScoreRow { rung: string; metric: string; hour_class: string; n: number; median: number | null; mae: number | null; p90: number | null; p99: number | null; max: number | null; bias: number | null; [k: string]: string | number | null }
export interface BackcastDoc extends Doc {
  market: string; rung: string; variant: string | null; currency: string; days: string[]; days_without_data: { day: string; reason: string }[]
  // null: not checked (nothing enforced: the scores are report-only)
  ok: boolean | null; reasons: string[]; checked: string[]; ungated: string[]; bars: BarRow[]; scores: ScoreRow[]; notes: string[]
  partial?: boolean | null
}
