// The Markets view's state: the loaded markets, the one shown, its day and its panel, all in the URL (?view=markets
// &market=pjm&mday=2026-01-05&mpanel=prices) so a link opens the same view. Market packages' sections read that URL
// (README.md, "Market sections"): the core gives one extension no import path to another's state.
import { computed, signal } from '@preact/signals'
import { sectionsFor } from '@chatlmp/ext/providers'
import { op, OpError, type ListDoc, type MarketInfo } from './api'

export const VIEW = 'markets'
export const PANELS = [
  { id: 'prices', label: 'Prices', title: 'Price decomposition: the components of every published price (E0)' },
  { id: 'constraints', label: 'Constraints', title: 'Binding constraints, flagged where a penalty price set the shadow price' },
  { id: 'losses', label: 'Losses', title: 'Marginal-loss factors per location, on a map where the node registry places them' },
  { id: 'reserves', label: 'Reserves', title: 'Reserve requirements by requirement set, resolved on the day' },
  { id: 'scoreboard', label: 'Scoreboard', title: 'The back-cast scoreboard by rung, against the ladder\'s bars' },
] as const
export type PanelId = (typeof PANELS)[number]['id']

const qs = new URLSearchParams(location.search)
export const markets = signal<MarketInfo[] | null>(null)
export const listError = signal<OpError | null>(null)
export const activeMarket = signal<string | null>(qs.get('market'))
export const activeDay = signal<string | null>(qs.get('mday'))
export const activePanel = signal<PanelId>((PANELS.find((p) => p.id === qs.get('mpanel'))?.id ?? 'prices') as PanelId)

export const market = computed(() => markets.value?.find((m) => m.id === activeMarket.value) ?? null)

function remember() {
  const u = new URL(location.href)
  for (const [k, v] of [['market', activeMarket.value], ['mday', activeDay.value], ['mpanel', activePanel.value]] as const) {
    if (v) u.searchParams.set(k, v)
    else u.searchParams.delete(k)
  }
  history.replaceState(null, '', u)
}

export function chooseMarket(id: string) {
  activeMarket.value = id
  activeDay.value = markets.value?.find((m) => m.id === id)?.price_days.last ?? null
  remember()
}

export function chooseDay(d: string | null) { activeDay.value = d; remember() }
export function choosePanel(p: PanelId) { activePanel.value = p; remember() }

/** Step the day by `k` days (calendar days: a market with gaps answers "no prices for that day" with its range). */
export function stepDay(k: number) {
  const m = market.value
  const d = activeDay.value ?? m?.price_days.last
  if (!d) return
  const t = new Date(`${d}T12:00:00Z`)
  t.setUTCDate(t.getUTCDate() + k)
  const next = t.toISOString().slice(0, 10)
  if (m?.price_days.first && next < m.price_days.first) return
  if (m?.price_days.last && next > m.price_days.last) return
  chooseDay(next)
}

let loading: Promise<void> | null = null
export function loadMarkets(force = false): Promise<void> {
  if (loading && !force) return loading
  listError.value = null
  loading = op<ListDoc>('markets.list', { full: true }).then((d) => {  // the panels read areas, products, requirements
    markets.value = d.markets
    if (!d.markets.some((m) => m.id === activeMarket.value) && d.markets.length) chooseMarket(d.markets[0].id)
    else if (!activeDay.value && market.value) chooseDay(market.value.price_days.last)
  }).catch((e) => {
    listError.value = e instanceof OpError ? e : new OpError('internal', String(e?.message || e), null)
    loading = null
  })
  return loading
}

/** The sections market packages add to one panel: `registerPanelSection({ id: '<market>:<panel>:<name>', tool:
 * 'markets', ... })`; an id starting `*:<panel>:` shows for every market. */
export function marketSections(panel: PanelId) {
  const m = activeMarket.value
  return sectionsFor(VIEW).filter((s) => s.id.startsWith(`${m}:${panel}:`) || s.id.startsWith(`*:${panel}:`))
}
