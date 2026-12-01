// The scoreboard section's verdict for one rung's `markets.backcast` result. It reads `ok` as the op means it, never
// whether the rung has bars: true, every check and bar passed; false, something failed (its reasons in the title);
// null, not checked (report-only scores, never a pass). No imports and type-only syntax, so `node --experimental-strip-types`
// runs it as it is (`tests/test_ui_spp.py`).

export interface RungResult {
  ok: boolean | null
  bars: unknown[]
  reasons?: string[]
}

export interface Verdict {
  tone: 'ok' | 'bad' | ''
  label: string
  title: string
}

export function rungVerdict(d: RungResult): Verdict {
  const reasons = d.reasons ?? []
  if (d.ok === false) {
    return { tone: 'bad', label: reasons.length ? `failed: ${reasons[0]}` : 'failed', title: reasons.join('\n') }
  }
  if (d.ok === true) return { tone: 'ok', label: d.bars.length ? 'bars met' : 'checks passed', title: '' }
  return {
    tone: '',
    label: 'not checked',
    title: 'no bar or check of this rung applied: its scores are report-only, never a pass',
  }
}
