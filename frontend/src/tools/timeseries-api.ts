// The time-series runs (packages/server/src/chatlmp/tools/timeseries.py, docs/timeseries.md): an agent job per run,
// read back hour by hour for the map. Shared by the Time series tool and any extension that starts runs (an
// extension's own inputs endpoints stay in the extension).
import { ApiError, call, detailText } from '../api'
import { followJob, type Followed } from '../poll'

export type TsSource = 'auto' | 'actual' | 'forecast'

export interface TsOptions {
  inputs: string | null // an inputs file's path (the bundled day, an uploaded file) or a provider's name; null: the default provider
  start: string
  days: number
  source: TsSource
  contingencies: 'n1' | 'none'
  monitor_min_kv: number | null
  reserves: 'off' | 'fixed' | 'asdc'
  penalty: number | null
  reference: 'slack' | 'load'
}

export interface TsHourRow {
  i: number; ts: string; date: string; he: number; status: string; certified: boolean
  lambda?: number; lmp_median?: number; penalty_load_share?: number; lmp_load_weighted?: number; lmp_min?: number; lmp_max?: number; cost_per_h?: number
  load_mw: number; system_load_mw: number; wind_mw: number; solar_mw: number; wind_cf: number; solar_cf: number
  binding_pairs?: number; unenforced_pairs?: number; iterations?: number; seeded?: number; ms?: number
  load_src: string; wind_src: string; solar_src: string; topology: string; opened: number; deenergized_sps: number
  congestion_rent?: number; error?: string
  [zone: `price_${string}`]: number
}

export interface TsTopPair { element: string; contingency: string; kv: number | null; hours: number; shadow_price_sum: number; shadow_price_max: number; first: string; unenforced_hours: number }

export interface TsResult {
  status: string
  summary: { hours: number; solved: number; failed: number; certified: number; first: string; last: string; lambda_mean: number | null
    lambda_min: number | null; lambda_max: number | null; lmp_median_mean: number | null; penalty_hours: number; penalty_load_share_max: number; production_cost: number; binding_pair_hours: number; distinct_pairs: number
    topologies: number; wall_s: number; solve_s: number; seeded_hours: number; iterations: number; first_failure?: { ts: string; error: string } }
  notes: { inputs?: string; inputs_file?: string; profile: string; load_basis: string; coupling: string; source: string; as_of: string | null; availability: string
    monitor_min_kv: number; sources: Record<string, number>; installed_mw: Record<string, number> | null }
  zones: string[]
  top_pairs: TsTopPair[]
  hours: TsHourRow[]
}

export interface TsJob {
  job: { id: string; state: 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'lost'; progress: { done: number; total: number; eta_s?: number; elapsed_s: number } | null
    error: { code: string; message: string; fix?: string } | null; inputs: { start: string; days: number; source: string; as_of: string | null; case?: string; inputs?: string | null }
    target: { case_id: string; edits: unknown[] } | null }
  result?: TsResult
}

export interface TsPair { element: string; branch: number | null; contingency: string; contingency_id: number; shadow_price: number; direction: number
  flow: number; limit: number; violation: number; kv: number | null; enforced: boolean; sf?: Record<string, number> }

export interface TsHour { ts: string; lmp: (number | null)[]; congestion: (number | null)[]; p: number[]; loading: (number | null)[]; mu: number[]; off: number[]
  pairs: TsPair[]; pairs_total: number; error?: { status: string; error: string } }

// An inputs file (docs/timeseries.md "The inputs file"): what it covers
export interface TsFile { inputs: string; name?: string; file: string; first: string; last: string; days: string[]; hours: number
  load: string[]; wind: string[]; solar: string[]; installed: Record<string, number> }
export interface TsProvider { id: string; title: string; default: boolean; owner: string }
export interface TsInputs { providers: TsProvider[]; sample: TsFile | null; coupling: string }


// Store an inputs file (CSV or Parquet, sent as it is) for a run: the reply's `inputs` is what the run takes.
async function upload(f: File): Promise<TsFile> {
  const res = await fetch(`/api/timeseries/inputs?name=${encodeURIComponent(f.name)}`, {
    method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: f })
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`
    try { msg = detailText((await res.json()).detail, msg) } catch { /* not JSON */ }
    throw new ApiError(msg, res.status)
  }
  return res.json() as Promise<TsFile>
}

export const tsApi = {
  inputs: () => call<TsInputs>('GET', '/api/timeseries/inputs'),
  upload,
  start: (sid: string, o: TsOptions) => call<TsJob>('POST', `/api/sessions/${sid}/timeseries/jobs`, o),
  job: (id: string) => call<TsJob>('GET', `/api/timeseries/jobs/${id}`),
  cancel: (id: string) => call<TsJob>('DELETE', `/api/timeseries/jobs/${id}`),
  hour: (id: string, ts: string) => call<TsHour>('GET', `/api/timeseries/jobs/${id}/hours/${ts}?limit=60`),
}

// Poll a job until it leaves the queue (each poll hands back the latest view): the final view, or the failure that
// ended the polling after its retries (poll.ts), or null once `alive()` turned false.
export async function follow(id: string, onView: (j: TsJob) => void, alive: () => boolean, ms = 600): Promise<Followed<TsJob>> {
  return followJob({ poll: () => tsApi.job(id), running: (j) => j.job.state === 'queued' || j.job.state === 'running', every: () => ms, alive, onView })
}
