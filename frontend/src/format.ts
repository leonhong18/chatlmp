// Number formatting for readouts: tabular, unit-aware, never more precision than the data has. One formatter
// per quantity, used everywhere (top bar, panels, inspector, map tooltips, legends, pages). Missing values
// read '—', negatives take a true minus sign, and the unit sits beside the number (a <small> or the text).
const nf = (d: number) => new Intl.NumberFormat('en-US', { minimumFractionDigits: d, maximumFractionDigits: d })
const NF = [0, 1, 2, 3, 4, 5].map(nf)
const MINUS = '−'

type N = number | null | undefined
const ok = (v: N): v is number => v != null && isFinite(v)

// Thousands separators, d decimals, '−' for negatives (never '−0').
function fixed(v: number, d: number): string {
  const s = (NF[d] ?? nf(d)).format(Math.abs(v))
  return v < 0 && /[1-9]/.test(s) ? MINUS + s : s
}
function sign(v: number, s: string): string {
  return v > 0 && /[1-9]/.test(s) ? `+${s}` : s
}

export const num = (v: N, d = 2) => (ok(v) ? fixed(v, d) : '—')
export const count = (v: N) => num(v, 0) // integers: buses, branches, runs
export const signed = (v: N, d = 1) => (ok(v) ? sign(v, fixed(v, d)) : '—') // +1.2 / −1.2
export const mw = (v: N) => num(v, 0) // MW, MVA, MVAr
export const mw1 = (v: N) => num(v, 1)
export const pct = (v: N, d = 1) => (ok(v) ? `${fixed(v, d)}%` : '—') // v in percent (loading, PTDF × 100)
export const signedPct = (v: N, d = 1) => (ok(v) ? `${sign(v, fixed(v, d))}%` : '—')
export const share = (v: N, d = 0) => pct(ok(v) ? v * 100 : v, d) // v a fraction 0..1
export const pu = (v: N) => num(v, 4)
export const usd = (v: N, d = 2) => (ok(v) ? `${v < 0 && /[1-9]/.test(fixed(v, d)) ? MINUS : ''}$${fixed(Math.abs(v), d)}` : '—') // $/MWh, $/h
export const usd0 = (v: N) => usd(v, 0)
export const signedUsd = (v: N, d = 2) => (ok(v) ? sign(v, usd(v, d)) : '—')
export const ms = (v: N) => {
  if (!ok(v)) return '—'
  if (v < 1) return `${(v * 1000).toFixed(0)} µs`
  if (v < 100) return `${v.toFixed(1)} ms`
  if (v < 10000) return `${fixed(v, 0)} ms`
  return `${(v / 1000).toFixed(1)} s`
}
/** Durations as a person says them: "4.2 s", "55 s", "2 min 10 s". */
export const duration = (s: N) => {
  if (!ok(s)) return '—'
  if (s < 10) return `${s.toFixed(1)} s`
  if (s < 90) return `${Math.round(s)} s`
  const m = Math.floor(s / 60)
  const r = Math.round((s - m * 60) / 5) * 5
  return r ? `${m} min ${r} s` : `${m} min`
}
export const kv = (v: number) => `${v % 1 === 0 ? v.toFixed(0) : v.toFixed(1)} kV`
/** A server message written for the command line, in words: the flags it names ("(--start 2026-10-10)") go, and its
 * hours ("2026-10-10T01") read as hours ending. */
export const plain = (s: string) => s.replace(/\s*\(--[\w-]+[^)]*\)/g, '')
  .replace(/(\d{4}-\d\d-\d\d)T(\d\d)\.\.(\d{4}-\d\d-\d\d)T(\d\d)/g, '$1 HE $2 to $3 HE $4').replace(/(\d{4}-\d\d-\d\d)T(\d\d)\b/g, '$1 HE $2')
