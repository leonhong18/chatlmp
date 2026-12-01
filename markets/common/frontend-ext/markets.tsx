// The Markets view: one view and one key for every market. A market switcher, a day, and
// the generic panels, each reading a markets.* op through /api/markets/op (api.ts); a market package adds sections to
// a panel (README.md, "Market sections") and never a view of its own. The key is a digit, clear of the letters the
// core's views and tools take (README.md, "Views and tools").
import { useEffect } from 'preact/hooks'
import * as F from '@chatlmp/format'
import { registerPage } from '@chatlmp/pages/registry'
import { Icon } from '@chatlmp/ui/icons'
import { EmptyState, ErrorState, Loading, Seg } from '@chatlmp/ui/widgets'
import type { MarketInfo } from './api'
import { DAYLESS } from './display'
import { ConstraintsPanel } from './panels/constraints'
import { LossesPanel } from './panels/losses'
import { PricesPanel } from './panels/prices'
import { ReservesPanel } from './panels/reserves'
import { ScoreboardPanel } from './panels/scoreboard'
import { activeDay, activePanel, chooseDay, chooseMarket, choosePanel, listError, loadMarkets, market, markets, PANELS,
  stepDay, type PanelId } from './state'

/** Which data a panel needs (MarketInfo.has): a panel the market cannot answer is still offered, and says why. */
const NEEDS: Record<PanelId, (h: MarketInfo['has']) => boolean> = {
  prices: (h) => h.prices, constraints: (h) => h.constraints, losses: (h) => h.prices, reserves: () => true,
  scoreboard: (h) => h.prices || h.backcast,
}

/** Why a panel is marked: `has` says the data is there, `gives` that the package has the member at all. */
function lacks(p: PanelId, m: MarketInfo): string {
  if (NEEDS[p](m.has)) return ''
  return NEEDS[p](m.gives) ? ' (no data on file for this market)' : ' (this market\'s package does not give that data yet)'
}

/** A long list of areas (CAISO's 25) is cut to keep the switcher on the header's row; the title has them all. */
function areaText(ids: string[]): string {
  return ids.length <= 4 ? ids.join(', ') : `${ids.slice(0, 3).join(', ')} and ${ids.length - 3} more`
}

/** `markets list` gives a market's `synthetic` as text: why its archive is invented, or why its own check failed
 * (common.py `synthetic_state`), which says only that nobody can tell. */
const CHECK_FAILED = 'its synthetic_mark() failed'

/** The invented-data banner over every panel when the market shown has its archive marked invented (`markets list`), so
 * a market package's own sections, which cannot reach the panels' marks, sit under it too. */
export function InventedData(props: { market: Pick<MarketInfo, 'id' | 'synthetic'> }) {
  const why = props.market.synthetic
  if (!why) return null
  const unknown = why.startsWith(CHECK_FAILED)
  return (
    <div class="mk-synthetic mk-banner" role="alert">
      <b>{unknown ? 'Unknown whether this data is real: check before presenting these numbers'
        : 'Invented data: never present these numbers as real'}</b>
      <span>{props.market.id.toUpperCase()}: {why}</span>
    </div>
  )
}

function Panel(props: { m: MarketInfo; panel: PanelId; day: string | null }) {
  const { m, day } = props
  const key = `${m.id}:${day}`
  switch (props.panel) {
    case 'prices': return <PricesPanel key={key} m={m} day={day} />
    case 'constraints': return <ConstraintsPanel key={key} m={m} day={day} />
    case 'losses': return <LossesPanel key={key} m={m} day={day} />
    case 'reserves': return <ReservesPanel key={key} m={m} day={day} />
    case 'scoreboard': return <ScoreboardPanel key={m.id} m={m} />
  }
}

function MarketSwitch(props: { list: MarketInfo[]; value: string }) {
  if (props.list.length <= 7) {
    return <Seg small label="Market" value={props.value} onChange={chooseMarket}
      options={props.list.map((m) => ({ id: m.id, label: m.id.toUpperCase(), title: m.title }))} />
  }
  return (
    <select aria-label="Market" style={{ width: 'auto' }} value={props.value} onChange={(e) => chooseMarket((e.target as HTMLSelectElement).value)}>
      {props.list.map((m) => <option value={m.id}>{m.id.toUpperCase()}: {m.title}</option>)}
    </select>
  )
}

