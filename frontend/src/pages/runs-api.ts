// Typed client for the Runs page (packages/server/src/chatlmp/api/runs.py, agent/runs.py): the index of jobs, sweeps,
// tunes and snapshots, one run's detail, and opening a run's network in the studio.
import { call } from '../api'

export type RunState = 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'lost' | 'saved'

export interface RunRow {
  id: string; kind: string; command: string; state: RunState; case: string | null; label: string | null; cli: string | null
  created: number | null; updated: number | null; elapsed_s: number | null; progress: { done?: number; total?: number; eta_s?: number } | null
  error: string | null; snapshot?: string | null; edit_count?: number
}

export interface RunIndex {
  runs: RunRow[]; total: number; matched: number; counts: { kind: Record<string, number>; state: Record<string, number> }
  cases: string[]; kinds: Record<string, string>; active: number; root: string; examples: string[]
}

export interface SweepChart { metric: string; column: string; by: { param: string; x: (number | null)[]; mean: (number | null)[]; lo: (number | null)[]
  hi: (number | null)[]; n: number[]; binned: boolean }[] }
export interface SweepMetric { metric: string; column: string; n: number; min: number | null; max: number | null; mean: number | null; std: number | null
  vs: Record<string, { slope: number | null; r2: number | null }> }
export interface SweepDetail {
  name: string | null; solve: string; design: { kind: string; scenarios: number; parameters: { name: string; type: string }[] } | null
  columns: Record<string, string> | null; note?: string; scenarios_done?: number
  // relaxed: scenarios whose dispatch relaxed branch limits at their penalty (status "relaxed", left out of the chart
  // and the metric summary; each such row carries its `status_label`)
  relaxed?: number
  summary?: { metrics: SweepMetric[]; parameters: string[]; ok: number; relaxed?: number; diverged: number; failed: number }
  chart?: SweepChart | null; scenarios?: Record<string, number | string | null>[]; scenario_order?: string
}
export interface TuneDetail {
  name: string | null; method: string | null; status: string | null; message: string | null; evaluations: number | null; cache_hits: number | null
  relaxed?: number | null // evaluations whose dispatch relaxed branch limits at their penalty
  best: { params: Record<string, number>; objective: number; metrics: Record<string, number | null>; snapshot: string; residuals?: unknown[]
    status?: string; relaxed_limits?: number | null; status_label?: string | null } | null
  objective: Record<string, unknown> | null; parameters: string[]; trace?: Record<string, number | string | boolean | null>[]
}
export interface N1Detail { summary: Record<string, number | string | boolean>; worst: Record<string, number | string | boolean | null>[] }

export interface RunDetail extends RunRow {
  inputs: Record<string, unknown> | null; target?: { case_id: string; edits: Record<string, unknown>[]; snapshot: string | null } | null
  reproduce: string | null; same_run: boolean | null; per_request?: boolean; mcp: { tool: string; arguments: Record<string, unknown> } | null
  provenance: Record<string, any> | null; error_detail?: { code: string; message: string; fix?: string } | null
  open: { available: boolean; how?: string; snapshot?: string; stale?: string }; next: string[]; detail_note?: string
  edits?: Record<string, unknown>[]; parent?: string | null; edit_lines: string[] // the network's edits as `--edit` text
  sweep?: SweepDetail; tune?: TuneDetail; n1?: N1Detail
  summary?: Record<string, number | string | boolean>; table?: { name: string; rows: Record<string, unknown>[]; total: number } | null
}

export interface Opened { run: string; snapshot: string; case: string; edits: Record<string, unknown>[]; scenario: number | null; ui: string; cli: string }

export interface AgentInfo { name: string; command: string; mcp_server: string; cli: string; mcp_add: string; mcp_json: unknown; start: string
  examples: string[]; docs: string; data: string; agent_data: string }

const q = (o: Record<string, string | number | null | undefined>) =>
  Object.entries(o).filter(([, v]) => v != null && v !== '').map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join('&')

export const runsApi = {
  list: (f: { kind?: string | null; state?: string | null; case?: string | null; limit?: number }) =>
    call<RunIndex>('GET', `/api/runs?${q({ kind: f.kind, state: f.state, case: f.case, limit: f.limit ?? 300 })}`),
  show: (id: string, limit = 20) => call<RunDetail>('GET', `/api/runs/${encodeURIComponent(id)}?limit=${limit}`),
  open: (id: string, scenario?: number | null) => call<Opened>('POST', `/api/runs/${encodeURIComponent(id)}/open`, { scenario: scenario ?? null }),
  agent: () => call<AgentInfo>('GET', '/api/agent'),
}
