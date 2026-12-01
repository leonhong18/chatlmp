// What the panels write for a time or a quantity, kept free of imports so that `tests/test_ui_display.py` runs it
// under plain Node: every rule here has a test there.

/** Decimals for a requirement's quantity: whole MW for a quantity in MW (as the core writes MW), otherwise the value's
 * own precision (at most 6 decimals), so a fraction such as CAISO's 0.45 deployment factor never reads 0. */
export function quantityDigits(v: number, unit: string | null | undefined): number {
  if (/^\s*(mw|mwh|mva|mvar)\s*$/i.test(unit ?? '')) return 0
  if (!Number.isFinite(v) || Number.isInteger(v)) return 0
  const s = v.toPrecision(12).replace(/0+$/, '')
  const dot = s.indexOf('.')
  return dot < 0 ? 0 : Math.min(6, s.length - dot - 1)
}

/** The longest filter text each op takes (its input's `max_length`): the filter box stops there, so a pasted long
 * string can never come back as a refusal that replaces the panel and its box. */
export const FILTER_MAX = { location: 128, constraint: 200 } as const

/** The panels that read the newest days, not the picked one: the day picker is off on them. */
export const DAYLESS: readonly string[] = ['scoreboard']

const parts = (iso: string, tz: string) => {
  const f = new Intl.DateTimeFormat('en-US', { timeZone: tz, hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    timeZoneName: 'short' }).formatToParts(new Date(iso))
  const get = (k: string) => f.find((p) => p.type === k)?.value ?? ''
  return { hh: get('hour'), mm: get('minute'), zone: get('timeZoneName') }
}

/** An interval END as the market's clock, hour-ending style: an interval that ends at local midnight closes the day
 * before, so it reads 24:00, never 00:00 (which reads as the first hour of the day). */
export function endClock(iso: string, tz: string): string {
  try {
    const p = parts(iso, tz)
    return `${p.hh === '00' && p.mm === '00' ? '24' : p.hh}:${p.mm}`
  } catch { return iso.slice(11, 16) }
}

/** The day's interval ends as `endClock` labels; a label the clock repeats (the hour a fall-back day has twice) carries
 * its zone abbreviation, so no two intervals read the same. */
export function endLabels(isos: string[], tz: string): string[] {
  const plain = isos.map((t) => endClock(t, tz))
  const seen = new Map<string, number>()
  for (const x of plain) seen.set(x, (seen.get(x) ?? 0) + 1)
  return plain.map((x, i) => {
    if ((seen.get(x) ?? 0) < 2) return x
    try { return `${x} ${parts(isos[i], tz).zone}` } catch { return x }
  })
}