function DayPick(props: { m: MarketInfo; panel: PanelId }) {
  const pd = props.m.price_days
  if (!pd.n) return <span class="mk-muted">no price days</span>
  // the Scoreboard reads the newest days whatever day is picked: say so, and offer no day
  if (DAYLESS.includes(props.panel)) return <span class="mk-muted" role="note">newest days: this panel has no day to pick</span>
  return (
    <span class="mk-day">
      <button class="btn small" aria-label="Previous day" onClick={() => stepDay(-1)}>‹</button>
      <input type="date" aria-label="Operating day" min={pd.first ?? undefined} max={pd.last ?? undefined} value={activeDay.value ?? pd.last ?? ''}
        onChange={(e) => chooseDay((e.target as HTMLInputElement).value || null)} />
      <button class="btn small" aria-label="Next day" onClick={() => stepDay(1)}>›</button>
    </span>
  )
}

function MarketsPage() {
  useEffect(() => { loadMarkets() }, [])
  if (listError.value) {
    return <div class="page"><ErrorState title="Markets unavailable" message={listError.value.message} hint={listError.value.fix}
      onRetry={() => loadMarkets(true)} /></div>
  }
  const list = markets.value
  if (!list) return <div class="page"><Loading>Loading the markets…</Loading></div>
  if (!list.length) {
    return (
      <div class="page"><EmptyState>No market is loaded. From this repository, <code>uv sync --package
        chatlmp-&lt;market&gt;</code> installs a market package (one under markets/, e.g. chatlmp-pjm); each sync
        replaces the one before, so name every package in one command (<code>uv sync --package chatlmp-pjm --package
        chatlmp-miso</code>, or <code>--all-packages</code>), or name an installed package's plug-in module in
        CHATLMP_PLUGINS; then restart the API. ERCOT's package is a case package and adds no market here.</EmptyState></div>
    )
  }
  const m = market.value ?? list[0]
  const has = m.has
  return (
    <div class="page markets" aria-label="Markets">
      <header class="page-h">
        <div>
          <span class="page-kicker" title={m.areas.map((a) => a.id).join(', ')}>{m.title} · {areaText(m.areas.map((a) => a.id))} · {m.display_tz_label} · prices in {m.currency}
            {m.price_days.n ? ` · ${F.count(m.price_days.n)} price days, ${m.price_days.first} to ${m.price_days.last}` : ''}</span>
          <h2>Markets</h2>
        </div>
        <div class="page-ctl">
          <MarketSwitch list={list} value={m.id} />
          <DayPick m={m} panel={activePanel.value} />
        </div>
      </header>
      <p class="page-lede">One view for every market: published prices read component by component, the binding constraints,
        loss factors, reserves and the back-cast scoreboard, all through the generic <code>markets.*</code> ops
        (the same ones agents run). The network is reconstructed from public data; nothing here is the market's own model.</p>
      <nav class="mk-tabs" aria-label="Panel">
        <Seg value={activePanel.value} onChange={choosePanel}
          options={PANELS.map((p) => ({ id: p.id, label: p.label + (NEEDS[p.id](has) ? '' : ' ·'),
            title: p.title + lacks(p.id, m) }))} />
      </nav>
      <InventedData market={m} />
      <Panel m={m} panel={activePanel.value} day={activeDay.value ?? m.price_days.last} />
    </div>
  )
}

function MarketsSummary() {
  const m = market.value
  if (!m) return <div class="summary" />
  const on = Object.entries(m.has).filter(([, v]) => v).length
  return (
    <div class="summary" aria-label="Markets summary">
      <div class="ro" data-p="1"><span class="ro-l">Market</span><span class="ro-v">{m.id.toUpperCase()}</span></div>
      <div class="ro" data-p="2"><span class="ro-l">Day</span><span class="ro-v">{activeDay.value ?? '—'}</span></div>
      <div class="ro" data-p="3"><span class="ro-l">Data</span><span class="ro-v">{on} of {Object.keys(m.has).length}</span></div>
    </div>
  )
}

registerPage({ id: 'markets', title: 'Markets', description: 'Every market on the shared method: price components, constraints, losses, reserves and the back-cast scoreboard', key: '6', order: 40, icon: Icon.market, Page: MarketsPage, Summary: MarketsSummary })
