// Payloads the unit tests answer requests with: the smallest that the panels render.
import type { CtgItem, CtgPayload, PTDFPayload, Result, WorkState } from '../src/api'
import type { TsJob, TsResult } from '../src/tools/timeseries-api'
import * as S from '../src/store'
import { smallNetwork } from './helpers'

export function state(version = 0): WorkState {
  return { version, branch_on: [1, 1, 1, 1], gen_on: [1, 1], pg: [60, 40], vg: [1, 1], pmax: [200, 200], area_scale: {}, renewables: null,
    cost_model: 'studio', load_mw: 100 }
}

/** A DC result with these loadings (percent) on the four branches. */
export function result(loading: (number | null)[] = [40, 30, 20, 10], version = 0): Result {
  const over = loading.filter((l) => l != null && l > 100).length
  return {
    mode: 'dc', version, converged: true,
    branch: { p: loading.map((l) => l ?? 0), loading },
    bus: { va: [0, 0, 0, 0], live: [1, 1, 1, 1] },
    gen: { p: [60, 40] },
    summary: { load_mw: 100, gen_mw: 100, losses_mw: 0, max_loading: Math.max(...loading.map((l) => l ?? 0)), max_loading_branch: 0,
      violations: { overloads: over, voltage: 0, rated: 4 }, solve_ms: 1, method: 'dc', islands: 1, dead_buses: 0 },
  } as unknown as Result
}

/** Open the small network as session `s1`, solved, on the Network view. */
export function openSmall(loading?: (number | null)[]) {
  S.network.value = smallNetwork()
  S.wstate.value = state()
  S.result.value = result(loading)
  S.history.value = { undo: [], redo: [], version: 0 }
}

export function ctgItem(over: Partial<CtgItem> = {}): CtgItem {
  return { rank: 1, branch: 0, label: 'A – B', kv: 345, radial: false, islanded: 0, lost_mw: 0,
    dc: { max_loading: 104, worst: 1, worst_label: 'B – C', overloads: [] }, ac: null, ...over }
}

export function ctg(state: string, items: CtgItem[] = [], done = 0): CtgPayload {
  return { items, screened: 4, ac_confirmed: done, base: '', with_violations: 0, timings: { dc_ms: 1, ac_ms: 2 }, version: 0,
    job: { state, done, total: 4, elapsed_s: 1, eta_s: null, mode: 'full', error: null, stale: false, source: 'n1' } } as unknown as CtgPayload
}

export function ptdf(label: string, limitLabel: string): PTDFPayload {
  return { ptdf: [0.5, 0.25, 0.25, 0.5], source: { label, buses: [0], weights: [1] }, sink: { label: 'SOUTH', buses: [3], weights: [1] },
    top: [{ branch: 0, label: `${limitLabel} top`, ptdf: 0.5 }], max_abs: 0.5, limit: { mw: 1979, branch: 0, label: limitLabel }, ms: 0.4 } as PTDFPayload
}

export function tsResult(hours = 2, binding = 3): TsResult {
  return {
    status: 'done',
    summary: { hours, solved: hours, failed: 0, certified: hours, first: '2026-06-01T01', last: '2026-06-01T02', lambda_mean: 20, lambda_min: 11,
      lambda_max: 29, lmp_median_mean: 20, penalty_hours: 0, penalty_load_share_max: 0, production_cost: 1000, binding_pair_hours: binding * hours,
      distinct_pairs: binding, topologies: 1, wall_s: 2, solve_s: 1, seeded_hours: 0, iterations: 2 },
    notes: { profile: 'system', load_basis: 'scaled', coupling: 'none', source: 'auto', as_of: null, availability: '', monitor_min_kv: 0, sources: {},
      installed_mw: null, inputs: 'file', inputs_file: 'day.csv' },
    zones: [],
    top_pairs: [],
    hours: Array.from({ length: hours }, (_, i) => ({
      i, ts: `2026-06-01T${String(i + 1).padStart(2, '0')}`, date: '2026-06-01', he: i + 1, status: 'Optimal', certified: true, lambda: 20, lmp_median: 20,
      lmp_min: 11, lmp_max: 29, load_mw: 100 + i, system_load_mw: 0, wind_mw: 10, solar_mw: 5, wind_cf: 0.3, solar_cf: 0.2, binding_pairs: binding, ms: 5,
      load_src: 'file', wind_src: 'file', solar_src: 'file', topology: 't0', opened: 0, deenergized_sps: 0,
    })),
  } as unknown as TsResult
}

export function tsJob(state: TsJob['job']['state'], result?: TsResult): TsJob {
  return { job: { id: 'ts-1', state, progress: { done: result ? 2 : 0, total: 2, elapsed_s: 1 }, error: null,
    inputs: { start: '2026-06-01', days: 1, source: 'auto', as_of: null }, target: { case_id: 'unit', edits: [] } }, ...(result ? { result } : {}) }
}
